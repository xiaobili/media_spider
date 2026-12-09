#!/usr/bin/env python3
"""Read-only recursive listing of an OpenList directory.

Usage:
    python3 scripts/openlist_list.py \
        --config openlist-token.toml \
        --root /BAIDU/Test \
        --out m0-files.json

The token is read from the TOML config and never printed.
"""
import argparse
import json
import sys
import tomllib
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

PER_PAGE = 500
MAX_DEPTH = 12


class OpenList:
    def __init__(self, endpoint: str, token: str, refresh: bool = False) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.token = token
        self.refresh = refresh

    def _post(self, path: str, payload: dict, bearer: bool = False) -> dict:
        request = urllib.request.Request(
            self.endpoint + path,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
        )
        request.add_header("Content-Type", "application/json")
        request.add_header("Authorization", f"Bearer {self.token}" if bearer else self.token)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            return {"code": exc.code, "message": body}
        except Exception as exc:  # noqa: BLE001
            return {"code": -1, "message": str(exc)}

    def list_dir(self, path: str) -> list[dict]:
        items: list[dict] = []
        page = 1
        while True:
            payload = {
                "path": path,
                "password": "",
                "page": page,
                "per_page": PER_PAGE,
                "refresh": self.refresh,
            }
            result = self._post("/api/fs/list", payload)
            if result.get("code") != 200 and page == 1:
                result = self._post("/api/fs/list", payload, bearer=True)
            if result.get("code") != 200:
                raise RuntimeError(
                    f"list {path!r} failed: {result.get('code')} {result.get('message')}"
                )
            data = result.get("data") or {}
            content = data.get("content") or []
            items.extend(content)
            if not content or len(content) < PER_PAGE:
                break
            page += 1
        return items

    def walk(self, path: str, depth: int = 0) -> list[dict]:
        if depth > MAX_DEPTH:
            raise RuntimeError(f"max depth reached at {path}")
        files: list[dict] = []
        for item in self.list_dir(path):
            name = item.get("name", "")
            child = path.rstrip("/") + "/" + name
            if item.get("is_dir"):
                try:
                    files.extend(self.walk(child, depth + 1))
                except RuntimeError as exc:
                    print(f"[warn] {exc}", file=sys.stderr)
            else:
                files.append(
                    {
                        "path": child,
                        "name": name,
                        "size": item.get("size"),
                        "modified": item.get("modified"),
                    }
                )
        return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="openlist-token.toml")
    parser.add_argument("--root", default="/BAIDU/Test")
    parser.add_argument("--out", default="m0-files.json")
    parser.add_argument("--refresh", action="store_true", help="force OpenList listing cache refresh")
    args = parser.parse_args()

    with Path(args.config).open("rb") as config_file:
        config = tomllib.load(config_file)["openlist"]

    client = OpenList(config["endpoint"], config["api_token"], refresh=args.refresh)
    print(f"listing {args.root} ...")
    files = client.walk(args.root)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({"root": args.root, "files": files}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    extensions = Counter(Path(item["name"]).suffix.lower() or "<none>" for item in files)
    print(f"files: {len(files)}")
    print(f"extensions: {dict(extensions.most_common(20))}")
    print(f"written: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
