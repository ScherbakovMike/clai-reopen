"""The window's languages: picking one from the system, plural rules, the translation files, and the window
built (and rebuilt) in each language."""

from __future__ import annotations

import json
import locale
import sys
import time
from pathlib import Path

import pytest

from clai_reopen import config, i18n

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import i18n as i18n_tool  # noqa: E402  (tools/i18n.py)


@pytest.fixture
def no_override(monkeypatch):
    """Let the setting and the system decide (conftest pins English with $CLAI_REOPEN_LANGUAGE)."""
    monkeypatch.delenv(i18n.ENV, raising=False)


# -- choosing the language ------------------------------------------------------------------------
@pytest.mark.parametrize("tag, code", [
    ("ru_RU.UTF-8", "ru"), ("de_DE@euro", "de"), ("en_US", "en"), ("fr-CA", "fr"), ("es_419", "es"),
    ("ja_JP.eucJP", "ja"), ("ko-KR", "ko"), ("id_ID", "id"), ("in_ID", "id"),
    ("zh-Hans-CN", "zh_CN"), ("zh_TW", "zh_CN"), ("zh_CN.GB18030", "zh_CN"),
    ("pt-PT", "pt_BR"), ("pt_BR", "pt_BR"), ("pt", "pt_BR"),
    ("C", None), ("POSIX", None), ("C.UTF-8", None), ("", None), ("nl_NL", None), ("sr_RS@latin", None),
])
def test_match_reads_the_tags_systems_write(tag, code):
    assert i18n.match(tag) == code


def test_detect_takes_the_first_language_the_app_has(monkeypatch):
    monkeypatch.setattr(i18n, "system_languages", lambda: ["nl_NL", "C", "de_DE.UTF-8", "fr_FR"])
    assert i18n.detect() == "de"
    monkeypatch.setattr(i18n, "system_languages", lambda: ["nl_NL"])
    assert i18n.detect() == "en"  # nothing it has: English
    monkeypatch.setattr(i18n, "system_languages", lambda: [])
    assert i18n.detect() == "en"


def test_linux_reads_language_then_lc_all_lc_messages_lang(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "ja_JP.UTF-8")
    assert i18n.detect() == "ja"
    monkeypatch.setenv("LC_MESSAGES", "ko_KR.UTF-8")
    assert i18n.detect() == "ko"
    monkeypatch.setenv("LANGUAGE", "nl:pt_BR:en")  # a list, most preferred first
    assert i18n.system_languages()[:3] == ["nl", "pt_BR", "en"]
    assert i18n.detect() == "pt_BR"


def test_mac_preferred_languages_are_parsed():
    out = '(\n    "zh-Hans-CN",\n    "en-US"\n)\n'
    assert i18n.parse_apple_languages(out) == ["zh-Hans-CN", "en-US"]
    assert i18n.parse_apple_languages("(\n    en,\n    de\n)\n") == ["en", "de"]
    assert i18n.parse_apple_languages("") == []


def test_windows_language_ids_map_to_languages():
    # GetUserDefaultUILanguage gives a LANGID; Python's table turns it into a locale name
    assert i18n.match(locale.windows_locale[0x0419]) == "ru"
    assert i18n.match(locale.windows_locale[0x0804]) == "zh_CN"
    assert i18n.match(locale.windows_locale[0x0416]) == "pt_BR"
    assert i18n.match(locale.windows_locale[0x0409]) == "en"


@pytest.mark.skipif(sys.platform not in ("win32", "darwin"), reason="the system's own language API")
def test_the_system_language_can_be_read():
    tags = i18n.system_languages()
    assert all(isinstance(t, str) for t in tags)
    assert i18n.detect() in i18n.CODES


def test_resolve_order_override_then_setting_then_system(monkeypatch, no_override):
    monkeypatch.setattr(i18n, "system_languages", lambda: ["fr_FR"])
    assert i18n.resolve(None) == "fr"
    assert i18n.resolve("auto") == "fr"
    assert i18n.resolve("ru") == "ru"
    assert i18n.resolve("klingon") == "fr"  # a setting it doesn't know: as if automatic
    monkeypatch.setenv(i18n.ENV, "de")
    assert i18n.resolve("ru") == "de"


