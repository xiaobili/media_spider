#!/usr/bin/env python3
"""OpenList write-operation stress test (M0).

Safety rules:
- Only writes inside a fresh ``_mediaspider_write_test_*`` directory under each
  authorized root (default: /123/Test, /BAIDU/Test, /QUARK/Test).
- Never touches existing files.
- Always attempts cleanup in a ``finally`` block.
- Refuses to write without ``--execute``.

Usage:
    # dry run: print the plan, no requests with side effects
    python3 scripts/openlist_write_test.py --config openlist-token.toml

    # execute
    python3 scripts/openlist_write_test.py --config openlist-token.toml --execute
"""
import argparse
import hashlib
import json
import secrets
import sys
import time
import tomllib
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ROOTS = ["/123/Test", "/BAIDU/Test", "/QUARK/Test"]
TEST_PREFIX = "_mediaspider_write_test_"
JSON_TIMEOUT = 60
UPLOAD_TIMEOUT = 180
POLL_TIMEOUT = 30
UPLOAD_VISIBILITY_TIMEOUT = 45
DIR_VISIBILITY_TIMEOUT = 45
POLL_INTERVAL = 0.5


def is_under(path: str, root: str) -> bool:
    path = path.rstrip("/") + "/"
    root = root.rstrip("/") + "/"
    return path.startswith(root) and ".." not in path.split("/")


def synthetic(ok: bool, message: str = "", **extra) -> dict:
    result = {
        "ok": ok,
        "http": 200 if ok else -1,
        "code": 200 if ok else -1,
        "message": message,
        "data": None,
        "elapsed_ms": 0,
    }
    result.update(extra)
    return result


class OpenListClient:
    def __init__(self, endpoint: str, token: str) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.token = token

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        data: bytes | None = None,
        headers: dict | None = None,
        timeout: int = JSON_TIMEOUT,
    ) -> dict:
        url = self.endpoint + path
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", self.token)
        if json_body is not None:
            request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)

        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                http = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            http = exc.code
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "http": -1,
                "code": -1,
                "message": str(exc),
                "data": None,
                "raw": b"",
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
            }

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            payload = {"code": http, "message": raw[:300].decode("utf-8", "replace")}
        ok = http == 200 and payload.get("code") == 200
        return {
            "ok": ok,
            "http": http,
            "code": payload.get("code"),
            "message": payload.get("message"),
            "data": payload.get("data"),
            "raw": raw,
            "elapsed_ms": elapsed_ms,
        }

    def api(self, path: str, body: dict, timeout: int = JSON_TIMEOUT) -> dict:
        return self.request("POST", path, json_body=body, timeout=timeout)

    def list_items(self, path: str) -> dict:
        result = self.api(
            "/api/fs/list",
            {
                "path": path,
                "password": "",
                "page": 1,
                "per_page": 500,
                "refresh": True,
            },
        )
        if result["ok"]:
            data = result.get("data") or {}
            result["items"] = data.get("content") or []
        else:
            result["items"] = []
        return result

    def get_info(self, path: str) -> dict:
        return self.api("/api/fs/get", {"path": path, "password": ""})

    def mkdir(self, path: str) -> dict:
        return self.api("/api/fs/mkdir", {"path": path})

    def put(self, path: str, content: bytes, overwrite: bool = True, mode: str = "all") -> dict:
        if mode == "all":
            header_path = urllib.parse.quote(path, safe="")
        elif mode == "slashes":
            header_path = urllib.parse.quote(path, safe="/")
        elif mode == "raw":
            header_path = path
        else:
            raise ValueError(f"unknown encode mode: {mode}")
        headers = {
            "File-Path": header_path,
            "Overwrite": "true" if overwrite else "false",
            "Content-Type": "application/octet-stream",
        }
        return self.request(
            "PUT",
            "/api/fs/put",
            data=content,
            headers=headers,
            timeout=UPLOAD_TIMEOUT,
        )

    def rename(self, path: str, name: str, overwrite: bool = False) -> dict:
        return self.api(
            "/api/fs/rename",
            {"path": path, "name": name, "overwrite": overwrite},
        )

    def move(self, src_dir: str, dst_dir: str, names: list[str]) -> dict:
        return self.api(
            "/api/fs/move",
            {
                "src_dir": src_dir,
                "dst_dir": dst_dir,
                "names": names,
                "overwrite": False,
                "skip_existing": False,
                "merge": False,
            },
        )

    def remove(self, directory: str, names: list[str]) -> dict:
        return self.api("/api/fs/remove", {"dir": directory, "names": names})

    def download(self, raw_url: str) -> dict:
        url = raw_url if raw_url.startswith("http") else self.endpoint + raw_url
        last_error = None
        for with_auth in (True, False):
            request = urllib.request.Request(url, method="GET")
            if with_auth:
                request.add_header("Authorization", self.token)
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return {
                        "ok": response.status == 200,
                        "http": response.status,
                        "raw": response.read(),
                        "message": "",
                    }
            except urllib.error.HTTPError as exc:
                last_error = f"HTTP {exc.code}: {exc.read()[:200].decode('utf-8', 'replace')}"
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
        return {"ok": False, "http": -1, "raw": b"", "message": last_error or "download failed"}


