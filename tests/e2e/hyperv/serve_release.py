#!/usr/bin/env python3
"""Serve release files as a stand-in GitHub until stopped (tests/e2e/update/fake_github.py, copied next to it).

    python3 serve_release.py VERSION URL_FILE FILE...

Writes the latest-release API address, for CLAI_REOPEN_UPDATE_API, to URL_FILE.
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
while True:
    time.sleep(3600)
