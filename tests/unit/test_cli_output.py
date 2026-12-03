import io
import logging
import sys

import pytest

from clai_reopen import cli


def test_redirected_output_is_utf8_whatever_the_code_page(monkeypatch):
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1251")  # a redirected stdout on a Russian Windows
    monkeypatch.setattr(sys, "stdout", out)
    cli._safe_output()
    print("WSL · Ubuntu ← 🚀 fix")
    out.flush()
    assert raw.getvalue().decode("utf-8").strip() == "WSL · Ubuntu ← 🚀 fix"


def test_no_console_streams_is_fine(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cli._safe_output()


@pytest.mark.parametrize("argv,verbose", [
    (["list", "-v"], True),  # documented as `clai-reopen list -v`
    (["-v", "list"], True),
    (["list"], False),
    (["doctor", "--verbose", "--env", "win:"], True),
    (["open", "--dry-run", "-v", "abc"], True),
])
def test_verbose_before_or_after_the_command(argv, verbose):
    args = cli.build_parser().parse_args(argv)
    assert args.verbose is verbose


def test_every_command_accepts_verbose():
    p = cli.build_parser()
    for argv in (["snapshot"], ["gui"], ["agent"], ["hook", "status"], ["autostart", "status"], ["dismiss", "x"]):
        assert p.parse_args([*argv, "-v"]).verbose is True


def test_env_filter_reaches_discovery(monkeypatch):
    from clai_reopen import sources
    from clai_reopen.detect import scan

    seen = {}

    def fake_discover(cfg, store=None, include_wsl=True, boot_stopped=True, env_filter=None):
        seen["env_filter"] = env_filter
        return []

    monkeypatch.setattr(sources, "discover", fake_discover)
    monkeypatch.setattr(scan, "scan_all", lambda *a, **kw: [])
    cli.do_scan(cli.build_parser().parse_args(["list", "--env", "win:pc"]))
    assert seen["env_filter"] == "win:pc"


def test_log_rollover_failure_keeps_logging(tmp_path, monkeypatch):
    """On Windows the rename fails while another clai-reopen process has the log open."""
    h = cli._LogFileHandler(tmp_path / "x.log", maxBytes=10, backupCount=2, encoding="utf-8")

    def locked(*a, **kw):
        raise PermissionError("in use")

    monkeypatch.setattr(h, "rotate", locked)
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, "a message longer than ten bytes", None, None)
    h.emit(rec)
    h.emit(rec)
    h.close()
    assert (tmp_path / "x.log").read_text(encoding="utf-8").count("a message") == 2