class RootTest:
    def __init__(self, client: OpenListClient, root: str, iterations: int) -> None:
        self.client = client
        self.root = root.rstrip("/")
        self.iterations = iterations
        self.test_dir: str | None = None
        self.results: list[dict] = []
        self.notes: list[str] = []
        self.put_mode: str | None = None
        self.upload_attempts: list[dict] = []
        self.cleanup_ok: bool | None = None
        self.timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    def record(self, label: str, result: dict, expect_ok: bool = True, skipped: bool = False) -> dict:
        actual = result.get("ok", False)
        passed = actual == expect_ok and not skipped
        entry = {
            "label": label,
            "expected_ok": expect_ok,
            "actual_ok": actual,
            "passed": passed,
            "skipped": skipped,
            "http": result.get("http"),
            "code": result.get("code"),
            "message": result.get("message"),
            "elapsed_ms": result.get("elapsed_ms", 0),
        }
        self.results.append(entry)
        prefix = "SKIP" if skipped else ("PASS" if passed else "FAIL")
        print(f"  {prefix} {label} http={entry['http']} code={entry['code']} "
              f"{entry['elapsed_ms']}ms {entry['message'] or ''}")
        return entry

    def _new_test_dir(self) -> str:
        existing_res = self.client.list_items(self.root)
        self.record("list root", existing_res)
        if not existing_res["ok"]:
            raise RuntimeError(f"cannot list root {self.root}")
        existing = {item.get("name") for item in existing_res.get("items", [])}
        while True:
            name = f"{TEST_PREFIX}{self.timestamp}_{secrets.token_hex(2)}"
            if name not in existing:
                break
        path = f"{self.root}/{name}"
        if not is_under(path, self.root):
            raise RuntimeError(f"test dir escaped root: {path}")
        return path

    def _put_with_fallback(self, name: str, content: bytes, overwrite: bool = True) -> dict:
        path = f"{self.test_dir}/{name}"
        last = synthetic(False, "no put mode attempted")
        modes = ["all", "slashes"] + (["raw"] if path.isascii() else [])
        for mode in modes:
            result = self.client.put(path, content, overwrite=overwrite, mode=mode)
            last = result
            self.upload_attempts.append(
                {
                    "name": name,
                    "mode": mode,
                    "ok": result["ok"],
                    "http": result["http"],
                    "code": result["code"],
                    "message": result["message"],
                    "elapsed_ms": result["elapsed_ms"],
                }
            )
            if result["ok"]:
                self.put_mode = self.put_mode or mode
                result["message"] = f"{result.get('message')} (mode={mode})"
                return result
            if result["http"] == 403:
                break
        return last

    def _put(self, name: str, content: bytes, overwrite: bool = True) -> dict:
        mode = self.put_mode or "all"
        path = f"{self.test_dir}/{name}"
        result = self.client.put(path, content, overwrite=overwrite, mode=mode)
        result["message"] = f"{result.get('message')} (mode={mode})"
        return result

    def _wait_exists(self, path: str, timeout: int = POLL_TIMEOUT) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.client.get_info(path)["ok"]:
                return True
            time.sleep(POLL_INTERVAL)
        return False

    def _retry_write(self, label: str, fn, attempts: int = 3, delay: float = 1.5) -> dict:
        result = synthetic(False, "not attempted")
        for attempt in range(1, attempts + 1):
            result = fn()
            self.record(label if attempt == 1 else f"{label} (retry {attempt})", result)
            if result["ok"]:
                return result
            message = result.get("message") or ""
            transient = result.get("code") == 500 and any(
                token in message
                for token in ("object not found", "upload proof fail", "网盘请求异常")
            )
            if not transient or attempt == attempts:
                return result
            time.sleep(delay * attempt)
        return result

    def _wait_visible(self, name: str, timeout: int = UPLOAD_VISIBILITY_TIMEOUT) -> bool:
        """Require both GET and LIST to agree before treating an upload as settled."""
        path = f"{self.test_dir}/{name}"
        deadline = time.time() + timeout
        while time.time() < deadline:
            info = self.client.get_info(path)
            listing = self.client.list_items(self.test_dir)
            names = {item.get("name") for item in listing.get("items", [])} if listing["ok"] else set()
            if info["ok"] and name in names:
                return True
            time.sleep(1.0)
        return False

    def _wait_visible_dir(self, name: str, timeout: int = DIR_VISIBILITY_TIMEOUT) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            listing = self.client.list_items(self.test_dir)
            if listing["ok"] and any(
                item.get("is_dir") and item.get("name") == name
                for item in listing.get("items", [])
            ):
                return True
            time.sleep(1.0)
        return False

    def _wait_upload(self, name: str, timeout: int = UPLOAD_VISIBILITY_TIMEOUT) -> bool:
        ok = self._wait_visible(name, timeout=timeout)
        self.record(
            f"verify upload {name}",
            synthetic(ok, "" if ok else f"not visible after {timeout}s"),
        )
        return ok

    def _wait_gone(self, path: str, timeout: int = POLL_TIMEOUT) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.client.get_info(path)["ok"]:
                return True
            time.sleep(POLL_INTERVAL)
        return False

    def _verify_download(self, label: str, path: str, expected: bytes) -> bool:
        info = self.client.get_info(path)
        self.record(f"get {label}", info)
        if not info["ok"]:
            return False
        data = info.get("data") or {}
        size_ok = data.get("size") == len(expected)
        self.record(
            f"verify {label} size",
            synthetic(size_ok, "" if size_ok else f"size={data.get('size')} expected={len(expected)}"),
        )
        raw_url = data.get("raw_url")
        if not raw_url:
            self.record(f"download {label}", synthetic(False, "response has no raw_url"))
            return False
        downloaded = self.client.download(raw_url)
        content_ok = downloaded["ok"] and downloaded["raw"] == expected
        self.record(
            f"download+verify {label}",
            synthetic(
                content_ok,
                "" if content_ok else f"download ok={downloaded['ok']} {downloaded.get('message')}",
            ),
        )
        return content_ok

    def _remove_tree(self, path: str) -> None:
        if not is_under(path, self.test_dir or ""):
            raise RuntimeError(f"refusing to remove outside test dir: {path}")
        listing = self.client.list_items(path)
        self.record(f"cleanup list {path}", listing)
        if not listing["ok"]:
            return
        files = [item.get("name") for item in listing.get("items", []) if not item.get("is_dir")]
        dirs = [item.get("name") for item in listing.get("items", []) if item.get("is_dir")]
        if files:
            self.record(f"cleanup files in {path}", self.client.remove(path, files))
        for directory in dirs:
            child = f"{path.rstrip('/')}/{directory}"
            self._remove_tree(child)
            self.record(f"cleanup dir {child}", self.client.remove(path, [directory]))

    def _cleanup(self) -> None:
        if not self.test_dir:
            self.cleanup_ok = None
            return
        print(f"  cleanup {self.test_dir}")
        try:
            self._remove_tree(self.test_dir)
            removed = self.client.remove(self.root, [Path(self.test_dir).name])
            self.record("remove test dir", removed)
            gone = self._wait_gone(self.test_dir)
            self.record("verify test dir removed", synthetic(gone, "" if gone else "still present"))
            self.cleanup_ok = bool(removed["ok"] and gone)
        except Exception as exc:  # noqa: BLE001
            self.record("cleanup", synthetic(False, str(exc)))
            self.cleanup_ok = False
        if not self.cleanup_ok:
            self.notes.append(f"cleanup incomplete; manual check needed: {self.test_dir}")

    def _exercise(self) -> None:
        hello = f"hello from mediaspider\nroot={self.root}\nts={self.timestamp}\n".encode()
        chinese = f"中文内容 unicode ok\nroot={self.root}\nts={self.timestamp}\n".encode()
        nfo1 = '<?xml version="1.0" encoding="utf-8"?>\n<episode><title>测试一</title></episode>\n'.encode()
        nfo2 = '<?xml version="1.0" encoding="utf-8"?>\n<episode><title>测试二</title></episode>\n'.encode()
        binary = (b"mediaspider-binary-test\n" * 4096)[:65536]
        small_binary = (b"mediaspider-small-binary\n" * 64)[:1024]
        large_text = (b"mediaspider-large-text\n" * 4096)[:65536]

        uploads = [
            ("hello.txt", hello, "upload hello.txt"),
            ("中文 文件名.txt", chinese, "upload 中文 文件名.txt"),
            ("episode.nfo", nfo1, "upload episode.nfo"),
            ("small.bin", small_binary, "upload small.bin (1 KiB)"),
            ("large.txt", large_text, "upload large.txt (64 KiB)"),
            ("payload.bin", binary, "upload payload.bin (64 KiB)"),
        ]
        for name, content, label in uploads:
            result = self._put_with_fallback(name, content)
            self.record(label, result)
            if result["ok"]:
                self._wait_upload(name)
            else:
                self.record(f"verify upload {name}", synthetic(False, "upload failed"), skipped=True)

        listing = self.client.list_items(self.test_dir)
        self.record("list test dir", listing)
        names = {unicodedata.normalize("NFC", item.get("name", "")) for item in listing.get("items", [])}
        expected = {
            unicodedata.normalize("NFC", name)
            for name in [
                "hello.txt",
                "中文 文件名.txt",
                "episode.nfo",
                "small.bin",
                "large.txt",
                "payload.bin",
            ]
        }
        missing = expected - names
        self.record(
            "verify uploaded names",
            synthetic(not missing, f"missing={sorted(missing)}" if missing else ""),
        )

        self._verify_download("hello.txt", f"{self.test_dir}/hello.txt", hello)
        self._verify_download("中文 文件名.txt", f"{self.test_dir}/中文 文件名.txt", chinese)
        self._verify_download("small.bin", f"{self.test_dir}/small.bin", small_binary)
        self._verify_download("large.txt", f"{self.test_dir}/large.txt", large_text)
        self._verify_download("payload.bin", f"{self.test_dir}/payload.bin", binary)

        current = "hello.txt"
        for index in range(1, self.iterations + 1):
            target = f"renamed_{index}.txt"
            result = self._retry_write(
                f"rename {current} -> {target}",
                lambda current=current, target=target: self.client.rename(
                    f"{self.test_dir}/{current}", target
                ),
            )
            if not result["ok"]:
                break
            current = target
            self.record(
                f"verify rename {target}",
                synthetic(self._wait_exists(f"{self.test_dir}/{target}")),
            )
        if current != "hello.txt":
            result = self._retry_write(
                f"rename {current} -> hello.txt",
                lambda current=current: self.client.rename(
                    f"{self.test_dir}/{current}", "hello.txt"
                ),
            )
            if result["ok"]:
                current = "hello.txt"

        sub = f"{self.test_dir}/sub"
        mkdir_sub = self.client.mkdir(sub)
        self.record("mkdir sub", mkdir_sub)
        sub_visible = mkdir_sub["ok"] and self._wait_visible_dir("sub", timeout=DIR_VISIBILITY_TIMEOUT)
        self.record(
            "verify mkdir sub",
            synthetic(sub_visible, "" if sub_visible else f"not visible after {DIR_VISIBILITY_TIMEOUT}s"),
        )
        if mkdir_sub["ok"] and sub_visible:
            moved = self._retry_write(
                f"move {current} -> sub/",
                lambda: self.client.move(self.test_dir, sub, [current]),
            )
            if moved["ok"]:
                self.record(
                    "verify move",
                    synthetic(self._wait_exists(f"{sub}/{current}")),
                )
                back = self._retry_write(
                    f"move sub/{current} -> back",
                    lambda: self.client.move(sub, self.test_dir, [current]),
                )
                if back["ok"]:
                    self.record(
                        "verify move back",
                        synthetic(self._wait_exists(f"{self.test_dir}/{current}")),
                    )
        else:
            self.notes.append("mkdir sub did not become visible; move skipped")

        overwrite_false = self._put("episode.nfo", nfo2, overwrite=False)
        self.record("upload episode.nfo overwrite=false (expected fail)", overwrite_false, expect_ok=False)
        if overwrite_false["ok"]:
            self.notes.append("driver ignored Overwrite=false and overwrote an existing file")

        overwrite_true = self._put("episode.nfo", nfo2, overwrite=True)
        self.record("upload episode.nfo overwrite=true", overwrite_true)
        visible = overwrite_true["ok"] and self._wait_exists(
            f"{self.test_dir}/episode.nfo", timeout=UPLOAD_VISIBILITY_TIMEOUT
        )
        if overwrite_true["ok"] and not visible:
            self.notes.append("overwrite upload returned success but file was not visible; retrying once")
            retry = self._put("episode.nfo", nfo2, overwrite=True)
            self.record("retry upload episode.nfo overwrite=true", retry)
            visible = retry["ok"] and self._wait_exists(
                f"{self.test_dir}/episode.nfo", timeout=UPLOAD_VISIBILITY_TIMEOUT
            )
        if visible:
            self._verify_download("episode.nfo (overwritten)", f"{self.test_dir}/episode.nfo", nfo2)
        elif overwrite_true["ok"]:
            self.record("verify overwrite episode.nfo", synthetic(False, "file not visible"))

        # Safe overwrite strategy: upload a temp file, then rename over the target.
        safe_a = b'<?xml version="1.0" encoding="utf-8"?>\n<episode><title>safe-A</title></episode>\n'
        safe_b = b'<?xml version="1.0" encoding="utf-8"?>\n<episode><title>safe-B</title></episode>\n'
        safe_path = f"{self.test_dir}/safe.nfo"
        temp_path = f"{self.test_dir}/safe.tmp.nfo"
        self.record("upload safe.nfo (A)", self._put_with_fallback("safe.nfo", safe_a))
        self._wait_upload("safe.nfo")
        self.record("upload safe.tmp.nfo (B)", self._put_with_fallback("safe.tmp.nfo", safe_b))
        self._wait_upload("safe.tmp.nfo")
        renamed_safe = self._retry_write(
            "rename safe.tmp.nfo -> safe.nfo (overwrite)",
            lambda: self.client.rename(temp_path, "safe.nfo", overwrite=True),
        )
        safe_ok = renamed_safe["ok"] and self._verify_download(
            "safe.nfo via temp+rename", safe_path, safe_b
        )
        if not safe_ok:
            self.notes.append(
                "temp+rename overwrite did not produce the expected content; trying remove+upload"
            )
            self.record("remove safe.nfo", self.client.remove(self.test_dir, ["safe.nfo"]))
            uploaded_safe = self._put_with_fallback("safe.nfo", safe_b)
            self.record("re-upload safe.nfo (B)", uploaded_safe)
            if uploaded_safe["ok"]:
                self._wait_upload("safe.nfo")
                self._verify_download("safe.nfo via remove+upload", safe_path, safe_b)

        missing_rename = self.client.rename(f"{self.test_dir}/missing.txt", "missing2.txt")
        self.record("rename missing file (expected fail)", missing_rename, expect_ok=False)
        if missing_rename["ok"]:
            self.notes.append("rename of a missing file returned success; path validation is weak")

    def run(self) -> dict:
        print(f"\n=== {self.root} ===")
        try:
            self.test_dir = self._new_test_dir()
        except Exception as exc:  # noqa: BLE001
            self.record("prepare test dir", synthetic(False, str(exc)))
            return self.as_dict()

        mkdir = self.client.mkdir(self.test_dir)
        self.record("mkdir test dir", mkdir)
        if not mkdir["ok"]:
            self.test_dir = None
            return self.as_dict()

        try:
            self._exercise()
        except Exception as exc:  # noqa: BLE001
            self.record("exercise", synthetic(False, str(exc)))
        finally:
            self._cleanup()
        return self.as_dict()

    def as_dict(self) -> dict:
        total = len(self.results)
        passed = sum(1 for item in self.results if item["passed"])
        return {
            "root": self.root,
            "test_dir": self.test_dir,
            "put_mode": self.put_mode,
            "timestamp": self.timestamp,
            "results": self.results,
            "upload_attempts": self.upload_attempts,
            "notes": self.notes,
            "cleanup_ok": self.cleanup_ok,
            "total": total,
            "passed": passed,
            "failed": total - passed,
        }


