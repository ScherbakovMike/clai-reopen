"""A local stand-in for GitHub's "latest release" API and its downloads, for testing updates.

    srv = FakeGitHub("0.3.0", {"clai-reopen-0.3.0-linux-x64.tar.gz": Path(...)}).start()
    env["CLAI_REOPEN_UPDATE_API"] = srv.api_url     # clai-reopen then asks this server instead of GitHub
    ...
    srv.stop()

Like GitHub it publishes each file's SHA-256 (the asset's "digest") and a SHA256SUMS file, and answers a
repeated request with the same ETag by 304. Switches for the failure cases: `wrong_digest` (a checksum
that doesn't match the file), `digests=False` (only the SHA256SUMS file), `rate_limited` (403).
"""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OWNER_REPO = "ScherbakovMike/clai-reopen"


class FakeGitHub:
    def __init__(self, version: str, files: dict[str, Path], *, notes: str = "Test release."):
        self.version = version
        self.files = {name: Path(p) for name, p in files.items()}
        self.notes = notes
        self.wrong_digest = False
        self.digests = True
        self.rate_limited = False
        self.requests: list[tuple[str, str | None]] = []  # (path, If-None-Match)
        self._server: ThreadingHTTPServer | None = None

    # -- what it serves --------------------------------------------------------------------------------
    @property
    def base(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def api_url(self) -> str:
        return f"{self.base}/repos/{OWNER_REPO}/releases/latest"

    def sha256(self, name: str) -> str:
        return hashlib.sha256(self.files[name].read_bytes()).hexdigest()

    def sums_name(self) -> str:
        return f"clai-reopen-{self.version}-SHA256SUMS.txt"

    def sums(self) -> bytes:
        return "".join(f"{self.sha256(n)}  {n}\n" for n in sorted(self.files)).encode()

    def release(self) -> dict:
        assets = []
        for name, path in sorted(self.files.items()):
            a = {"name": name, "size": path.stat().st_size, "browser_download_url": f"{self.base}/download/{name}"}
            if self.digests:
                a["digest"] = "sha256:" + ("0" * 64 if self.wrong_digest else self.sha256(name))
            assets.append(a)
        sums = self.sums()
        assets.append({"name": self.sums_name(), "size": len(sums),
                       "browser_download_url": f"{self.base}/download/{self.sums_name()}"})
        return {"tag_name": f"v{self.version}", "name": f"clai-reopen v{self.version}", "body": self.notes,
                "html_url": f"https://github.com/{OWNER_REPO}/releases/tag/v{self.version}", "draft": False,
                "prerelease": False, "assets": assets}

    # -- server ---------------------------------------------------------------------------------------
    def start(self) -> FakeGitHub:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json", headers=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_GET(self):
                fake.requests.append((self.path, self.headers.get("If-None-Match")))
                if fake.rate_limited:
                    return self._send(403, b'{"message": "API rate limit exceeded"}',
                                      headers={"X-RateLimit-Remaining": "0"})
                if self.path == f"/repos/{OWNER_REPO}/releases/latest":
                    body = json.dumps(fake.release()).encode()
                    etag = '"' + hashlib.sha256(body).hexdigest()[:20] + '"'
                    if self.headers.get("If-None-Match") == etag:
                        return self._send(304, b"", headers={"ETag": etag})
                    return self._send(200, body, headers={"ETag": etag})
                if self.path.startswith("/download/"):
                    name = self.path.removeprefix("/download/")
                    if name == fake.sums_name():
                        return self._send(200, fake.sums(), "text/plain")
                    if name in fake.files:
                        return self._send(200, fake.files[name].read_bytes(), "application/octet-stream")
                return self._send(404, b'{"message": "Not Found"}')

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, name="fake-github", daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> FakeGitHub:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
