"""The window's language: English plus nine translations, picked from the system or chosen in Settings.

    from clai_reopen.i18n import _, N_, ngettext, pgettext

    _("Rescan")                                          # a plain message
    ngettext("{n} session", "{n} sessions", n).format(n=n)  # a count: the language's plural form
    pgettext("pill", "Open")                             # the same English word in another sense
    LABEL = N_("Was working")                            # marked only; translated where it is shown: _(LABEL)

The English text is the key. Each translation is a JSON file next to this module (`ru.json`, ...); a message
missing from it shows in English. tools/i18n.py lists the messages of the source code and checks the files.

The command line stays in English: only the window sets a language (`set_language`); until then every
message is the English one.
"""

from __future__ import annotations

import json
import logging
import os
import string
import subprocess
import sys
from importlib.resources import files

log = logging.getLogger(__name__)

ENV = "CLAI_REOPEN_LANGUAGE"  # overrides the setting (screenshots, tests, or a quick look)
AUTO = "auto"

# (code, name in that language), in the order of the Settings menu
LANGUAGES: list[tuple[str, str]] = [
    ("en", "English"),
    ("de", "Deutsch"),
    ("es", "Español"),
    ("fr", "Français"),
    ("id", "Bahasa Indonesia"),
    ("pt_BR", "Português (Brasil)"),
    ("ru", "Русский"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("zh_CN", "简体中文"),
]
CODES = [code for code, _name in LANGUAGES]
NAMES = dict(LANGUAGES)
# how many plural forms each language has (see plural_index)
NPLURALS = {"en": 2, "de": 2, "es": 2, "fr": 2, "pt_BR": 2, "ru": 3, "id": 1, "ja": 1, "ko": 1, "zh_CN": 1}
CONTEXT_SEP = "|"  # a message with a context is stored as "context|message"

_lang = "en"
_catalog: dict[str, str | list[str]] = {}


# -- the language ---------------------------------------------------------------------------------
def current() -> str:
    return _lang


def set_language(code: str) -> str:
    """Use `code` (one of CODES) for every message from now on; anything else means English. Returns the
    language now in use."""
    global _lang, _catalog
    code = code if code in CODES else "en"
    _catalog = {} if code == "en" else load_catalog(code)
    if code in NO_WORD_SPACES:
        _catalog = {k: _keep_together(v) for k, v in _catalog.items()}
    _lang = code
    return code


# Languages written without spaces between words. Tk breaks lines only at spaces, so the few spaces in these
# translations (around Latin words and numbers) would end lines early ("…ごとに GitHub" + a new line); made
# non-breaking, a line fills up and Tk breaks it between characters, as these scripts are broken anyway.
NO_WORD_SPACES = ("ja", "zh_CN")


def _keep_together(text: str | list[str]) -> str | list[str]:
    if isinstance(text, list):
        return [t.replace(" ", " ") for t in text]
    return text.replace(" ", " ")


def load_catalog(code: str) -> dict[str, str | list[str]]:
    try:
        data = json.loads((files("clai_reopen.i18n") / f"{code}.json").read_text(encoding="utf-8"))
        messages = data.get("messages", {}) if isinstance(data, dict) else {}
        return {k: v for k, v in messages.items() if isinstance(v, (str, list)) and v}
    except (OSError, ValueError) as exc:  # a broken file: English is still better than no window
        log.warning("the %s translation can't be read: %s", code, exc)
        return {}


def resolve(setting: str | None = None) -> str:
    """The language to use: $CLAI_REOPEN_LANGUAGE, else the setting, else the system's (see detect)."""
    for value in (os.environ.get(ENV), setting):
        if value and value != AUTO:
            code = match(value)
            if code:
                return code
    return detect()


def detect() -> str:
    """The first of the system's display languages that clai-reopen has, else English."""
    for tag in system_languages():
        code = match(tag)
        if code:
            return code
    return "en"


def match(tag: str) -> str | None:
    """A language tag as systems write it ("ru_RU.UTF-8", "zh-Hans-CN", "pt-PT", "de") to one of CODES.
    Chinese is offered in simplified characters only, and Portuguese in its Brazilian form."""
    t = tag.strip().split(".")[0].split("@")[0].replace("-", "_")
    if not t or t.upper() in ("C", "POSIX"):
        return None
    if t in CODES:
        return t
    lang = t.split("_")[0].lower()
    if lang == "zh":
        return "zh_CN"
    if lang == "pt":
        return "pt_BR"
    if lang == "in":  # the old code for Indonesian (Java, some Androids)
        return "id"
    return lang if lang in CODES else None


def system_languages() -> list[str]:
    """The user's display languages, most preferred first, as the system writes them."""
    tags: list[str] = []
    if sys.platform == "win32":
        tags += _windows_languages()
    elif sys.platform == "darwin":
        tags += _mac_languages()
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):  # Linux; also a terminal-started app elsewhere
        value = os.environ.get(var, "")
        tags += [v for v in value.split(":") if v] if var == "LANGUAGE" else ([value] if value else [])
    return tags


