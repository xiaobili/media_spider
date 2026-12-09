#!/usr/bin/env python3
"""M0: evaluate guessit on show/season/episode directory structures.

Input is the JSON produced by scripts/openlist_list.py for a single show
directory, e.g. /BAIDU/Test/夜班经理 with S1/01.mp4 and S2/04.mp4.

Usage:
    uv run --with guessit python scripts/guessit_eval_seasons.py \
        --input night_manager.json \
        --out-md docs/m0/guessit-seasons-report.md
"""
import argparse
import json
import re
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path

from guessit import guessit

SEASON_RE = re.compile(r"^(?:[Ss](\d+)|[Ss]eason\s*(\d+))$", re.IGNORECASE)
TITLE_STRIP_RE = re.compile(r"[\s《》〈〉:：·.,，。!！?？'\"()（）\[\]【】]+")

STRATEGIES = {
    "A_filename": "A. 仅文件名",
    "B_relpath": "B. 相对路径（含季目录）",
    "C_parent_space": "C. 剧名 + 季目录 + 归一化文件名",
    "D_canonical": "D. 剧名 + SxxExx",
    "E_fallback": "E. 目录链兜底（剧名/季来自目录，集数来自前导数字）",
}


def normalize_title(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        value = value[0] if value else ""
    return TITLE_STRIP_RE.sub("", str(value).lower())


def as_int(value):
    if isinstance(value, list):
        value = value[0] if value else None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def leading_episode(name: str):
    match = re.match(r"^\D*?(\d{1,4})", name)
    return int(match.group(1)) if match else None


def parse(text: str) -> dict:
    try:
        return dict(guessit(text))
    except Exception as exc:  # noqa: BLE001
        return {"_error": str(exc)}


def find_season(parts: list[str]):
    """Return (index, title, season) for the last season-like directory."""
    for index in range(len(parts) - 2, -1, -1):
        match = SEASON_RE.match(parts[index])
        if match:
            title = parts[index - 1] if index > 0 else ""
            return index, title, int(match.group(1) or match.group(2))
    return None


def evaluate(result: dict, title: str, season: int, episode) -> dict:
    title_ok = bool(title) and normalize_title(result.get("title")) == normalize_title(title)
    season_ok = as_int(result.get("season")) == season
    episode_ok = episode is not None and as_int(result.get("episode")) == episode
    return {
        "title_correct": title_ok,
        "season_correct": season_ok,
        "episode_correct": episode_ok,
        "all_correct": title_ok and season_ok and episode_ok,
        "type_episode": result.get("type") == "episode",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--out-md", default="docs/m0/guessit-seasons-report.md")
    parser.add_argument("--out-json", default="/tmp/mediaspider_m0/guessit_seasons_eval.json")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    root = data["root"].rstrip("/") + "/"
    rows = []
    for item in data["files"]:
        rel = item["path"][len(root):]
        parts = rel.split("/")
        found = find_season(parts)
        if not found:
            continue
        index, title, season = found
        if not title:
            # The listing root itself may be the show directory.
            title = Path(data["root"]).name
        season_dir = parts[index]
        name = parts[-1]
        stem = Path(name).stem
        episode = leading_episode(name)

        results = {
            "A_filename": parse(stem),
            "B_relpath": parse(rel),
            "C_parent_space": parse(f"{title} {season_dir} {stem}"),
            "D_canonical": parse(f"{title} S{season:02d}E{episode:02d}"),
            "E_fallback": {
                "title": title,
                "season": season,
                "episode": episode,
                "container": Path(name).suffix.lstrip("."),
                "type": "episode",
            },
        }
        row = {
            "path": rel,
            "title": title,
            "season": season,
            "season_dir": season_dir,
            "episode": episode,
        }
        for key, result in results.items():
            row[key] = result
            row[key + "_eval"] = evaluate(result, title, season, episode)
        rows.append(row)

    if not rows:
        print("no show/season/episode files found", file=__import__("sys").stderr)
        return 1

    summary = {}
    for key in STRATEGIES:
        checks = [row[key + "_eval"] for row in rows]
        total = len(checks)
        summary[key] = {
            "title_correct": sum(check["title_correct"] for check in checks),
            "season_correct": sum(check["season_correct"] for check in checks),
            "episode_correct": sum(check["episode_correct"] for check in checks),
            "all_correct": sum(check["all_correct"] for check in checks),
            "type_episode": sum(check["type_episode"] for check in checks),
            "total": total,
        }

    by_season = defaultdict(list)
    for row in rows:
        by_season[(row["title"], row["season"])].append(row)

    payload = {
        "guessit_version": version("guessit"),
        "sample": {
            "files": len(rows),
            "seasons": len(by_season),
            "shows": len({row["title"] for row in rows}),
        },
        "summary": summary,
        "by_season": {
            f"{title} S{season}": {
                "files": len(items),
                "B_all_correct": sum(row["B_relpath_eval"]["all_correct"] for row in items),
                "E_all_correct": sum(row["E_fallback_eval"]["all_correct"] for row in items),
            }
            for (title, season), items in by_season.items()
        },
        "rows": rows,
    }

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# guessit M0 解析评测：包含季的电视剧",
        "",
        f"- 样本：**{len(rows)}** 个文件，**{len(by_season)}** 季，**{payload['sample']['shows']}** 部剧",
        f"- guessit 版本：`{payload['guessit_version']}`",
        f"- 输入快照：`{args.input}`",
        "",
        "## 策略对比",
        "",
        "| 策略 | 标题正确 | 季正确 | 集数正确 | 标题+季+集数 | 识别为 episode |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key, label in STRATEGIES.items():
        stat = summary[key]
        lines.append(
            f"| {label} | {stat['title_correct']}/{stat['total']} | "
            f"{stat['season_correct']}/{stat['total']} | {stat['episode_correct']}/{stat['total']} | "
            f"{stat['all_correct']}/{stat['total']} | {stat['type_episode']}/{stat['total']} |"
        )

    lines += ["", "## 按季", "", "| 季 | 文件数 | B 全部正确 | E 全部正确 |", "|---|---:|---:|---:|"]
    for label, stat in payload["by_season"].items():
        lines.append(f"| {label} | {stat['files']} | {stat['B_all_correct']} | {stat['E_all_correct']} |")

    b_failures = [row for row in rows if not row["B_relpath_eval"]["all_correct"]]
    lines += ["", "## 相对路径策略（B）失败样本", ""]
    if b_failures:
        lines += ["| 文件 | B 解析结果 | 期望 |", "|---|---|---|"]
        for row in b_failures:
            expected = f"title={row['title']}, S{row['season']}E{row['episode']}"
            result = json.dumps(row["B_relpath"], ensure_ascii=False)
            lines.append(f"| {row['path']} | `{result}` | {expected} |")
    else:
        lines.append("无。")

    c_failures = [row for row in rows if not row["C_parent_space_eval"]["episode_correct"]]
    lines += ["", "## 合成输入策略（C）的歧义", ""]
    if c_failures:
        lines.append("`剧名 + S1 + 集数` 会被 guessit 当成多季范围，例如 `S1 02` → `season=[1,2]`，集数丢失：")
        lines.append("")
        lines += ["| 文件 | C 解析结果 | 期望集数 |", "|---|---|---:|"]
        for row in c_failures:
            result = json.dumps(row["C_parent_space"], ensure_ascii=False)
            lines.append(f"| {row['path']} | `{result}` | {row['episode']} |")
    else:
        lines.append("无。")

    lines += [
        "",
        "## 结论",
        "",
        f"- 把完整相对路径交给 guessit（B）：标题 / 季 / 集数全部正确 **{summary['B_relpath']['all_correct']}/{len(rows)}**。",
        f"- 仅文件名（A）：集数正确 {summary['A_filename']['episode_correct']}/{len(rows)}，但标题与季全部缺失——文件名里没有这些信息。",
        f"- 目录链兜底（E）：**{summary['E_fallback']['all_correct']}/{len(rows)}**。",
        f"- 显式 `SxxExx` 合成（D）：**{summary['D_canonical']['all_correct']}/{len(rows)}**。",
        f"- 但 `剧名 + S1 + 集数` 的拼接（C）只有 {summary['C_parent_space']['all_correct']}/{len(rows)}：`S1 02` 会被当成多季，"
        "所以合成输入必须用 `S01E02`，不能用 `S1 02`。",
        "- 生产解析器优先使用「真实相对路径 + 分隔符归一化」；路径结构不规范时，再用「目录链提取剧名/季 + 前导数字兜底」。",
        "",
        "## 局限",
        "",
        "- 只有 1 部剧、2 季、12 集；未覆盖 SP/OVA、多集文件、季目录与文件名季信息冲突、电影、动漫发布组命名。",
        "- `Test1`（电影）与 `Test2`（动漫）目录当前不存在，未纳入本次评测。",
        "",
        f"> 完整逐文件结果：`{out_json}`",
    ]

    out_md = Path(args.out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    print(f"\nwritten: {out_md}")
    print(f"written: {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
