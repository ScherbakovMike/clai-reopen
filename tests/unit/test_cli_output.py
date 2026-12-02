import io
import sys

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
