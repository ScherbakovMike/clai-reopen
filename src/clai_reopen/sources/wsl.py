"""WSL distros as seen from the Windows host.

Files are read over \\\\wsl.localhost\\<distro>\\ (UNC). Process facts come from one probe per distro,
`wsl.exe -d <distro> -u root -e sh -s` with the script on stdin, so nothing is re-interpreted by
the distro's default shell.

Touching a stopped distro (UNC or wsl.exe) boots it, so:
- we record which distros were running *before* we touched them: every registry entry inside a
  distro that was stopped is dead by definition;
- distros previously found without any supported CLI are not re-checked for a while;
- the background agent never touches stopped distros (boot_stopped=False).

A probe that fails never makes a session look dead: that would offer a second copy of a live one.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from clai_reopen.detect.store import Store
from clai_reopen.model import Env, RegistryEntry, now_ms
from clai_reopen.sources.base import Source
from clai_reopen.sysinfo import proc

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = 0x08000000
PROBE_TIMEOUT = 45

PROBE_SCRIPT = r"""
grep '^btime ' /proc/stat
printf 'init %s\n' "$(cat /proc/1/stat)"
printf 'clk %s\n' "$(getconf CLK_TCK 2>/dev/null || echo 100)"
for p in "$@"; do
  if [ -r "/proc/$p/stat" ]; then
    printf 'pid %s\t%s\t%s\n' "$p" "$(cat /proc/$p/stat)" "$(tr '\0' ' ' < /proc/$p/cmdline 2>/dev/null)"
  fi