# -- messages ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("lang, expect", [
    ("ru", {0: 2, 1: 0, 2: 1, 4: 1, 5: 2, 11: 2, 12: 2, 14: 2, 21: 0, 22: 1, 25: 2, 101: 0, 111: 2, 112: 2}),
    ("fr", {0: 0, 1: 0, 2: 1, 10: 1}),
    ("pt_BR", {0: 0, 1: 0, 2: 1}),
    ("de", {0: 1, 1: 0, 2: 1}),
    ("en", {0: 1, 1: 0, 2: 1}),
    ("ja", {0: 0, 1: 0, 2: 0, 100: 0}),
])
def test_plural_rules(lang, expect):
    assert {n: i18n.plural_index(lang, n) for n in expect} == expect


def test_every_language_has_a_name_and_a_plural_rule():
    assert set(i18n.CODES) == set(i18n.NPLURALS) == set(i18n.NAMES)
    assert i18n.CODES[0] == "en"


def test_unknown_languages_and_messages_fall_back_to_english():
    assert i18n.set_language("xx") == "en"
    assert i18n.set_language("ru") == "ru"
    assert i18n._("A message nobody translated") == "A message nobody translated"
    assert i18n.ngettext("{n} nobody", "{n} nobodies", 3) == "{n} nobodies"
    assert i18n.pgettext("nowhere", "Open") == "Open"


def test_the_source_code_is_ready_for_translation():
    """No f-strings in _(), no `_ = ...` that would hide the translation function, plurals used one way."""
    messages, problems = i18n_tool.extract()
    assert not problems + i18n_tool.shadowing()
    assert len(messages) > 250


def test_every_translation_is_complete_and_well_formed():
    """Every message translated, with the English placeholders, and the plural forms each language has."""
    messages, _problems = i18n_tool.extract()
    assert i18n_tool.check(messages) == []


@pytest.mark.parametrize("code", i18n.CODES)
def test_every_message_formats_in_every_language(code):
    """Each translation can be filled in with its placeholders, for counts that pick each plural form."""
    messages, _problems = i18n_tool.extract()
    i18n.set_language(code)
    for m in messages.values():
        names = i18n.placeholders(m.text) | (i18n.placeholders(m.plural) if m.plural else set())
        values = {name: "x" for name in names}
        if m.plural is not None:
            for n in (0, 1, 2, 5, 21):
                i18n.ngettext(m.text, m.plural, n).format(**dict(values, n=n))
        elif m.context is not None:
            i18n.pgettext(m.context, m.text).format(**values)
        else:
            i18n._(m.text).format(**values)


def test_japanese_and_chinese_lines_break_between_characters():
    """Tk breaks only at spaces; Japanese and Chinese spaces are kept from breaking (see NO_WORD_SPACES)."""
    for code in i18n.NO_WORD_SPACES:
        i18n.set_language(code)
        assert all(" " not in (v if isinstance(v, str) else "".join(v)) for v in i18n._catalog.values())
    i18n.set_language("ko")  # Korean puts spaces between words, as English does
    assert any(" " in v for v in i18n._catalog.values() if isinstance(v, str))


def test_dates_and_lists():
    i18n.set_language("en")
    assert i18n.day_month(8, 12) == "8 Dec"
    assert i18n.day_month(8, 12, 2025) == "8 Dec 2025"
    assert i18n.join_and(["a"]) == "a"
    assert i18n.join_and(["a", "b", "a", "c"]) == "a, b and c"
    for code in i18n.CODES:
        i18n.set_language(code)
        assert "8" in i18n.day_month(8, 12) and len({i18n.month_abbr(m) for m in range(1, 13)}) == 12
        assert "Windows" in i18n.join_and(["Windows", "WSL"])


def test_the_translations_are_package_data():
    """The JSON files sit in the package (the wheel takes them; packaging/build.py adds them to the builds)."""
    folder = Path(i18n.__file__).parent
    for code in i18n.CODES[1:]:
        data = json.loads((folder / f"{code}.json").read_text(encoding="utf-8"))
        assert data["language"] == code and data["messages"]


def test_languages_without_a_font_also_get_their_english_name(monkeypatch):
    """A Linux desktop without CJK fonts shows 日本語 as boxes: the menu adds "(Japanese)" there."""
    from types import SimpleNamespace

    from clai_reopen.gui import settings

    labels = dict(settings.language_choices({"ja", "zh_CN"}))
    assert labels["ja"] == "日本語 (Japanese)" and labels["zh_CN"] == "简体中文 (Chinese, simplified)"
    assert labels["ko"] == "한국어" and labels["ru"] == "Русский"

    monkeypatch.setattr(settings.sys, "platform", "linux")
    asked = []

    def fc_list(argv, **kw):  # only Korean has a font
        asked.append(argv[1])
        return SimpleNamespace(returncode=0, stdout="Noto Sans CJK KR\n" if argv[1] == ":lang=ko" else "")

    monkeypatch.setattr(settings.subprocess, "run", fc_list)
    assert settings.languages_without_font() == {"ja", "zh_CN"}
    assert asked == [":lang=ja", ":lang=ko", ":lang=zh-cn"]

    def missing(argv, **kw):
        raise FileNotFoundError("fc-list")

    monkeypatch.setattr(settings.subprocess, "run", missing)
    assert settings.languages_without_font() == set()  # can't tell: no hints
    monkeypatch.setattr(settings.sys, "platform", "win32")
    assert settings.languages_without_font() == set()