def _windows_languages() -> list[str]:
    assert sys.platform == "win32"
    import ctypes
    import locale

    try:
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # the language Windows itself shows
    except (AttributeError, OSError):
        return []
    name = locale.windows_locale.get(langid)
    return [name] if name else []


def _mac_languages() -> list[str]:
    try:
        out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_apple_languages(out)


def parse_apple_languages(out: str) -> list[str]:
    """`defaults read -g AppleLanguages` prints a plist array: ( "ru-RU", "en-US" ) or (en, de)."""
    tags = []
    for line in out.splitlines():
        item = line.strip().rstrip(",").strip('"')
        if item and item not in ("(", ")"):
            tags.append(item)
    return tags


# -- messages -------------------------------------------------------------------------------------
def _(message: str) -> str:
    """The message in the current language."""
    if not _catalog:
        return message
    t = _catalog.get(message)
    return t if isinstance(t, str) else message


def N_(message: str) -> str:
    """Marks a message for translation without translating it (constants made before the language is set);
    translate it where it is shown, with _(...)."""
    return message


def pgettext(context: str, message: str) -> str:
    """A message whose English text has more than one meaning: `context` tells them apart."""
    if not _catalog:
        return message
    t = _catalog.get(context + CONTEXT_SEP + message)
    return t if isinstance(t, str) else message


def ngettext(singular: str, plural: str, n: int) -> str:
    """The form of a message for the count n (format the result with n yourself)."""
    forms = _catalog.get(singular) if _catalog else None
    if isinstance(forms, list) and len(forms) == NPLURALS.get(_lang, 2):
        return forms[plural_index(_lang, n)]
    return singular if n == 1 else plural


def plural_index(lang: str, n: int) -> int:
    """Which plural form a count takes (the CLDR rules for whole numbers)."""
    n = abs(n)
    if NPLURALS.get(lang, 2) == 1:
        return 0
    if lang == "ru":
        if n % 10 == 1 and n % 100 != 11:
            return 0
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return 1
        return 2
    if lang in ("fr", "pt_BR"):
        return 0 if n in (0, 1) else 1
    return 0 if n == 1 else 1


def placeholders(text: str) -> set[str]:
    """The {names} a message is formatted with (a translation must keep the same ones)."""
    try:
        return {name for _lit, name, _spec, _conv in string.Formatter().parse(text) if name is not None}
    except ValueError:
        return {"<unbalanced braces>"}


# -- dates and lists ------------------------------------------------------------------------------
def month_abbr(month: int) -> str:
    """The short name of a month (1-12)."""
    return [pgettext("month", "Jan"), pgettext("month", "Feb"), pgettext("month", "Mar"),
            pgettext("month", "Apr"), pgettext("month", "May"), pgettext("month", "Jun"),
            pgettext("month", "Jul"), pgettext("month", "Aug"), pgettext("month", "Sep"),
            pgettext("month", "Oct"), pgettext("month", "Nov"), pgettext("month", "Dec")][month - 1]


def day_month(day: int, month: int, year: int | None = None) -> str:
    """A date without the weekday: "8 Dec", or "8 Dec 2025" with the year."""
    m = month_abbr(month)
    if year is None:
        return _("{day} {month}").format(day=day, month=m)
    return _("{day} {month} {year}").format(day=day, month=m, year=year)


def join_and(items: list[str]) -> str:
    """ "a", "a and b", "a, b and c" in the current language."""
    items = list(dict.fromkeys(items))
    if len(items) <= 1:
        return "".join(items)
    sep = pgettext("list separator", ", ")
    return _("{items} and {last}").format(items=sep.join(items[:-1]), last=items[-1])


__all__ = ["AUTO", "CODES", "LANGUAGES", "NAMES", "N_", "_", "current", "day_month", "detect", "join_and",
           "match", "month_abbr", "ngettext", "pgettext", "resolve", "set_language"]