done
"""


def _run_wsl(args: list[str], input_text: str | None = None, timeout: float = 20) -> subprocess.CompletedProcess:
    env = dict(os.environ, WSL_UTF8="1")
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    if input_text is None:
        # never inherit the console: wsl.exe without WSL installed asks "press any key to install"
        kwargs["stdin"] = subprocess.DEVNULL
    return subprocess.run(
        ["wsl.exe", *args],
        input=input_text.encode("utf-8") if input_text is not None else None,
        capture_output=True,
        timeout=timeout,
        env=env,
        **kwargs,
    )


def decode_wsl_output(raw: bytes) -> str:
    """wsl.exe prints UTF-16LE unless WSL_UTF8=1 is honoured."""
    if not raw:
        return ""
    if raw.count(b"\x00") > len(raw) // 4:
        text = raw.decode("utf-16-le", "replace")
    else:
        text = raw.decode("utf-8", "replace")
    return text.replace("\x00", "").lstrip("\ufeff")


@dataclass
class DistroInfo:
    name: str
    version: int = 2
    default_uid: int = 0
    base_path: str = ""


def _registry_distros() -> list[DistroInfo]:
    """Distros registered for this user (HKCU\\...\\Lxss); [] off Windows or without the key."""
    if sys.platform != "win32":
        return []
    import winreg

    out: list[DistroInfo] = []
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss")
    except OSError:
        return out
    with root:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, sub) as k:

                    def val(name, default=None, _k=k):
                        try:
                            return winreg.QueryValueEx(_k, name)[0]
                        except OSError:
                            return default

                    name = val("DistributionName")
                    if name:
                        out.append(DistroInfo(name, int(val("Version", 2) or 2), int(val("DefaultUid", 0) or 0),
                                              str(val("BasePath", "") or "")))
            except OSError:
                continue
    return out


def _distro_names(text: str) -> list[str]:
    """Names from `wsl -l -q` output. Distro names never contain whitespace, so any line that does is
    a message (e.g. "Windows Subsystem for Linux has no installed distributions.")."""
    names = [n.strip() for n in text.splitlines()]
    return [n for n in names if n and not any(c.isspace() for c in n)]


def list_distros() -> list[DistroInfo]:
    out = _registry_distros()
    if out:
        return out
    try:  # fallback: wsl.exe -l -q
        res = _run_wsl(["-l", "-q"])
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:  # no WSL / no distros: stdout is an error message, not a list
        return []
    return [DistroInfo(n) for n in _distro_names(decode_wsl_output(res.stdout))]


def running_distros() -> set[str]:
    try:
        res = _run_wsl(["-l", "--running", "-q"])
    except (OSError, subprocess.SubprocessError):
        return set()
    if res.returncode != 0:
        return set()
    return set(_distro_names(decode_wsl_output(res.stdout)))


def unc_root(distro: str) -> Path:
    for prefix in ("\\\\wsl.localhost\\", "\\\\wsl$\\"):
        p = Path(prefix + distro + "\\")
        try:
            if p.exists():
                return p
        except OSError:
            continue
    return Path("\\\\wsl.localhost\\" + distro + "\\")


def to_unc(root: Path, linux_path: str) -> Path:
    return root.joinpath(*[part for part in linux_path.split("/") if part])


@dataclass
class PasswdUser:
    name: str
    uid: int
    home: str
    shell: str


def parse_passwd(text: str) -> list[PasswdUser]:
    users = []
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) < 7 or not parts[2].isdigit():
            continue
        uid = int(parts[2])
        if uid == 0 or 1000 <= uid < 60000:
            users.append(PasswdUser(parts[0], uid, parts[5], parts[6] or "/bin/sh"))
    return users


@dataclass
class ProbeResult:
    btime: int | None = None
    init_ticks: int | None = None
    clk: int = 100
    procs: dict[int, tuple[int | None, str]] = field(default_factory=dict)

    @property
    def epoch_ms(self) -> int | None:
        if self.btime is None:
            return None
        return self.btime * 1000 + (self.init_ticks or 0) * 1000 // max(self.clk, 1)


def parse_probe(text: str) -> ProbeResult:
    r = ProbeResult()
    for line in text.splitlines():
        if line.startswith("btime "):
            try:
                r.btime = int(line.split()[1])
            except (ValueError, IndexError):
                pass
        elif line.startswith("init "):
            r.init_ticks = proc.stat_starttime_ticks(line[5:])
        elif line.startswith("clk "):
            try:
                r.clk = int(line.split()[1])
            except (ValueError, IndexError):
                pass
        elif line.startswith("pid "):
            parts = line[4:].split("\t")
            if len(parts) >= 2 and parts[0].strip().isdigit():
                r.procs[int(parts[0])] = (proc.stat_starttime_ticks(parts[1]), parts[2] if len(parts) > 2 else "")
    return r


class WslDistro:
    def __init__(self, info: DistroInfo, running_before: bool):
        self.info = info
        self.name = info.name
        self.running_before = running_before
        self.discovered_at = now_ms()
        self.root = unc_root(info.name)
        self._epoch: int | None = None

    def probe(self, pids: list[int]) -> ProbeResult:
        """One `sh -s` run inside the distro. Raises OSError when it produced no usable answer
        (wsl.exe error, distro in a bad state): an empty answer must not read as "nothing alive"."""
        res = _run_wsl(["-d", self.name, "-u", "root", "-e", "sh", "-s", "--", *[str(p) for p in pids]],
                       input_text=PROBE_SCRIPT, timeout=PROBE_TIMEOUT)
        r = parse_probe(res.stdout.decode("utf-8", "replace"))
        if r.btime is None:
            detail = (decode_wsl_output(res.stderr) or decode_wsl_output(res.stdout)).strip().splitlines()
            raise OSError(f"no answer from {self.name} (exit {res.returncode})"
                          + (f": {detail[0][:200]}" if detail else ""))
        if r.epoch_ms:
            self._epoch = r.epoch_ms
        return r

    def epoch_ms(self) -> int:
        if not self.running_before:
            return self.discovered_at
        if self._epoch is None:
            try:
                self.probe([])
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("probe of %s failed: %s", self.name, exc)
        return self._epoch or self.discovered_at


class WslSource(Source):
    def __init__(self, env: Env, distro: WslDistro, claude_cmd: str = "", strict: bool = False):
        super().__init__(env)
        self.distro = distro
        self.was_stopped = not distro.running_before
        #: strict: a failed probe raises (the agent then skips this snapshot instead of recording a
        #: guess); otherwise registry entries count as alive, so nothing live is offered twice.
        self.strict = strict
        self._cmds: dict[str, str] = {"claude": claude_cmd} if claude_cmd else {}

    def epoch_ms(self) -> int:
        return self.distro.epoch_ms()

    def _unknown(self, entries: list[RegistryEntry], exc: Exception) -> dict[int, bool]:
        if self.strict:
            raise OSError(f"probe of {self.distro.name} failed: {exc}") from exc
        log.warning("probe of %s failed: %s; treating its %d registry entries as alive",
                    self.distro.name, exc, len(entries))
        return {e.pid: True for e in entries}

    def _match(self, r: ProbeResult, entries: list[RegistryEntry]) -> dict[int, bool]:
        out = {}
        for e in entries:
            ticks, cmdline = r.procs.get(e.pid, (None, ""))
            out[e.pid] = proc.linux_match(e, ticks, r.btime, r.clk, cmdline)
        return out

    def liveness(self, entries: list[RegistryEntry], epoch_ms: int) -> dict[int, bool]:
        if not self.distro.running_before or not entries:
            return {e.pid: False for e in entries}
        try:
            r = self.distro.probe([e.pid for e in entries])
        except (OSError, subprocess.SubprocessError) as exc:
            return self._unknown(entries, exc)
        return self._match(r, entries)

    def epoch_and_liveness(self, entries: list[RegistryEntry]) -> tuple[int, dict[int, bool]]:
        if not self.distro.running_before:
            return self.distro.discovered_at, {e.pid: False for e in entries}
        try:
            r = self.distro.probe([e.pid for e in entries])
        except (OSError, subprocess.SubprocessError) as exc:
            alive = self._unknown(entries, exc)
            # even with a known epoch: the liveness above is a guess, and a guess must never be recorded
            # as a snapshot (it would offer long-dead sessions as interrupted after the next restart)
            self.epoch_fallback = True
            return self.distro._epoch or self.distro.discovered_at, alive
        self.epoch_fallback = not r.epoch_ms
        return r.epoch_ms or self.distro.discovered_at, self._match(r, entries)

    def claude_command(self) -> str:
        return self.tool_command("claude")

    def tool_command(self, tool: str) -> str:
        if tool not in self._cmds:
            self._cmds[tool] = tool_path_in(self.distro.root, self.env.native_home, tool)
        return self._cmds[tool]

    def locked(self, paths: list) -> dict:
        if not paths:
            return {}
        if not self.distro.running_before:
            return {p: False for p in paths}  # a stopped distro holds no locks
        from clai_reopen.sysinfo.locks import LOCK_PROBE_PY, LOCK_PROBE_SH, parse_lock_probe

        out: dict = {p: None for p in paths}  # None: can't tell
        native = {}
        for p in paths:
            try:  # Windows paths compare case-insensitively, so \\wsl.localhost vs \\WSL.LOCALHOST is fine
                rel = Path(p).relative_to(self.distro.root)
            except ValueError:
                continue  # not inside this distro: stays None
            native["/" + rel.as_posix()] = p
        if not native:
            return out
        script = ("if command -v python3 >/dev/null 2>&1; then\npython3 - \"$@\" <<'PYEOF'\n" + LOCK_PROBE_PY +
                  "\nPYEOF\nelse\n" + LOCK_PROBE_SH + "\nfi\n")
        args = ["-d", self.distro.name] + (["-u", self.env.user] if self.env.user else [])
        try:
            res = _run_wsl([*args, "-e", "sh", "-s", "--", *native], input_text=script, timeout=PROBE_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("lock probe in %s failed: %s", self.distro.name, exc)
            return out
        held = parse_lock_probe(res.stdout.decode("utf-8", "replace"))
        if not held and res.returncode != 0:
            log.warning("lock probe in %s failed (exit %s)", self.distro.name, res.returncode)
            return out
        for n, p in native.items():
            out[p] = held.get(n)  # a path the probe did not report (missing file) stays None
        return out


#: Where each CLI's Linux binary usually lives. WSL appends the Windows PATH, so a bare `codex` in a
#: distro without a Linux copy would run the Windows one (npm shim under /mnt/c) against the wrong
#: home; an absolute Linux path avoids that.
TOOL_PATHS = {
    "claude": ("{home}/.local/bin/claude", "/usr/local/bin/claude", "/usr/bin/claude",
               "{home}/.npm-global/bin/claude", "{home}/.bun/bin/claude"),
    "codex": ("{home}/.local/bin/codex", "/usr/local/bin/codex", "/usr/bin/codex",
              "{home}/.npm-global/bin/codex", "{home}/.bun/bin/codex"),
    "agy": ("{home}/.local/bin/agy", "/usr/local/bin/agy", "/usr/bin/agy"),
}


def tool_path_in(root: Path, home: str, tool: str) -> str:
    """The absolute path of a CLI inside the distro, or the bare name (the login shell resolves it)."""
    for cand in TOOL_PATHS.get(tool, ("{home}/.local/bin/" + tool, "/usr/local/bin/" + tool)):
        cand = cand.format(home=home)
        try:
            if os.path.lexists(to_unc(root, cand)):
                return cand
        except OSError:
            continue
    return tool


def distro_sources(distro: WslDistro, strict: bool = False) -> list[WslSource]:
    """One source per user with CLI data. Raises OSError when the distro's files can't be reached at
    all, so the caller doesn't remember it as "no CLI here" because of a transient UNC failure."""
    root = distro.root
    try:
        passwd = to_unc(root, "/etc/passwd").read_text(encoding="utf-8", errors="replace")
        users = parse_passwd(passwd)
    except OSError as exc:
        if not os.path.isdir(to_unc(root, "/etc")):
            raise OSError(f"{root} is not reachable ({exc})") from exc
        log.info("cannot read /etc/passwd of %s: %s", distro.name, exc)
        users = []
    if not users:  # fall back to /home/* + /root
        try:
            homes = [f"/home/{p.name}" for p in to_unc(root, "/home").iterdir() if p.is_dir()]
        except OSError:
            homes = []
        users = [PasswdUser(h.rsplit("/", 1)[-1], 1000, h, "/bin/bash") for h in homes]
        users.append(PasswdUser("root", 0, "/root", "/bin/bash"))
    out: list[WslSource] = []
    multi = sum(1 for u in users if _has_claude(root, u.home)) > 1
    for u in users:
        if not _has_claude(root, u.home):
            continue
        home_unc = to_unc(root, u.home)
        label = f"WSL · {distro.name}" + (f" ({u.name})" if multi else "")
        env = Env(
            env_id=f"wsl:{distro.name}:{u.name}",
            kind="wsl",
            label=label,
            claude_dir=home_unc / ".claude",
            home=home_unc,
            native_home=u.home,
            distro=distro.name,
            user=u.name,
            login_shell=u.shell or "/bin/bash",
            fs_root=root,
        )
        out.append(WslSource(env, distro, strict=strict))
    return out


