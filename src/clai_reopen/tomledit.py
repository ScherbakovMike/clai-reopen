"""Read and change one top-level key of a TOML file, leaving every other line as it was.

Enough for Codex's config.toml: clai-reopen only sets a few top-level numbers there. A full TOML writer
would reformat the user's file (and Python has none in the standard library); this edits the one line.
The file's comments, tables and line endings stay. When Python can parse TOML (3.11+), the result is
checked: a file that parsed before must still parse, with the new value in place.
"""

from __future__ import annotations

import json
import re
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 has no TOML parser: edits aren't double-checked there
    tomllib = None


class TomlEditError(Exception):
    pass


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def _scan(text: str):
    """Yield (index, line, top_level) for each line that starts outside any value (not inside a
    multi-line array, inline table or string). top_level turns False at the first [table] header."""
    depth = 0
    ml: str | None = None  # the open multi-line string's delimiter
    top = True
    for i, line in enumerate(_lines(text)):
        if depth == 0 and ml is None:
            if line.lstrip().startswith("["):  # [table] or [[array of tables]]: a whole line, no value
                top = False
                yield i, line, top
                continue
            yield i, line, top
        j, n = 0, len(line)
        while j < n:
            if ml is not None:
                k = line.find(ml, j)
                if k < 0:
                    break
                j, ml = k + 3, None
                continue
            ch = line[j]
            if ch == "#":
                break
            if line.startswith('"""', j) or line.startswith("'''", j):
                ml, j = line[j:j + 3], j + 3
                continue
            if ch in "\"'":
                k = j + 1
                while k < n and line[k] != ch:
                    k += 2 if (ch == '"' and line[k] == "\\") else 1
                j = k + 1
                continue
            if ch in "[{":
                depth += 1
            elif ch in "]}" and depth > 0:
                depth -= 1
            j += 1


def _key_re(key: str) -> re.Pattern:
    if not _BARE_KEY.fullmatch(key):
        raise TomlEditError(f"not a bare TOML key: {key!r}")
    return re.compile(r"^\s*(?:" + re.escape(key) + r'|"' + re.escape(key) + r'")\s*=\s*(.*?)\s*$', re.S)


def _value_text(raw: str) -> str:
    """The value part of `key = value  # comment`."""
    out, q = [], None
    for ch in raw:
        if q:
            out.append(ch)
            if ch == q:
                q = None
            continue
        if ch in "\"'":
            q = ch
        elif ch == "#":
            break
        out.append(ch)
    return "".join(out).strip()


def _comment(line: str) -> str:
    """The `# ...` at the end of a one-line `key = value`, or ""."""
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "#":
            return line[i:]
    return ""


def parse_scalar(raw: str):
    """A TOML integer, boolean or basic/literal string; None for anything else."""
    v = _value_text(raw)
    if re.fullmatch(r"[+-]?\d[\d_]*", v):
        return int(v.replace("_", ""))
    if v in ("true", "false"):
        return v == "true"
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1]
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return None
    return None


def get(text: str, key: str):
    """The top-level value of key (int, bool or str), or None when it isn't set at the top level."""
    pat = _key_re(key)
    for _i, line, top in _scan(text):
        if not top:
            break
        m = pat.match(line)
        if m:
            return parse_scalar(m.group(1))
    return None


def _format(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    raise TomlEditError(f"unsupported value: {value!r}")


def set_value(text: str, key: str, value) -> str:
    """Set (value) or remove (None) a top-level key. Other lines are left exactly as they were."""
    pat = _key_re(key)
    lines = _lines(text)
    nl = "\r\n" if "\r\n" in text else "\n"
    found = None
    first_table = None
    for i, line, top in _scan(text):
        if not top:
            first_table = i
            break
        if pat.match(line):
            found = i
    if found is not None:
        line = lines[found]
        # the value must end on this line (a number, bool or one-line string)
        if parse_scalar(pat.match(line).group(1)) is None:  # type: ignore[union-attr]
            raise TomlEditError(f"{key} has a value clai-reopen doesn't change by itself")
        if value is None:
            del lines[found]
            if found == 0 and lines and not lines[0].strip():
                del lines[0]  # no blank first line left behind
        else:
            ending = line[len(line.rstrip("\r\n")):] or nl
            indent = line[:len(line) - len(line.lstrip())]
            comment = _comment(line.rstrip("\r\n"))
            lines[found] = f"{indent}{key} = {_format(value)}{'  ' + comment if comment else ''}{ending}"
    elif value is not None:
        new = f"{key} = {_format(value)}{nl}"
        if first_table is None:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += nl
            lines.append(new)
        else:
            # after the last top-level line: before the blank lines and comments that lead to the first table
            at = first_table
            while at > 0 and lines[at - 1].lstrip().startswith("#"):
                at -= 1
            while at > 0 and not lines[at - 1].strip():
                at -= 1
            block = [new]
            if lines[at].strip():
                block.append(nl)  # keep a blank line before the table
            lines[at:at] = block
    out = "".join(lines)
    _check(text, out, key, value)
    return out


def _check(before: str, after: str, key: str, value):
    if tomllib is None:
        return
    try:
        tomllib.loads(before)
    except tomllib.TOMLDecodeError:
        return  # it didn't parse before either: nothing to compare (the line edit is all we can do)
    try:
        data = tomllib.loads(after)
    except tomllib.TOMLDecodeError as exc:
        raise TomlEditError(f"the change would break the file ({exc})") from exc
    if data.get(key) != value:
        raise TomlEditError(f"{key} didn't end up at the top level")


def parse(text: str) -> dict | None:
    """The whole file when Python can parse TOML, else None."""
    if tomllib is None:
        return None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
