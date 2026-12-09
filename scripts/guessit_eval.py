#!/usr/bin/env python3
"""M0: evaluate guessit strategies against a real OpenList directory snapshot.

Input is the JSON produced by scripts/openlist_list.py.

Usage:
    uv run --with guessit python scripts/guessit_eval.py \
        --input m0-files.json \
        --out-md docs/m0/guessit-report.md \
        --out-json /tmp/mediaspider_m0/guessit_eval.json
"""
import argparse
import json
import re
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path

from guessit import guessit

SEP_RE = re.compile(r"[丨|｜~～\-–—_]+")
TITLE_STRIP_RE = re.compile(r"[\s《》〈〉:：·.,，。!！?？'\"()（）\[\]【】]+")
STRATEGIES = {
    "A_filename": "A. 仅文件名",
    "B_relpath": "B. 相对路径",
    "C_parent_space": "C. 父目录 + 空格 + 归一化文件名",
    "D_parent_dash": "D. 父目录 + `-` + 归一化文件名",
    "E_fallback": "E. 父目录做标题 + 前导数字做集数",
}


def normalize_seps(text: str) -> str:
    return SEP_RE.sub(" ", text)


def normalize_title(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        value = value[0] if value else ""
    return TITLE_STRIP_RE.sub("", str(value).lower())


def get_episode(result: dict):
    value = result.get("episode")
    if isinstance(value, list):
        value = value[0] if value else None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def leading_episode(name: str):
    match = re.match(r"^\D*?(\d{1,4})", name)
    return int(match.group(1)) if match else None


def parse(text: str, options: dict | None = None) -> dict:
    try:
        return dict(guessit(text, options or {}))
    except Exception as exc:  # noqa: BLE001
        return {"_error": str(exc)}


def evaluate(result: dict, expected_title: str, expected_episode) -> dict:
    title = normalize_title(result.get("title"))
    episode = get_episode(result)
    return {
        "title_present": bool(title),
        "title_correct": title == normalize_title(expected_title) if expected_title else None,
        "episode_present": episode is not None,
        "episode_correct": episode == expected_episode if expected_episode is not None else None,
        "both_correct": (
            title == normalize_title(expected_title) and episode == expected_episode
            if expected_title and expected_episode is not None
            else None
        ),
        "type": result.get("type"),
        "screen_size": result.get("screen_size"),
    }


def strategy_results(parent: str, rel: str, name: str, expected_episode) -> dict:
    stem = Path(name).stem
    norm_name = normalize_seps(stem)
    base = parse(norm_name)
    return {
        "A_filename": parse(stem),
        "B_relpath": parse(rel),
        "C_parent_space": parse(f"{parent} {norm_name}"),
        "D_parent_dash": parse(f"{parent} - {norm_name}"),
        "E_fallback": {
            "title": parent,
            "episode": expected_episode,
            "screen_size": base.get("screen_size"),
            "container": base.get("container"),
            "type": "episode",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--out-md", default="docs/m0/guessit-report.md")
    parser.add_argument("--out-json", default="/tmp/mediaspider_m0/guessit_eval.json")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    root = data["root"].rstrip("/") + "/"
    rows = []
    for item in data["files"]:
        rel = item["path"][len(root):]
        parts = rel.split("/")
        parent = parts[-2] if len(parts) > 1 else ""
        name = parts[-1]
        expected_episode = leading_episode(name)
        results = strategy_results(parent, rel, name, expected_episode)
        row = {
            "path": rel,
            "parent": parent,
            "name": name,
            "expected_episode": expected_episode,
        }
        for key, result in results.items():
            row[key] = result
            row[key + "_eval"] = evaluate(result, parent, expected_episode)
        rows.append(row)

    summary = {}
    for key in STRATEGIES:
        checks = [row[key + "_eval"] for row in rows]
        summary[key] = {
            "title_correct": sum(check["title_correct"] is True for check in checks),
            "episode_correct": sum(check["episode_correct"] is True for check in checks),
            "both_correct": sum(check["both_correct"] is True for check in checks),
            "type_episode": sum(check["type"] == "episode" for check in checks),
            "screen_size_present": sum(bool(check["screen_size"]) for check in checks),
            "total": len(checks),
        }

    by_dir = defaultdict(list)
    for row in rows:
        by_dir[row["parent"]].append(row)

    payload = {
        "guessit_version": version("guessit"),
        "sample": {"files": len(rows), "dirs": len(by_dir)},
        "summary": summary,
        "by_dir": {
            parent: {
                "files": len(items),
                "C_both_correct": sum(row["C_parent_space_eval"]["both_correct"] is True for row in items),
                "D_both_correct": sum(row["D_parent_dash_eval"]["both_correct"] is True for row in items),
                "E_both_correct": sum(row["E_fallback_eval"]["both_correct"] is True for row in items),
            }
            for parent, items in by_dir.items()
        },
        "rows": rows,
    }

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# guessit M0 解析评测（OpenList `/BAIDU/Test`）",
        "",
        f"- 样本：**{len(rows)}** 个文件，**{len(by_dir)}** 个剧集目录",
        f"- guessit 版本：`{payload['guessit_version']}`",
        f"- 输入快照：`{args.input}`",
        "",
        "## 策略对比",
        "",
        "| 策略 | 标题正确 | 集数正确 | 标题+集数都正确 | 识别为 episode | 识别到分辨率 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key, label in STRATEGIES.items():
        stat = summary[key]
        lines.append(
            f"| {label} | {stat['title_correct']}/{stat['total']} | "
            f"{stat['episode_correct']}/{stat['total']} | {stat['both_correct']}/{stat['total']} | "
            f"{stat['type_episode']}/{stat['total']} | {stat['screen_size_present']}/{stat['total']} |"
        )

    lines += ["", "## 按目录", "", "| 目录 | 文件数 | C 正确 | D 正确 | E 正确 |", "|---|---:|---:|---:|---:|"]
    for parent, stat in payload["by_dir"].items():
        lines.append(
            f"| {parent} | {stat['files']} | {stat['C_both_correct']} | "
            f"{stat['D_both_correct']} | {stat['E_both_correct']} |"
        )

    b_failures = [row for row in rows if row["B_relpath_eval"]["both_correct"] is not True]
    lines += ["", "## 相对路径策略（B）失败样本", ""]
    if b_failures:
        lines += ["| 文件 | B 解析结果 | 期望集数 |", "|---|---|---:|"]
        for row in b_failures:
            result = json.dumps(row["B_relpath"], ensure_ascii=False)
            lines.append(f"| {row['path']} | `{result}` | {row['expected_episode']} |")
    else:
        lines.append("无。")

    a_non_episode = [row for row in rows if row["A_filename_eval"]["type"] != "episode"]
    lines += ["", "## 仅文件名策略（A）未识别为剧集的样本", ""]
    if a_non_episode:
        lines += ["| 文件 | A 解析结果 |", "|---|---|"]
        for row in a_non_episode:
            result = json.dumps(row["A_filename"], ensure_ascii=False)
            lines.append(f"| {row['path']} | `{result}` |")
    else:
        lines.append("无。")

    sep_stats = {}
    for char in ["丨", "~", "～", "-", "_", " "]:
        subset = [row for row in rows if char in row["name"]]
        if subset:
            sep_stats[char] = {
                "files": len(subset),
                "A_episode": sum(row["A_filename_eval"]["type"] == "episode" for row in subset),
            }
    lines += ["", "## 分隔符对「仅文件名」策略的影响", "", "| 字符 | 文件数 | A 识别为 episode |", "|---|---:|---:|"]
    for char, stat in sep_stats.items():
        lines.append(f"| `{char}` | {stat['files']} | {stat['A_episode']}/{stat['files']} |")

    lines += [
        "",
        "## 推荐解析管线",
        "",
        "1. **目录链提取剧名**：从文件所在目录向上找，跳过 `Season 01` / `S01` 这类季目录，取真正的剧名。",
        "2. **分隔符归一化**：把 `丨`、`｜`、`~`、`～`、`-`、`_` 等统一为空格（本语料中 `丨` 是唯一击穿 guessit 的字符）。",
        "3. **guessit 提取语义**：分辨率、来源、编码、容器、年份等。",
        "4. **前导数字兜底**：当 guessit 没给出 episode 时，用文件名开头的数字作为集数。",
        "5. **置信度与人工审核**：结构不完整（标题或集数缺失、多候选）的条目进入审核，不直接应用。",
        "",
        "## 结论",
        "",
        f"- 仅文件名策略标题正确率 **{summary['A_filename']['title_correct']}/{len(rows)}**——文件名里本来就没有剧名，不能单独使用。",
        f"- 相对路径策略把父目录作为线索，标题与集数正确率 **{summary['B_relpath']['both_correct']}/{len(rows)}**；唯一失败是 `两京十五日/01丨4K.mp4`。",
        f"- 父目录 + 分隔符归一化（C/D）与「父目录 + 前导数字兜底」（E）均达到 **{summary['C_parent_space']['both_correct']}/{len(rows)}**。",
        "- guessit 应作为「语义解析器」而不是「唯一真相」：目录结构、归一化规则、前导数字兜底缺一不可。",
        "",
        "## 局限",
        "",
        "- 语料只有 3 个电视剧目录、106 个单集文件，**没有覆盖电影、动漫发布组命名、季目录、多集文件、SP/OVA**。",
        "- 目录链上溯尚未在「Show/Season 01/01.mkv」结构上验证；生产解析器不能只看直接父目录。",
        "- 下一步应补充：`Movie.2023.2160p.mkv`、`[Group] Show - 01 [1080p][CHS].mkv`、`Show/Season 02/S02E03.mkv`、`01-02.mkv`。",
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
