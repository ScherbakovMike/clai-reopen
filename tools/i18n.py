"""Dev tool: the translatable messages of clai-reopen, and a check of the translations.

    python tools/i18n.py check [CODE ...]   # every translation complete and well-formed (exit 1 if not)
    python tools/i18n.py source OUT.json    # the English messages with where they are used, for translators
    python tools/i18n.py stats              # how many messages each translation has

Messages are the string literals passed to _(), N_(), ngettext() and pgettext() in src/clai_reopen. A comment
starting with "# i18n:" up to three lines above the call (or at its end) is passed on to translators.
"""

from __future__ import annotations

import ast
import io
import json
import sys
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "clai_reopen"
I18N = SRC / "i18n"
sys.path.insert(0, str(ROOT / "src"))

from clai_reopen.i18n import CODES, CONTEXT_SEP, NPLURALS, placeholders  # noqa: E402

FUNCS = {"_", "N_", "ngettext", "pgettext"}


@dataclass
class Message:
    key: str  # the catalog key: the English text, "context|text", or the singular of a plural
    text: str
    plural: str | None = None
    context: str | None = None
    where: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_source(self) -> dict:
        d: dict = {"english": self.text}
        if self.plural is not None:
            d["english_plural"] = self.plural
        if self.context is not None:
            d["context"] = self.context
        d["where"] = self.where
        if self.notes:
            d["notes"] = self.notes
        return d


def _comments(text: str) -> dict[int, str]:
    out = {}
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT and tok.string.lstrip("# ").startswith("i18n:"):
            out[tok.start[0]] = tok.string.lstrip("# ")[5:].strip()
    return out


def extract(src: Path = SRC) -> tuple[dict[str, Message], list[str]]:
    """{key: Message} for the whole package, and the problems found (non-literal arguments etc.)."""
    messages: dict[str, Message] = {}
    problems: list[str] = []
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(src.parent).as_posix()
        tree = ast.parse(text)
        notes = _comments(text)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS):
                continue
            fn, args = node.func.id, node.args
            where = f"{rel}:{node.lineno}"
            need = {"_": 1, "N_": 1, "ngettext": 2, "pgettext": 2}[fn]
            lits = args[:need]
            if any(isinstance(a, ast.JoinedStr) for a in lits):
                problems.append(f"{where}: {fn}() of an f-string (use a {{placeholder}} and .format)")
                continue
            if len(lits) < need or not all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in lits):
                if fn in ("ngettext", "pgettext"):
                    problems.append(f"{where}: {fn}() needs string literals")
                continue  # _(variable): a message marked elsewhere with N_()
            vals = [a.value for a in lits]  # type: ignore[attr-defined]
            if fn == "ngettext":
                key, msg = vals[0], Message(vals[0], vals[0], plural=vals[1])
            elif fn == "pgettext":
                key, msg = vals[0] + CONTEXT_SEP + vals[1], Message(vals[0] + CONTEXT_SEP + vals[1], vals[1],
                                                                    context=vals[0])
            else:
                key, msg = vals[0], Message(vals[0], vals[0])
            if key in messages:
                old = messages[key]
                if (old.plural is None) != (msg.plural is None) or old.plural != msg.plural:
                    problems.append(f"{where}: {key!r} is used both as a plural and not, or with another plural")
                msg = old
            else:
                messages[key] = msg
            msg.where.append(where)
            for ln in (node.lineno - 3, node.lineno - 2, node.lineno - 1, node.lineno,
                       getattr(node, "end_lineno", node.lineno)):
                if ln in notes and notes[ln] not in msg.notes:
                    msg.notes.append(notes[ln])
    return messages, problems


def shadowing(src: Path = SRC) -> list[str]:
    """Code that assigns to `_` where the translation function `_` is used: inside a function, Python then
    treats `_` as a local name, and _("...") fails at run time."""
    out = []
    for path in sorted(src.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        uses = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_"
                   for n in ast.walk(tree))
        if not uses:
            continue
        for scope in ast.walk(tree):
            if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                continue
            # this scope's own statements only (comprehensions and nested functions have their own scope)
            stack = list(ast.iter_child_nodes(scope))
            while stack:
                n = stack.pop()
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.ListComp,
                                  ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                    continue
                if isinstance(n, ast.Name) and n.id == "_" and isinstance(n.ctx, ast.Store):
                    out.append(f"{path.relative_to(src.parent).as_posix()}:{n.lineno}: assigns to `_`")
                stack.extend(ast.iter_child_nodes(n))
    return out


def check(messages: dict[str, Message], i18n_dir: Path = I18N, only: list[str] | None = None) -> list[str]:
    problems = []
    for code in CODES:
        if code == "en" or (only and code not in only):
            continue
        path = i18n_dir / f"{code}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{code}: {exc}")
            continue
        if data.get("language") != code:
            problems.append(f"{code}: \"language\" is {data.get('language')!r}")
        cat = data.get("messages", {})
        for key, msg in messages.items():
            t = cat.get(key)
            if t is None or t == "" or t == []:
                problems.append(f"{code}: missing {key!r}")
                continue
            want = placeholders(msg.text)
            if msg.plural is not None:
                if not isinstance(t, list) or len(t) != NPLURALS[code]:
                    problems.append(f"{code}: {key!r} needs a list of {NPLURALS[code]} plural forms")
                    continue
                forms = t
                want_any = want | placeholders(msg.plural)
                for form in forms:
                    if not isinstance(form, str) or not form or not placeholders(form) <= want_any:
                        problems.append(f"{code}: {key!r} plural form {form!r} has other placeholders")
                # a form may drop {n} ("one session" style), but the plural forms as a whole keep every name
                if set().union(*(placeholders(f) for f in forms if isinstance(f, str))) - {"n"} != want_any - {"n"}:
                    problems.append(f"{code}: {key!r} plural forms lose a placeholder")
            else:
                if not isinstance(t, str):
                    problems.append(f"{code}: {key!r} must be a string")
                    continue
                if placeholders(t) != want:
                    problems.append(f"{code}: {key!r} has placeholders {sorted(placeholders(t))}, "
                                    f"English has {sorted(want)}")
        for key in cat:
            if key not in messages:
                problems.append(f"{code}: {key!r} is not used any more")
    return problems


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "check"
    messages, problems = extract()
    problems += shadowing()
    if cmd == "source":
        out = Path(argv[1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({k: m.as_source() for k, m in messages.items()}, ensure_ascii=False, indent=1)
                       + "\n", encoding="utf-8")
        print(f"{len(messages)} messages -> {out}")
        for p in problems:
            print("PROBLEM", p)
        return 1 if problems else 0
    if cmd == "stats":
        for code in CODES[1:]:
            p = I18N / f"{code}.json"
            n = len(json.loads(p.read_text(encoding="utf-8")).get("messages", {})) if p.exists() else 0
            print(f"{code}: {n}/{len(messages)}")
        return 0
    problems += check(messages, only=argv[1:] or None)
    for p in problems:
        print(p)
    print(f"{len(messages)} messages, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