CLI_MARKERS = (".claude/projects", ".claude/sessions", ".codex/sessions",
               ".gemini/antigravity-cli/conversation_summaries.db")


def _has_claude(root: Path, home: str) -> bool:
    """Does this user have any supported CLI's data (Claude Code, Codex, Antigravity)?"""
    for marker in CLI_MARKERS:
        try:
            if os.path.exists(to_unc(root, f"{home}/{marker}")):
                return True
        except OSError:
            continue
    return False


def distro_may_match(env_filter: str | None, distro: str) -> bool:
    """Could `wsl:<distro>:<user>` contain env_filter for some user? (User names have no ':'.)
    Lets `--env win:...` skip every distro without booting it."""
    if not env_filter:
        return True
    f = env_filter.lower()
    prefix = f"wsl:{distro.lower()}:"
    if f in prefix or ":" not in f:
        return True  # inside the prefix, or possibly inside the user name
    return any(f.startswith(prefix[i:]) and ":" not in f[len(prefix) - i:] for i in range(len(prefix)))


def wsl_sources(cfg: dict, store: Store, boot_stopped: bool = True,
                env_filter: str | None = None) -> list[WslSource]:
    wcfg = cfg.get("wsl", {})
    excludes = [str(x) for x in wcfg.get("exclude", [])]
    recheck_ms = int(wcfg.get("recheck_empty_days", 7)) * 24 * 3600 * 1000
    known = store.load().get("wsl_known", {})
    running = running_distros()
    now = now_ms()
    out: list[WslSource] = []
    for info in list_distros():
        if any(fnmatch.fnmatch(info.name.lower(), pat.lower()) for pat in excludes):
            continue
        if not distro_may_match(env_filter, info.name):
            continue
        is_running = info.name in running
        k = known.get(info.name)
        if not is_running:
            if not boot_stopped:
                continue
            if k is not None and not k.get("users") and now - k.get("checked_at", 0) < recheck_ms:
                continue  # known to have no supported CLI; don't boot it
        distro = WslDistro(info, running_before=is_running)
        try:
            # the agent (boot_stopped=False) must not record a guessed liveness as a snapshot
            srcs = distro_sources(distro, strict=not boot_stopped)
        except OSError as exc:
            log.warning("scanning %s failed: %s", info.name, exc)
            continue
        store.set_wsl_known(info.name, [s.env.user or "" for s in srcs], now)
        out.extend(srcs)
    return out


def windows_path_to_wsl(path: str) -> str:
    """C:\\Users\\a -> /mnt/c/Users/a (default automount root)."""
    p = PureWindowsPath(path)
    if not p.drive or len(p.drive) != 2:
        return path
    return "/mnt/" + p.drive[0].lower() + "/" + "/".join(p.parts[1:])
