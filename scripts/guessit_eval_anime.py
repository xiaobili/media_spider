#!/usr/bin/env python3
"""M0: evaluate guessit on anime release-group naming (Test2).

Usage:
    uv run --with guessit python scripts/guessit_eval_anime.py \
        --input anime.json \
        --out-md docs/m0/guessit-anime-report.md
"""
import argparse
import json
import re
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path

from guessit import guessit

TITLE_STRIP_RE = re.compile(r"[\s《》〈〉:：·.,，。!！?？'\"()（）\[\]【】]+")
BRACKET_RE = re.compile(r"\[[^\]]*\]")
FIRST_BRACKET_RE = re.compile(r"^\s*\[([^\]]+)\]")
EPISODE_BRACKET_RE = re.compile(r"\[(\d{1,3})\]")
EPISODE_DASH_RE = re.compile(r"-\s*(\d{1,3})(?!\d)")
VIDEO_SUFFIXES = {".mkv", ".mp4"}

STRATEGIES = {
    "A_filename": "A. 仅文件名",
    "B_relpath": "B. 完整相对路径（含发布组目录）",
    "C_show_filename": "C. 顶层剧名 + 文件名",
    "D_expected_title": "D. 文件名 + expected_title",
    "E_bracket_free": "E. 去掉所有 [..] 标签",
    "F_fallback": "F. 顶层剧名做标题 + 文件名做集数",
    "G_canonical": "G. 剧名 + SxxExx",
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


def expected_episode(name: str):
    bracket = EPISODE_BRACKET_RE.search(name)
    if bracket:
        return int(bracket.group(1))
    dash = EPISODE_DASH_RE.search(Path(name).stem)
    if dash:
        return int(dash.group(1))
    leading = re.match(r"^\D*?(\d{1,4})", Path(name).stem)
    return int(leading.group(1)) if leading else None


def first_bracket(name: str):
    match = FIRST_BRACKET_RE.match(name)
    return match.group(1) if match else None


def parse(text: str, options: dict | None = None) -> dict:
    try:
        return dict(guessit(text, options or {}))
    except Exception as exc:  # noqa: BLE001
        return {"_error": str(exc)}


def evaluate(result: dict, show: str, episode, expected_group: str | None) -> dict:
    accepted = {normalize_title(show), normalize_title("LIAR GAME")}
    titles = {
        normalize_title(result.get("title")),
        normalize_title(result.get("alternative_title")),
    }
    title_ok = bool(accepted & titles)
    episode_ok = as_int(result.get("episode")) == episode
    release_group = result.get("release_group")
    group_ok = bool(expected_group) and normalize_title(release_group) == normalize_title(expected_group)
    return {
        "title_correct": title_ok,
        "episode_correct": episode_ok,
        "both_correct": title_ok and episode_ok,
        "type_episode": result.get("type") == "episode",
        "season_present": as_int(result.get("season")) is not None,
        "release_group_correct": group_ok,
        "title": result.get("title"),
        "alternative_title": result.get("alternative_title"),
        "episode": as_int(result.get("episode")),
        "season": as_int(result.get("season")),
        "release_group": release_group,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--out-md", default="docs/m0/guessit-anime-report.md")
    parser.add_argument("--out-json", default="/tmp/mediaspider_m0/guessit_anime_eval.json")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    root = data["root"].rstrip("/") + "/"
    rows = []
    for item in data["files"]:
        name = item["name"]
        if Path(name).suffix.lower() not in VIDEO_SUFFIXES:
            continue
        rel = item["path"][len(root):]
        parts = rel.split("/")
        show = parts[0] if len(parts) > 1 else ""
        episode = expected_episode(name)
        expected_group = first_bracket(name)

        results = {
            "A_filename": parse(name),
            "B_relpath": parse(rel),
            "C_show_filename": parse(f"{show} {name}"),
            "D_expected_title": parse(
                name, {"type": "episode", "expected_title": [show, "LIAR GAME"]}
            ),
            "E_bracket_free": parse(BRACKET_RE.sub(" ", name)),
            "F_fallback": {
                "title": show,
                "episode": episode,
                "season": 1,
                "release_group": expected_group,
                **{
                    key: parse(name).get(key)
                    for key in (
                        "screen_size",
                        "source",
                        "video_codec",
                        "audio_codec",
                        "color_depth",
                        "container",
                    )
                },
            },
            "G_canonical": parse(f"{show} S01E{episode:02d}"),
        }
        row = {
            "path": rel,
            "show": show,
            "name": name,
            "expected_episode": episode,
            "expected_group": expected_group,
            "release_folder": parts[1] if len(parts) > 2 else "",
        }
        for key, result in results.items():
            row[key] = result
            row[key + "_eval"] = evaluate(result, show, episode, expected_group)
        rows.append(row)

    summary = {}
    for key in STRATEGIES:
        checks = [row[key + "_eval"] for row in rows]
        summary[key] = {
            "title_correct": sum(check["title_correct"] for check in checks),
            "episode_correct": sum(check["episode_correct"] for check in checks),
            "both_correct": sum(check["both_correct"] for check in checks),
            "type_episode": sum(check["type_episode"] for check in checks),
            "season_present": sum(check["season_present"] for check in checks),
            "release_group_correct": sum(check["release_group_correct"] for check in checks),
            "total": len(checks),
        }

    by_folder = defaultdict(list)
    for row in rows:
        by_folder[row["release_folder"]].append(row)

    payload = {
        "guessit_version": version("guessit"),
        "sample": {
            "videos": len(rows),
            "shows": len({row["show"] for row in rows}),
            "release_folders": len(by_folder),
        },
        "summary": summary,
        "by_folder": {
            folder: {
                "files": len(items),
                "C_both_correct": sum(row["C_show_filename_eval"]["both_correct"] for row in items),
                "D_both_correct": sum(row["D_expected_title_eval"]["both_correct"] for row in items),
                "F_both_correct": sum(row["F_fallback_eval"]["both_correct"] for row in items),
                "G_both_correct": sum(row["G_canonical_eval"]["both_correct"] for row in items),
            }
            for folder, items in by_folder.items()
        },
        "rows": rows,
    }
    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# guessit M0 解析评测：动漫发布组命名（Test2）",
        "",
        f"- 样本：**{len(rows)}** 个视频，**{payload['sample']['shows']}** 部作品，"
        f"**{len(by_folder)}** 个发布组目录",
        f"- guessit 版本：`{payload['guessit_version']}`",
        f"- 输入快照：`{args.input}`",
        "",
        "## 策略对比",
        "",
        "| 策略 | 标题正确 | 集数正确 | 标题+集数 | 识别为 episode | 识别到季 | release_group 命中首个括号组 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for key, label in STRATEGIES.items():
        stat = summary[key]
        lines.append(
            f"| {label} | {stat['title_correct']}/{stat['total']} | "
            f"{stat['episode_correct']}/{stat['total']} | {stat['both_correct']}/{stat['total']} | "
            f"{stat['type_episode']}/{stat['total']} | {stat['season_present']}/{stat['total']} | "
            f"{stat['release_group_correct']}/{stat['total']} |"
        )

    lines += ["", "## 按发布组目录", "", "| 目录 | 文件数 | C 全对 | D 全对 | F 全对 | G 全对 |", "|---|---:|---:|---:|---:|---:|"]
    for folder, stat in payload["by_folder"].items():
        lines.append(
            f"| {folder} | {stat['files']} | {stat['C_both_correct']} | "
            f"{stat['D_both_correct']} | {stat['F_both_correct']} | {stat['G_both_correct']} |"
        )

    b_failures = [row for row in rows if not row["B_relpath_eval"]["both_correct"]]
    lines += ["", "## B 策略（完整相对路径）失败样本", ""]
    if b_failures:
        lines.append("父目录里的 `[01-26]` 会污染 guessit，把集数变成 1–26 的列表：")
        lines.append("")
        lines += ["| 文件 | B 标题 | B 集数 | 期望集数 |", "|---|---|---|---:|"]
        for row in b_failures[:6]:
            result = row["B_relpath"]
            episode = result.get("episode")
            lines.append(
                f"| {row['path']} | {result.get('title') or '—'} | {episode if episode is not None else '—'} | "
                f"{row['expected_episode']} |"
            )
        if len(b_failures) > 6:
            lines.append(f"| … | 共 {len(b_failures)} 条 | | |")
    else:
        lines.append("无。")

    a_failures = [row for row in rows if not row["A_filename_eval"]["title_correct"]]
    lines += ["", "## A 策略（仅文件名）丢失标题的样本", ""]
    if a_failures:
        lines.append("全括号命名的文件没有标题 token，guessit 只能拿到集数：")
        lines.append("")
        lines += ["| 文件 | A 标题 | A 集数 |", "|---|---|---:|"]
        for row in a_failures[:4]:
            result = row["A_filename"]
            lines.append(
                f"| {row['path']} | {result.get('title') or '—'} | "
                f"{result.get('episode') if result.get('episode') is not None else '—'} |"
            )
        if len(a_failures) > 4:
            lines.append(f"| … | 共 {len(a_failures)} 条 | |")
    else:
        lines.append("无。")

    lines += [
        "",
        "## release_group 识别",
        "",
        "guessit 把字幕格式 / 字幕标签误判成发布组；真实发布组是文件名的**第一个括号组**：",
        "",
        "| 文件 | 首个括号组（期望） | guessit release_group |",
        "|---|---|---|",
    ]
    seen = set()
    for row in rows:
        key = (row["expected_group"], row["A_filename_eval"]["release_group"])
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            f"| {row['name']} | {row['expected_group'] or '—'} | "
            f"{row['A_filename_eval']['release_group'] or '—'} |"
        )

    lines += [
        "",
        "## 结论",
        "",
        f"- 仅文件名（A）：标题 **{summary['A_filename']['title_correct']}/{len(rows)}**，集数 **{summary['A_filename']['episode_correct']}/{len(rows)}**；"
        "第二套全括号命名没有标题 token。",
        f"- 完整相对路径（B）：标题+集数仅 **{summary['B_relpath']['both_correct']}/{len(rows)}**；"
        "发布组目录里的 `[01-26]` 会被当成集数范围，不能把整个父目录喂给 guessit。",
        f"- 顶层剧名 + 文件名（C）：**{summary['C_show_filename']['both_correct']}/{len(rows)}**，是本语料上最好的「不依赖 expected_title」策略。",
        f"- `expected_title`（D）：**{summary['D_expected_title']['both_correct']}/{len(rows)}**，适合标题缺失的全括号命名。",
        f"- 去掉所有括号（E）：**{summary['E_bracket_free']['both_correct']}/{len(rows)}**；全括号文件会被清空，不可靠。",
        f"- 兜底（F）与规范命名（G）：**{summary['F_fallback']['both_correct']}/{len(rows)}**、"
        f"**{summary['G_canonical']['both_correct']}/{len(rows)}**。",
        "- release_group 必须自行提取「文件名第一个括号组」；guessit 给出的是 `ASSx2` / `JPSC` 这类字幕标签。",
        "- 季信息不在文件名里：默认第 1 季，或从目录结构推断。",
        "",
        "## 局限",
        "",
        "- 只有 1 部作品、2 套发布组命名、52 个视频；未覆盖 SP/OVA、多季、绝对集数、多集文件。",
        "- 20 个 PDF 未纳入视频解析评测。",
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