# -- the window -------------------------------------------------------------------------------------
tk = pytest.importorskip("tkinter")
from tkinter import font as tkfont  # noqa: E402


def _wait(root, cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _demo(root):
    from clai_reopen.gui import app as app_mod

    app = app_mod.App(root, demo=True, theme="light")
    _wait(root, lambda: not app.scanning and bool(app.scans))
    return app


@pytest.mark.parametrize("code", i18n.CODES)
def test_the_window_and_settings_in_each_language(root, monkeypatch, caplog, code):
    from clai_reopen.gui.settings import SettingsDialog

    monkeypatch.setenv(i18n.ENV, code)
    app = _demo(root)
    assert i18n.current() == code
    n = len(app.list.checked)
    assert n and app.open_btn.text == i18n.ngettext("Reopen {n} session", "Reopen {n} sessions", n).format(n=n)
    assert app.seg.labels[0].startswith(i18n._("Before restart"))
    app.set_view(1)
    root.update()
    app.set_view(2)  # Backups (demo data)
    _wait(root, lambda: app.backups is not None)
    root.update()
    assert app.seg.labels[2].startswith(i18n._("Backups"))
    assert app.open_btn.text == i18n._("Restore") and app.list.rows()
    dlg = SettingsDialog(root, app.t, app.scans, demo=True)
    assert dlg.tabs.labels[0] == i18n._("General")
    for i in range(len(dlg.pages)):
        dlg.show_page(i)
        root.update()
    dlg.destroy()
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]


def test_saving_another_language_rebuilds_the_window(root, monkeypatch, no_override):
    from clai_reopen.gui.settings import SettingsDialog, language_choices

    monkeypatch.setattr(i18n, "system_languages", lambda: ["en_US"])
    app = _demo(root)
    checked = set(app.list.checked)
    assert checked and app.dismiss_btn.text == "Don't offer again"
    labels = dict(language_choices())
    assert labels["auto"] == "Automatic (English)" and labels["ru"] == "Русский" and len(labels) == 11

    monkeypatch.setattr("clai_reopen.gui.settings.autostart.enable", lambda: pytest.fail("not asked for"))
    monkeypatch.setattr("clai_reopen.gui.settings.autostart.disable", lambda: pytest.fail("not asked for"))
    monkeypatch.setattr("clai_reopen.gui.settings.autostart.is_enabled", lambda: False)
    dlg = SettingsDialog(root, app.t, app.scans, on_saved=app._settings_saved)
    dlg.v_language.set("ru")
    dlg._language_chosen()
    assert dlg.lang_btn.text == "Русский"
    dlg.save()  # saves, closes, and the window follows
    assert config.load()["language"] == "ru" and i18n.current() == "ru"
    _wait(root, lambda: not app.scanning)
    assert app.dismiss_btn.text == i18n._("Don't offer again") != "Don't offer again"
    assert set(app.list.checked) == checked  # the same sessions stay selected
    assert app.h1.cget("text") == i18n._("Restore CLI sessions")

    from clai_reopen.gui.theme import CJK_FAMILIES

    cfg = config.load()
    for code in ("ja", "auto"):
        cfg["language"] = code
        config.save(cfg)
        app._settings_saved()
        family = app.t.fonts["body"].actual("family")
        if code == "ja" and any(f in tkfont.families(root) for f in CJK_FAMILIES["ja"]):
            assert family in CJK_FAMILIES["ja"]  # the fonts follow the language
    assert i18n.current() == "en" and app.dismiss_btn.text == "Don't offer again"
    assert app.t.fonts["body"].actual("family") not in CJK_FAMILIES["ja"]


def test_the_tray_menu_follows_the_language():
    from clai_reopen import tray

    i18n.set_language("de")
    items = tray.menu("clai-reopen", "Update")
    assert items[0] == (tray.OPEN, i18n._("Open {app}").format(app="clai-reopen"))
    assert items[-1] == (tray.QUIT, i18n._("Quit {app}").format(app="clai-reopen"))
    assert items[0][1] != "Open clai-reopen"
