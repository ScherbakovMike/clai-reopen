"""Settings changes this user's rights didn't allow: ask, then make them with more rights (clai_reopen.rights).

Windows files: with administrator rights, after Windows' own prompt. WSL files: as root through wsl.exe.
Everything else (Linux, macOS) stays a problem to report.
"""

from __future__ import annotations

import logging
import threading
from tkinter import messagebox
from typing import Any

from clai_reopen import rights
from clai_reopen.i18n import ngettext

log = logging.getLogger(__name__)

TITLE = "clai-reopen"


def _wait(widget, fn) -> Any:
    """Run fn on a worker thread and keep the window drawn meanwhile (Windows' prompt can take a while)."""
    box: dict = {}

    def work():
        try:
            box["value"] = fn()
        except BaseException as exc:  # handed to the caller below
            box["error"] = exc

    t = threading.Thread(target=work, name="clai-reopen-rights", daemon=True)
    t.start()
    while t.is_alive():
        try:
            widget.update()
        except Exception:  # the window went away: just wait
            pass
        t.join(0.05)
    if "error" in box:
        raise box["error"]
    return box.get("value")


def offer_more_rights(parent, denied, *, ask=None, elevate=None, as_root=None) -> tuple[list[str], list[str]]:
    """denied: (environment, hook.WriteDenied) pairs. Returns (the files changed, what is still unchanged)."""
    ask = ask or (lambda text: messagebox.askyesno(TITLE, text, parent=parent))
    elevate = elevate or (lambda items: rights.write_elevated(items, rights.hwnd_of(parent)))
    as_root = as_root or rights.write_as_root
    done: list[str] = []
    problems: list[str] = []
    uac = [(env, d) for env, d in denied if rights.method(env) == "uac"]
    wsl = [(env, d) for env, d in denied if rights.method(env) == "wsl-root"]
    problems += [f"{env.label}: {d}" for env, d in denied if rights.method(env) is None]

    if uac:
        n, files = len(uac), "\n".join(str(d.path) for _env, d in uac)
        if ask(ngettext("clai-reopen isn't allowed to change this file:",
                        "clai-reopen isn't allowed to change these files:", n) + "\n\n" + files + "\n\n"
               + ngettext("Change it with administrator rights? Windows asks you to allow that first. A backup is "
                          "made before it changes.",
                          "Change them with administrator rights? Windows asks you to allow that first. A backup of "
                          "each file is made before it changes.", n)):
            try:
                written, left = _wait(parent, lambda: elevate([(d.path, d.text) for _env, d in uac]))
                done += written
                problems += left
            except rights.Cancelled as exc:
                problems.append(str(exc))
            except Exception as exc:  # RightsError, or anything unexpected: the change wasn't made
                log.warning("writing with administrator rights failed", exc_info=True)
                problems.append(str(exc))
        else:
            problems += [f"{env.label}: {d}" for env, d in uac]

    if wsl:
        n, files = len(wsl), "\n".join(str(d.path) for _env, d in wsl)
        if ask(ngettext("In WSL this file belongs to another user, so clai-reopen can't change it:",
                        "In WSL these files belong to another user, so clai-reopen can't change them:", n)
               + "\n\n" + files + "\n\n"
               + ngettext("Change it as root? WSL doesn't ask for a password for that. The file keeps its owner and "
                          "permissions, and a backup is made first.",
                          "Change them as root? WSL doesn't ask for a password for that. The files keep their owner "
                          "and permissions, and a backup of each is made first.", n)):
            for env, d in wsl:
                try:
                    _wait(parent, lambda env=env, d=d: as_root(env, d.path, d.text))
                    done.append(str(d.path))
                except Exception as exc:
                    log.warning("writing as root in %s failed", env.distro, exc_info=True)
                    problems.append(f"{env.label}: {exc}")
        else:
            problems += [f"{env.label}: {d}" for env, d in wsl]
    return done, problems
