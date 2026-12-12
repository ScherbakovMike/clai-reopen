#!/usr/bin/env python3
"""Serve release files as a stand-in GitHub until stopped (tests/e2e/update/fake_github.py, copied next to it).

    python3 serve_release.py VERSION URL_FILE FILE...

Writes the latest-release API address, for CLAI_REOPEN_UPDATE_API, to URL_FILE. A newer release can come out
while it runs: write "VERSION DIR" to URL_FILE.next and it serves that version's files in DIR from then on.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_github import FakeGitHub  # noqa: E402

version, url_file, *files = sys.argv[1:]
srv = FakeGitHub(version, {Path(f).name: Path(f) for f in files}).start()
Path(url_file).write_text(srv.api_url)
print(f"serving {len(files)} files of {version} at {srv.api_url}", flush=True)
nxt = Path(url_file + ".next")
while True:
    time.sleep(0.5)
    if nxt.exists():
        version, folder = nxt.read_text().split()
        srv.files = {p.name: p for p in Path(folder).iterdir() if p.name.startswith(f"clai-reopen-{version}-")}
        srv.version = version
        nxt.unlink()
        print(f"now serving {len(srv.files)} files of {version}", flush=True)