def build_report(runs: list[dict], started_at: str, finished_at: str, args) -> str:
    lines = [
        "# OpenList 写操作压测报告（M0）",
        "",
        f"- 开始：`{started_at}`",
        f"- 结束：`{finished_at}`",
        f"- 授权根目录：{', '.join(f'`{root}`' for root in args.roots)}",
        f"- 指令：每个根目录下新建 `{TEST_PREFIX}*` 专用目录，测试后清理",
        "",
        "## 总览",
        "",
        "| 根目录 | 操作数 | 通过 | 失败 | 上传编码 | 清理 | 结论 |",
        "|---|---:|---:|---:|---|---|---|",
    ]
    for run in runs:
        cleanup = "✅" if run["cleanup_ok"] else ("❌" if run["cleanup_ok"] is False else "—")
        status = "✅ 通过" if run["failed"] == 0 and run["cleanup_ok"] else "⚠️ 有问题"
        lines.append(
            f"| `{run['root']}` | {run['total']} | {run['passed']} | {run['failed']} | "
            f"{run['put_mode'] or '—'} | {cleanup} | {status} |"
        )

    for run in runs:
        lines += [
            "",
            f"## `{run['root']}`",
            "",
            f"- 测试目录：`{run['test_dir'] or '—'}`",
            f"- 上传编码：`{run['put_mode'] or '未成功'}`",
            f"- 清理：{'成功' if run['cleanup_ok'] else '失败或未执行'}",
        ]
        if run["notes"]:
            lines.append("- 备注：")
            for note in run["notes"]:
                lines.append(f"  - {note}")
        if run.get("upload_attempts"):
            lines += [
                "",
                "上传模式尝试：",
                "",
                "| 文件 | 模式 | 结果 | HTTP | Code | 耗时 ms | 信息 |",
                "|---|---|---|---:|---:|---:|---|",
            ]
            for attempt in run["upload_attempts"]:
                lines.append(
                    f"| {attempt['name']} | {attempt['mode']} | "
                    f"{'成功' if attempt['ok'] else '失败'} | {attempt['http']} | "
                    f"{attempt['code']} | {attempt['elapsed_ms']} | {attempt['message'] or ''} |"
                )
        lines += [
            "",
            "| 操作 | 预期 | 实际 | HTTP | Code | 耗时 ms | 信息 |",
            "|---|---|---|---:|---:|---:|---|",
        ]
        for item in run["results"]:
            expected = "成功" if item["expected_ok"] else "失败"
            actual = "成功" if item["actual_ok"] else "失败"
            if item["skipped"]:
                actual = "跳过"
            lines.append(
                f"| {item['label']} | {expected} | {actual} | {item['http']} | "
                f"{item['code']} | {item['elapsed_ms']} | {item['message'] or ''} |"
            )

    lines += [
        "",
        "## 对实现的含义",
        "",
        "- 写操作必须逐项检查 `code == 200`；HTTP 200 不等于业务成功。",
        "- 上传路径使用 `File-Path` 头，报告中的「上传编码」记录了哪种编码在该驱动上生效。",
        "- `Overwrite=false` 的行为按驱动而异；实现必须在覆盖前自行备份，不能只依赖服务端拒绝。",
        "- 直接覆盖（`Overwrite=true`）在 QUARK 上可能返回 200 但文件不可见，甚至重试报 `43010 upload proof fail`；"
        "优先使用「上传临时文件 → rename 覆盖」或「备份 → 删除 → 上传」。",
        "- 上传 / mkdir / move 之后都要轮询验证，QUARK 存在明显的最终一致性窗口。",
        "- 清理失败时，报告会给出残留测试目录路径；测试目录名始终以 `_mediaspider_write_test_` 开头。",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="openlist-token.toml")
    parser.add_argument("--roots", default=",".join(DEFAULT_ROOTS))
    parser.add_argument("--iterations", type=int, default=5)
    parser.add_argument("--execute", action="store_true", help="actually perform writes")
    parser.add_argument("--out-md", default="docs/m0/openlist-write-report.md")
    parser.add_argument("--out-json", default="/tmp/mediaspider_m0/openlist_write_results.json")
    args = parser.parse_args()

    args.roots = [root.strip().rstrip("/") for root in args.roots.split(",") if root.strip()]
    for root in args.roots:
        if not root.startswith("/") or ".." in root.split("/"):
            print(f"invalid root: {root}", file=sys.stderr)
            return 2

    if not args.execute:
        print("DRY RUN — no write requests will be sent.")
        print("Authorized roots:")
        for root in args.roots:
            print(f"  {root}")
        print(f"Per root: mkdir {TEST_PREFIX}<timestamp>_<rand>, upload 4 files, rename x{args.iterations}, "
              "mkdir sub, move, overwrite tests, cleanup.")
        print("Add --execute to run.")
        return 0

    with Path(args.config).open("rb") as config_file:
        config = tomllib.load(config_file)["openlist"]
    client = OpenListClient(config["endpoint"], config["api_token"])

    started_at = datetime.now(timezone.utc).isoformat()
    runs = [RootTest(client, root, args.iterations).run() for root in args.roots]
    finished_at = datetime.now(timezone.utc).isoformat()

    report = build_report(runs, started_at, finished_at, args)
    out_md = Path(args.out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(report, encoding="utf-8")
    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + report)
    print(f"written: {out_md}")
    print(f"written: {out_json}")
    return 0 if all(run["failed"] == 0 and run["cleanup_ok"] for run in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
