#!/usr/bin/env python3
"""M0: evaluate guessit on movie directory structures (Test1).

Usage:
    uv run --with guessit python scripts/guessit_eval_movies.py \
        --input movies.json \
        --out-md docs/m0/guessit-movies-report.md
"""
import argparse
import json
import re
from importlib.metadata import version
from pathlib import Path

from guessit import guessit

YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
TITLE_STRIP_RE = re.compile(r"[\s《》〈〉:：·.,，。!！?？'\"()（）\[\]【】]+")
STRATEGIES = {
    "A_filename": "A. 仅文件名",
    "B_relpath": "B. 相对路径（父目录/文件名）",
    "C_parent_space": "C. 父目录 + 文件名",
    "D_expected_title": "D. 文件名 + expected_title",
    "E_fallback": "E. 父目录做标题 + 文件名提取年份/画质",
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


def extract_year(name: str):
    match = YEAR_RE.search(name)
    return int(match.group(1)) if match else None


def parse(text: str, options: dict | None = None) -> dict:
    try:
        return dict(guessit(text, options or {}))
    except Exception as exc:  # noqa: BLE001
        return {"_error": str(exc)}


def evaluate(result: dict, parent: str, expected_year) -> dict:
    titles = {
        normalize_title(result.get("title")),
        normalize_title(result.get("alternative_title")),
    }
    year = as_int(result.get("year"))
    return {
        "title_correct": normalize_title(parent) in titles,
        "year_correct": (year == expected_year) if expected_year is not None else None,
        "screen_size_present": bool(result.get("screen_size")),
        "source_present": bool(result.get("source")),
        "video_codec_present": bool(result.get("video_codec")),
        "title": result.get("title"),
        "alternative_title": result.get("alternative_title"),
        "year": year,
        "screen_size": result.get("screen_size"),
        "source": result.get("source"),
        "video_codec": result.get("video_codec"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--out-md", default="docs/m0/guessit-movies-report.md")
    parser.add_argument("--out-json", default="/tmp/mediaspider_m0/guessit_movies_eval.json")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    root = data["root"].rstrip("/") + "/"
    rows = []
    for item in data["files"]:
        rel = item["path"][len(root):]
        parts = rel.split("/")
        parent = parts[-2] if len(parts) > 1 else ""
        name = parts[-1]
        expected_year = extract_year(name)

        results = {
            "A_filename": parse(name),
            "B_relpath": parse(rel),
            "C_parent_space": parse(f"{parent} {name}"),
            "D_expected_title": parse(name, {"type": "movie", "expected_title": [parent]}),
            "E_fallback": {
                "title": parent,
                "year": expected_year,
                **{
                    key: parse(name).get(key)
                    for key in ("screen_size", "source", "video_codec", "audio_codec", "container")
                },
            },
        }
        row = {"path": rel, "parent": parent, "name": name, "expected_year": expected_year}
        for key, result in results.items():
            row[key] = result
            row[key + "_eval"] = evaluate(result, parent, expected_year)
        rows.append(row)

    summary = {}
    for key in STRATEGIES:
        checks = [row[key + "_eval"] for row in rows]
        year_checks = [check for check in checks if check["year_correct"] is not None]
        summary[key] = {
            "title_correct": sum(check["title_correct"] for check in checks),
            "year_correct": sum(check["year_correct"] is True for check in year_checks),
            "year_total": len(year_checks),
            "screen_size_present": sum(check["screen_size_present"] for check in checks),
            "source_present": sum(check["source_present"] for check in checks),
            "video_codec_present": sum(check["video_codec_present"] for check in checks),
            "total": len(checks),
        }

    payload = {
        "guessit_version": version("guessit"),
        "sample": {"files": len(rows), "movies": len({row["parent"] for row in rows})},
        "summary": summary,
        "rows": rows,
    }
    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# guessit M0 解析评测：电影（Test1）",
        "",
        f"- 样本：**{len(rows)}** 个文件，**{payload['sample']['movies']}** 部电影",
        f"- guessit 版本：`{payload['guessit_version']}`",
        f"- 输入快照：`{args.input}`",
        "",
        "## 策略对比",
        "",
        "| 策略 | 标题命中目录名 | 年份正确 | 识别到分辨率 | 识别到来源 | 识别到视频编码 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key, label in STRATEGIES.items():
        stat = summary[key]
        lines.append(
            f"| {label} | {stat['title_correct']}/{stat['total']} | "
            f"{stat['year_correct']}/{stat['year_total']} | "
            f"{stat['screen_size_present']}/{stat['total']} | {stat['source_present']}/{stat['total']} | "
            f"{stat['video_codec_present']}/{stat['total']} |"
        )

    lines += [
        "",
        "> 「标题命中目录名」= 主标题或 `alternative_title` 中任意一个等于父目录名。",
        "",
        "## 逐文件（C 策略：父目录 + 文件名）",
        "",
        "| 文件 | 主标题 | 副标题 | 年份 | 期望目录 / 年份 |",
        "|---|---|---|---:|---|",
    ]
    for row in rows:
        result = row["C_parent_space_eval"]
        lines.append(
            f"| {row['path']} | {result['title'] or '—'} | {result['alternative_title'] or '—'} | "
            f"{result['year'] or '—'} | {row['parent']} / {row['expected_year'] or '—'} |"
        )

    failures = [row for row in rows if not row["B_relpath_eval"]["title_correct"]]
    lines += ["", "## B 策略（相对路径）未命中目录名的样本", ""]
    if failures:
        lines += ["| 文件 | B 主标题 | B 副标题 | 期望目录名 |", "|---|---|---|---|"]
        for row in failures:
            result = row["B_relpath_eval"]
            lines.append(
                f"| {row['path']} | {result['title'] or '—'} | "
                f"{result['alternative_title'] or '—'} | {row['parent']} |"
            )
    else:
        lines.append("无。")

    lines += [
        "",
        "## 结论",
        "",
        f"- 仅文件名（A）与相对路径（B）只能命中 **{summary['A_filename']['title_correct']}/4**、"
        f"**{summary['B_relpath']['title_correct']}/4**：`泥面人` 的文件名以年份 / 画质开头，guessit 不会回头看父目录。",
        f"- 父目录 + 文件名（C）命中 **{summary['C_parent_space']['title_correct']}/4**：父目录会被识别为主标题或 `alternative_title`。",
        "- `生化危机：爆发夜` 的主标题仍是英文 `Resident Evil 2026`，中文目录名只进了 `alternative_title`；"
        "刮削时应优先用目录名作为查询词，英文标题作为原名。",
        "- 年份：两个带年份的文件都识别正确；但 `Resident Evil.2026.2026` 让主标题多了一个 `2026`，需要清洗尾部年份。",
        "- 画质：`4KSDR` 没有被识别成 `2160p`；`杜比视界` 被误判为 `release_group`；`中英字幕` 也被误判为 `release_group`。"
        "电影需要补自定义画质 / 字幕标签规则。",
        "",
        "## 局限",
        "",
        "- 只有 3 部电影、4 个文件；未覆盖多版本（1080p/4K）、导演剪辑版、合集、非中文标题。",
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
