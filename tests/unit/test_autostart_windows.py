"""Startup at sign-in on Windows, against a throwaway registry key (never the real Run key)."""

from __future__ import annotations

import sys
import uuid

import pytest

from clai_reopen import APP_NAME, autostart

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")


@pytest.fixture
def run_key(monkeypatch):
    """A Run key path under HKCU that doesn't exist yet, as on a new user profile; removed afterwards."""
    import winreg

    base = rf"Software\clai-reopen-tests\{uuid.uuid4()}"
    key = base + r"\Run"
    monkeypatch.setattr(autostart, "RUN_KEY", key)
    yield key
    for path in (key, base):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            pass
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\clai-reopen-tests")
    except OSError:  # another run's key is still there
        pass


def test_enable_creates_a_missing_run_key(run_key):
    import winreg

    with pytest.raises(FileNotFoundError):
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key)
    assert autostart._win_status() is None
    assert autostart._win_disable() == "was not enabled"

    cmd = [r"C:\Program Files\x y\clai-reopen-gui.exe", "agent", "--autostart"]
    autostart._win_enable(cmd)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key) as k:
        assert winreg.QueryValueEx(k, APP_NAME)[0] == r'"C:\Program Files\x y\clai-reopen-gui.exe" agent --autostart'
    assert autostart._win_status() == autostart.command_line(cmd)

    assert autostart._win_disable() == "disabled"
    assert autostart._win_status() is None
