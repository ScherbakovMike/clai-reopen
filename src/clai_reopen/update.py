"""New versions: ask GitHub for the latest release, download it, check it, and install it the way this copy
was installed.

How a copy was installed decides how it is updated (`install_kind`):

- "msi": Windows, installed by the .msi. The new .msi is downloaded and run; the installer closes
  clai-reopen while it replaces the files and starts the background watcher again afterwards.
- "deb" / "rpm": Linux, installed from the package. The new package is installed by the system's package
  tool, through pkexec (the desktop's password prompt) or sudo (in a terminal).
- "portable": an unpacked zip / tar.gz, or the macOS app. The archive is unpacked next to the program,
  the program files are swapped (the old ones are kept until the next start), and clai-reopen restarts.
- "scoop" / "homebrew": installed by Scoop or as a Homebrew cask. That package manager updates it, so it
  says which command does; replacing the files here would leave the package manager's records behind.
- "manual": running from Python (pipx, uv, a source checkout): it says which command updates it.

Nothing is installed that doesn't match the SHA-256 GitHub publishes for it (the asset's digest, or the
release's SHA256SUMS file). The check sends GitHub nothing but a plain request for the latest release.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from clai_reopen import APP_NAME, REPO_URL, __version__, paths
from clai_reopen.i18n import N_, _

log = logging.getLogger(__name__)

OWNER_REPO = REPO_URL.removeprefix("https://github.com/")
API_URL = f"https://api.github.com/repos/{OWNER_REPO}/releases/latest"
DOWNLOAD_PREFIX = f"{REPO_URL}/releases/download/"
# tests point the updater at a local stand-in for GitHub (tests/e2e/update/fake_github.py)
API_ENV = "CLAI_REOPEN_UPDATE_API"
WAIT_PID_ENV = "CLAI_REOPEN_WAIT_PID"  # a restarted copy waits for the old one to exit first
# How old the last check may be before GitHub is asked again: while clai-reopen runs, and when it starts (a
# sign-in, a launch), so a new version shows up soon after. GitHub allows 60 unauthenticated requests an hour
# per address, which an office or a VPN shares.
CHECK_INTERVAL_S = 6 * 3600
START_CHECK_AGE_S = 3600
STATE_FILE = "update.json"
UPDATES_DIR = "updates"
# the program files a portable update swaps (whichever of them sit in the program's folder)
PROGRAMS = ("clai-reopen.exe", "clai-reopen-gui.exe", "clai-reopen", "clai-reopen.app")
OLD_SUFFIX = ".old"
# Linux CA bundles, for a build whose OpenSSL looks elsewhere (a binary built on Ubuntu, run on Fedora)
CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
            "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/ca-bundle.pem", "/etc/ssl/cert.pem")
MSI_MARKER_KEY = r"Software\clai-reopen\Installer"  # written by the .msi, removed when it is uninstalled

Progress = Callable[[int, int], None]  # (bytes so far, total bytes)


class UpdateError(Exception):
    """Something the user should read: why there is no update, or why it failed."""


# -- releases -----------------------------------------------------------------------------------------
@dataclass
class Asset:
    name: str
    url: str
    size: int = 0
    sha256: str | None = None


@dataclass
class Release:
    version: str  # "0.3.0"
    tag: str  # "v0.3.0"
    page: str  # the release page on GitHub
    notes: str = ""  # the release notes (Markdown)
    assets: list[Asset] = field(default_factory=list)

    def asset(self, name: str) -> Asset | None:
        return next((a for a in self.assets if a.name == name), None)

    @classmethod
    def from_api(cls, data: dict) -> Release:
        tag = str(data.get("tag_name") or "")
        if not tag or version_tuple(tag) is None:
            raise UpdateError(_("GitHub's latest release has an unexpected tag: {tag}").format(tag=repr(tag)))
        assets = []
        for a in data.get("assets") or []:
            digest = str(a.get("digest") or "")
            assets.append(Asset(name=str(a.get("name", "")), url=str(a.get("browser_download_url", "")),
                                size=int(a.get("size") or 0),
                                sha256=digest[7:].lower() if digest.startswith("sha256:") else None))
        return cls(version=tag.removeprefix("v"), tag=tag, page=str(data.get("html_url") or REPO_URL + "/releases"),
                   notes=str(data.get("body") or ""), assets=assets)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> Release:
        return cls(version=d["version"], tag=d["tag"], page=d["page"], notes=d.get("notes", ""),
                   assets=[Asset(**a) for a in d.get("assets", [])])


def version_tuple(v: str) -> tuple[int, ...] | None:
    """(0, 3, 0) for "v0.3.0", "0.3.0" or a test build's "0.3.0+dev.abc1234"; None if it isn't a version."""
    core = v.strip().removeprefix("v").split("+")[0].split("-")[0]
    try:
        nums = tuple(int(x) for x in core.split("."))
    except ValueError:
        return None
    return nums if 1 <= len(nums) <= 4 else None


def is_newer(candidate: str, current: str = __version__) -> bool:
    a, b = version_tuple(candidate), version_tuple(current)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


# -- talking to GitHub -------------------------------------------------------------------------------
def api_url() -> str:
    return os.environ.get(API_ENV) or API_URL


def _origin(url: str) -> str:
    parts = url.split("/", 3)
    return "/".join(parts[:3]) + "/" if len(parts) >= 3 else url


def allowed_download(url: str) -> bool:
    """Only this project's release downloads (or, in tests, the stand-in server's)."""
    override = os.environ.get(API_ENV)
    if override:
        return url.startswith(_origin(override))
    return url.startswith(DOWNLOAD_PREFIX)


def ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if sys.platform != "win32" and not os.environ.get("SSL_CERT_FILE"):
        found = ssl.get_default_verify_paths()
        has_default = (found.cafile and os.path.isfile(found.cafile)) or (
            found.capath and os.path.isdir(found.capath) and any(os.scandir(found.capath)))
        if not has_default:
            for f in CA_FILES:
                if os.path.isfile(f):
                    ctx.load_verify_locations(cafile=f)
                    break
    return ctx


def _request(url: str, accept: str = "application/vnd.github+json", etag: str | None = None):
    headers = {"User-Agent": f"{APP_NAME}/{__version__} (+{REPO_URL})", "Accept": accept,
               "X-GitHub-Api-Version": "2022-11-28"}
    if etag:
        headers["If-None-Match"] = etag
    return urllib.request.Request(url, headers=headers)


def _open(req: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())  # noqa: S310 (https, or a test server)


RATE_LIMITED = "GitHub's limit on checks from this network is used up for now"  # tests/e2e/update looks for it


def _http_error(exc: urllib.error.HTTPError) -> UpdateError:
    if exc.code in (403, 429) and (exc.headers.get("X-RateLimit-Remaining") == "0" or exc.code == 429):
        # the English starts with RATE_LIMITED
        return UpdateError(_("GitHub's limit on checks from this network is used up for now; it will be checked "
                             "again later."))
    if exc.code == 404:
        return UpdateError(_("GitHub has no published release of clai-reopen yet."))
    return UpdateError(_("GitHub answered with an error ({code} {reason}).").format(code=exc.code, reason=exc.reason))


def fetch_latest(etag: str | None = None, timeout: float = 15) -> tuple[Release | None, str | None]:
    """The latest release and its ETag; (None, etag) if it hasn't changed since that ETag."""
    try:
        with _open(_request(api_url(), etag=etag), timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            return Release.from_api(data), r.headers.get("ETag")
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, etag
        raise _http_error(exc) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise UpdateError(_("Couldn't reach GitHub: {error}").format(error=reason)) from exc


# -- remembering checks ------------------------------------------------------------------------------
def _state_path() -> Path:
    return paths.state_dir() / STATE_FILE


def load_state() -> dict:
    try:
        d = json.loads(_state_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(d: dict) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _update_state(**changes) -> None:
    st = load_state()
    st.update(changes)
    try:
        save_state(st)
    except OSError:
        log.warning("could not save %s", _state_path(), exc_info=True)


def check(force: bool = False, *, max_age: float = CHECK_INTERVAL_S, now: float | None = None,
          fetch: Callable[..., tuple[Release | None, str | None]] | None = None,
          current: str = __version__) -> Release | None:
    """The latest release if it is newer than this copy, else None.

    Asks GitHub when the last check is older than max_age (every time with force); otherwise it answers from
    the last check.
    Raises UpdateError only with force: a background check that fails just tries again later."""
    now = time.time() if now is None else now
    st = load_state()
    latest = None
    if st.get("latest"):
        try:
            latest = Release.from_json(st["latest"])
        except (KeyError, TypeError):
            latest = None
    age = now - float(st.get("checked_at") or 0)
    if force or latest is None or not (0 <= age < max_age):
        try:
            rel, etag = (fetch or fetch_latest)(st.get("etag") if latest else None)
        except UpdateError as exc:
            if force:
                raise
            log.info("update check: %s", exc)
            return latest if latest and is_newer(latest.version, current) else None
        if rel is not None:
            latest = rel
            st["latest"], st["etag"] = rel.to_json(), etag
        st["checked_at"] = now
        try:
            save_state(st)
        except OSError:
            log.warning("could not save %s", _state_path(), exc_info=True)
        log.info("update check: latest release %s (this is %s)", latest.version if latest else "?", current)
    return latest if latest and is_newer(latest.version, current) else None


def skip(version: str) -> None:
    """Don't offer this version again (a newer one is offered as usual)."""
    _update_state(skipped=version)


def is_skipped(version: str) -> bool:
    return load_state().get("skipped") == version


def should_notify(version: str) -> bool:
    """One notification per version."""
    st = load_state()
    return st.get("notified") != version and st.get("skipped") != version


def mark_notified(version: str) -> None:
    _update_state(notified=version)


# -- how this copy was installed ----------------------------------------------------------------------
def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def program_path() -> Path:
    """The running program: the .exe, the Linux binary, or the macOS app bundle."""
    exe = Path(sys.executable).resolve()
    if sys.platform == "darwin" and exe.parent.name == "MacOS" and exe.parents[1].name == "Contents" \
            and exe.parents[2].suffix == ".app":
        return exe.parents[2]
    return exe


def program_folder() -> Path:
    return program_path().parent


def platform_id() -> str | None:
    """The release's name for this system, as in clai-reopen-0.3.0-<platform>.zip."""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        return "windows-x64"
    if sys.platform == "darwin":
        return "macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"
    if sys.platform.startswith("linux") and machine in ("x86_64", "amd64"):
        return "linux-x64"
    return None


def _msi_installed(folder: Path) -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Programs" / APP_NAME
    if os.path.normcase(str(folder)) != os.path.normcase(str(base)):
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MSI_MARKER_KEY) as k:
            winreg.QueryValueEx(k, "gui")
        return True
    except OSError:
        return False


def _linux_package(path: Path) -> str | None:
    """"deb" or "rpm" if the system's package database owns this file."""
    if not str(path).startswith("/usr/"):
        return None
    for tool, kind in (("dpkg-query", "deb"), ("rpm", "rpm")):
        exe = shutil.which(tool)
        if not exe:
            continue
        args = [exe, "-S", str(path)] if kind == "deb" else [exe, "-qf", str(path)]
        try:
            if subprocess.run(args, capture_output=True, timeout=30).returncode == 0:
                return kind
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _package_manager(prog: Path) -> str | None:
    """"scoop" or "homebrew" if that package manager installed this copy, and so updates it."""
    folder = prog.parent
    # Scoop: <scoop>\apps\clai-reopen\<version>\ (reached through the "current" junction), next to the
    # record Scoop writes into every app version it installs (scoop-manifest.json and scoop-install.json;
    # manifest.json and install.json before Scoop renamed them)
    if folder.parent.parent.name.lower() == "apps" and any(
            (folder / f"{prefix}manifest.json").is_file() and (folder / f"{prefix}install.json").is_file()
            for prefix in ("scoop-", "")):
        return "scoop"
    # Homebrew cask: the command is a link into <prefix>/Caskroom/clai-reopen/<version>/; the app itself is
    # moved to /Applications, and Homebrew keeps its record of the cask in the Caskroom
    if "Caskroom" in prog.parts:
        return "homebrew"
    if sys.platform == "darwin" and prog.parent in (Path("/Applications"), Path.home() / "Applications"):
        for prefix in (os.environ.get("HOMEBREW_PREFIX"), "/opt/homebrew", "/usr/local"):
            if prefix and (Path(prefix) / "Caskroom" / APP_NAME).is_dir():
                return "homebrew"
    return None


def install_kind() -> str:
    if not frozen():
        return "manual"
    prog = program_path()
    owner = _package_manager(prog)
    if owner:
        return owner
    if sys.platform == "win32":
        return "msi" if _msi_installed(prog.parent) else "portable"
    if sys.platform.startswith("linux"):
        return _linux_package(prog) or "portable"
    return "portable"


def asset_name(version: str, kind: str) -> str | None:
    plat = platform_id()
    if plat is None:
        return None
    ext = {"msi": "msi", "deb": "deb", "rpm": "rpm"}.get(kind)
    if ext is None:
        ext = "tar.gz" if plat.startswith("linux") else "zip"
    return f"{APP_NAME}-{version}-{plat}.{ext}"


MANUAL_HINT = N_("Update it the way you installed it: `pipx upgrade clai-reopen` (or `uv tool upgrade "
                 "clai-reopen`), or download the new version from the release page.")
PACKAGE_MANAGER_HINTS = {
    # Scoop refuses to update a program that is running, before anything of ours could close it
    "scoop": N_("Scoop installed this copy, so update it with Scoop: choose Quit clai-reopen in the tray "
                "icon's menu, then run `scoop update clai-reopen`."),
    "homebrew": N_("Homebrew installed this copy, so update it with Homebrew: `brew upgrade --cask clai-reopen`."),
}


@dataclass
class Plan:
    kind: str
    asset: Asset | None = None
    reason: str = ""  # kind "manual": why, and what to do instead

    @property
    def automatic(self) -> bool:
        return self.asset is not None

    def describe(self) -> str:
        """What installing does, for the question before it starts."""
        if self.kind == "msi":
            return _("The installer opens. clai-reopen closes while it runs and starts again when it's done; "
                     "your settings and history are kept.")
        if self.kind in ("deb", "rpm"):
            return _("Your system asks for your password to install the package; then clai-reopen restarts.")
        if self.kind == "portable":
            return _("The program in {folder} is replaced and clai-reopen restarts; your settings and history are "
                     "kept.").format(folder=program_folder())
        return self.reason


def plan_for(release: Release, kind: str | None = None) -> Plan:
    kind = kind or install_kind()
    if kind == "manual":
        return Plan("manual", reason=_(MANUAL_HINT))
    if kind in PACKAGE_MANAGER_HINTS:
        return Plan(kind, reason=_(PACKAGE_MANAGER_HINTS[kind]))
    name = asset_name(release.version, kind)
    asset = release.asset(name) if name else None
    if asset is None:
        return Plan("manual", reason=_("Version {version} has no download for this system ({file}); see the "
                                       "release page.").format(version=release.version,
                                                               file=name or platform.machine()))
    if kind == "portable" and not os.access(program_folder(), os.W_OK):
        return Plan("manual", reason=_("clai-reopen can't write to {folder}. Download the new version from the "
                                       "release page and replace it there.").format(folder=program_folder()))
    return Plan(kind, asset)


# -- downloading -------------------------------------------------------------------------------------
def updates_dir() -> Path:
    return paths.state_dir() / UPDATES_DIR


def _sums_from(release: Release, timeout: float) -> dict[str, str]:
    sums = next((a for a in release.assets if a.name.endswith("SHA256SUMS.txt")), None)
    if sums is None or not allowed_download(sums.url):
        return {}
    try:
        with _open(_request(sums.url, accept="application/octet-stream"), timeout) as r:
            text = r.read(1 << 20).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError(_("Couldn't download the checksums: {error}").format(error=getattr(exc, "reason", exc))) from exc
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64:
            out[parts[1].lstrip("*")] = parts[0].lower()
    return out


def expected_sha256(release: Release, asset: Asset, timeout: float = 30) -> str:
    sha = asset.sha256 or _sums_from(release, timeout).get(asset.name)
    if not sha:
        raise UpdateError(_("GitHub publishes no checksum for {file}, so it isn't installed.").format(file=asset.name))
    return sha


def download(release: Release, asset: Asset, progress: Progress | None = None, timeout: float = 60) -> Path:
    """Download into the updates folder and check it against its SHA-256. Returns the file."""
    if not allowed_download(asset.url):
        raise UpdateError(_("Refusing to download from an unexpected address: {url}").format(url=asset.url))
    sha = expected_sha256(release, asset)
    folder = updates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():  # one download at a time: earlier ones are no longer needed
        if old.name != asset.name and not installed_package(old):
            _remove(old)
    dest = folder / asset.name
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    done = 0
    limit = asset.size + (1 << 20) if asset.size else 1 << 31
    try:
        with _open(_request(asset.url, accept="application/octet-stream"), timeout) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or asset.size or 0)
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > limit:
                    raise UpdateError(_("{file} is larger than GitHub says it is.").format(file=asset.name))
                h.update(chunk)
                f.write(chunk)
                if progress:
                    progress(done, total)
    except urllib.error.HTTPError as exc:
        _remove(part)
        raise _http_error(exc) from exc
    except (urllib.error.URLError, OSError) as exc:
        _remove(part)
        raise UpdateError(_("The download failed: {error}").format(error=getattr(exc, "reason", exc))) from exc
    except UpdateError:
        _remove(part)
        raise
    if h.hexdigest() != sha:
        _remove(part)
        raise UpdateError(_("The download of {file} doesn't match its published SHA-256 checksum, so it wasn't "
                            "installed. Try again later.").format(file=asset.name))
    os.replace(part, dest)
    log.info("downloaded %s (%d bytes, sha256 ok)", dest, done)
    return dest


def _download_version(name: str) -> str:
    return name.removeprefix(APP_NAME + "-").split("-")[0]


def installed_package(f: Path) -> bool:
    """The .msi this copy was installed from by an update. Windows Installer keeps where that was and reads
    it again to repair clai-reopen (Settings > Apps), so it stays until a newer version replaces it."""
    return f.suffix == ".msi" and version_tuple(_download_version(f.name)) == version_tuple(__version__)


def remove_downloads() -> None:
    """At an uninstall: the downloads, including the kept .msi, go too."""
    _remove(updates_dir())


def _remove(p: Path) -> None:
    try:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.debug("could not remove %s", p, exc_info=True)


# -- installing ---------------------------------------------------------------------------------------
def install(plan: Plan, file: Path, version: str, *, quiet: bool = False, gui: bool = False) -> str:
    """Install a checked download. "started": the Windows installer runs on its own (it closes and restarts
    clai-reopen itself); "installed": done, restart to use it."""
    if plan.kind == "msi":
        run_msi(file, quiet=quiet)
        return "started"
    if plan.kind in ("deb", "rpm"):
        install_package(file, plan.kind, gui=gui)
        _check_installed(program_path(), version)
        return "installed"
    if plan.kind == "portable":
        swap_portable(file, program_folder(), version)
        return "installed"
    raise UpdateError(plan.reason or MANUAL_HINT)


def run_msi(file: Path, quiet: bool = False) -> None:
    system = os.environ.get("SystemRoot") or r"C:\Windows"
    cmd = [str(Path(system) / "System32" / "msiexec.exe"), "/i", str(file),
           "/l*v", str(updates_dir() / "msi-update.log")]
    if quiet:
        cmd += ["/qn", "/norestart"]
    log.info("starting the installer: %s", subprocess.list2cmdline(cmd))
    spawn_detached(cmd)


def package_command(file: Path, kind: str, gui: bool = False) -> list[str]:
    if kind == "deb":
        tool = [shutil.which("apt-get") or "", "install", "-y", str(file)]
        if not tool[0]:
            tool = [shutil.which("dpkg") or "dpkg", "-i", str(file)]
    else:
        if shutil.which("dnf"):
            tool = [shutil.which("dnf") or "dnf", "install", "-y", str(file)]
        elif shutil.which("zypper"):
            tool = [shutil.which("zypper") or "zypper", "--non-interactive", "install", "--allow-unsigned-rpm",
                    str(file)]
        elif shutil.which("yum"):
            tool = [shutil.which("yum") or "yum", "install", "-y", str(file)]
        else:
            tool = [shutil.which("rpm") or "rpm", "-U", str(file)]
    if getattr(os, "geteuid", lambda: -1)() == 0:
        return tool
    if gui and shutil.which("pkexec"):
        return [shutil.which("pkexec") or "pkexec", *tool]
    if shutil.which("sudo"):
        # in a terminal sudo asks for the password itself; without one it must not wait for it
        return ["sudo", *tool] if sys.stdin is not None and sys.stdin.isatty() else ["sudo", "-n", *tool]
    raise UpdateError(_("Installing the package needs administrator rights: run  {command}").format(
        command="sudo " + " ".join(tool)))


SUDO_NEEDS_PASSWORD = "password is required"  # sudo -n's message, in the C locale
TERMINAL_INSTALL_WAIT = 1800.0


def install_package(file: Path, kind: str, gui: bool = False) -> None:
    cmd = package_command(file, kind, gui=gui)
    log.info("installing the package: %s", " ".join(cmd))
    no_prompt = cmd[:2] == ["sudo", "-n"]
    output = ""
    try:
        if no_prompt:  # its message must be readable: C locale, and kept
            r = subprocess.run(cmd, timeout=1800, capture_output=True, text=True, env=dict(os.environ, LC_ALL="C"))
            output = f"{r.stdout or ''}{r.stderr or ''}"
        else:
            r = subprocess.run(cmd, timeout=1800)
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(_("Couldn't run {program}: {error}").format(program=cmd[0], error=exc)) from exc
    if no_prompt and r.returncode != 0 and SUDO_NEEDS_PASSWORD in output:
        # no graphical password prompt here (openSUSE doesn't install pkexec): sudo asks in a terminal
        if gui and install_in_terminal(cmd[2:]):
            return
        raise UpdateError(_("The package wasn't installed: that needs your password. Install it yourself: "
                            "{command}").format(command="sudo " + " ".join(cmd[2:])))
    if r.returncode != 0:
        if output:
            log.warning("%s", output.strip()[-2000:])
        if cmd[0].endswith("pkexec") and r.returncode == 127 and gui and install_in_terminal(cmd[1:]):
            return  # 127: no password agent to ask with (126 would be the dialog cancelled)
        if cmd[0].endswith("pkexec") and r.returncode in (126, 127):
            raise UpdateError(_("The package wasn't installed: the password prompt was cancelled or isn't "
                                "available. Install it yourself: {command}").format(command="sudo " + " ".join(cmd[1:])))
        raise UpdateError(_("Installing the package failed ({program} exit code {code}).").format(
            program=Path(cmd[0]).name, code=r.returncode))


def install_in_terminal(tool: list[str], wait: float | None = None) -> bool:
    """Run `sudo <tool>` in the desktop's terminal, where sudo asks for the password itself, and wait for it.
    True once it has installed; UpdateError if it didn't; False if there is no terminal to open."""
    import shlex

    from clai_reopen.launch import linux as terminals
    from clai_reopen.launch.envclean import spawn

    term = terminals.detect_terminal()
    if term is None or os.path.basename(term) == "tmux" or not terminals.has_display():
        return False
    folder = updates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    status = folder / "install-status"
    status.unlink(missing_ok=True)
    tmp = shlex.quote(str(status) + ".tmp")
    q = shlex.quote  # the messages are in the window's language
    script = (
        f"echo {q(_('Installing the new version of clai-reopen: sudo asks for a password.'))}; echo; "
        f"sudo {shlex.join(tool)}; s=$?; echo \"$s\" > {tmp} && mv {tmp} {shlex.quote(str(status))}; echo; "
        f"if [ \"$s\" -eq 0 ]; then echo {q(_('Done: clai-reopen starts again. You can close this window.'))}; "
        f"else echo {q(_('Not installed. Exit code:'))} \"$s\"; fi; "
        f"printf '%s ' {q(_('Press Enter to close this window.'))}; read _"
    )
    argv = [term, *terminals.terminal_args(os.path.basename(term), "clai-reopen update", str(Path.home()),
                                           ["sh", "-c", script])[1:]]
    log.info("no graphical password prompt: installing in a terminal: %s", subprocess.list2cmdline(argv))
    try:
        spawn(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL)
    except OSError as exc:
        log.warning("could not open %s: %s", term, exc)
        return False
    end = time.monotonic() + (TERMINAL_INSTALL_WAIT if wait is None else wait)
    while time.monotonic() < end:
        try:
            code = status.read_text().strip()
        except OSError:
            time.sleep(1)
            continue
        status.unlink(missing_ok=True)
        if code == "0":
            return True
        raise UpdateError(_("The package wasn't installed (sudo exit code {code}). Install it yourself: "
                            "{command}").format(code=code, command="sudo " + " ".join(tool)))
    raise UpdateError(_("The package wasn't installed: nothing happened in the terminal window. Install it "
                        "yourself: {command}").format(command="sudo " + " ".join(tool)))


def _check_installed(program: Path, version: str) -> None:
    exe = program / "Contents" / "MacOS" / APP_NAME if program.suffix == ".app" else program
    try:  # no console window flashing up from the windowed app
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(_("The new version doesn't start: {error}").format(error=exc)) from exc
    if version not in out.split():
        raise UpdateError(_("The new version reports {found} instead of {expected}.").format(
            found=out.strip() or "-", expected=f"{APP_NAME} {version}"))


# -- portable copies: swap the program files ----------------------------------------------------------
def _safe_member(name: str) -> bool:
    p = Path(name)
    return not (p.is_absolute() or name.startswith(("/", "\\")) or ".." in p.parts or ":" in name)


def extract(archive: Path, dest: Path) -> Path:
    """Unpack a release archive into dest; returns its clai-reopen folder."""
    dest.mkdir(parents=True, exist_ok=True)
    name = archive.name
    if name.endswith(".zip") and sys.platform == "darwin":
        # ditto keeps the app bundle's symlinks, permissions and code signature
        subprocess.run(["ditto", "-x", "-k", str(archive), str(dest)], check=True, capture_output=True)
    elif name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                if not _safe_member(info.filename):
                    raise UpdateError(_("{file} contains an unexpected path: {path}").format(file=name, path=info.filename))
            z.extractall(dest)
    elif name.endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as t:
            for m in t.getmembers():
                if not _safe_member(m.name) or not (m.isfile() or m.isdir()):
                    raise UpdateError(_("{file} contains an unexpected entry: {path}").format(file=name, path=m.name))
                target = dest / m.name
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                src = t.extractfile(m)
                assert src is not None
                with src, open(target, "wb") as f:
                    shutil.copyfileobj(src, f)
                os.chmod(target, m.mode & 0o755)
    else:
        raise UpdateError(_("Don't know how to unpack {file}").format(file=name))
    root = dest / APP_NAME
    if not root.is_dir():
        raise UpdateError(_("{file} has no {folder} folder inside.").format(file=name, folder=APP_NAME))
    return root


def _free_old_name(p: Path) -> Path:
    """<name>.old, or .old2, ... when an earlier one is still in use (Windows can't delete a running exe)."""
    for i in range(1, 100):
        cand = p.with_name(p.name + OLD_SUFFIX + ("" if i == 1 else str(i)))
        if not cand.exists():
            return cand
        _remove(cand)
        if not cand.exists():
            return cand
    raise UpdateError(_("Too many old copies of {file} in {folder}").format(file=p.name, folder=p.parent))


def swap_portable(archive: Path, folder: Path, version: str) -> list[str]:
    """Unpack next to the program, check the new program starts and reports `version`, then swap each
    program file that is in `folder` (the running ones are renamed to *.old: every system allows that)."""
    work = folder / f".{APP_NAME}-update-{os.getpid()}"
    _remove(work)
    try:
        new_root = extract(archive, work)
        names = [n for n in PROGRAMS if (new_root / n).exists() and (folder / n).exists()]
        if program_path().name not in names and program_path().parent == folder:
            raise UpdateError(_("The download has no {file}.").format(file=program_path().name))
        if not names:
            raise UpdateError(_("Nothing in {folder} to replace.").format(folder=folder))
        check = new_root / (program_path().name if program_path().name in names else names[0])
        if check.name == "clai-reopen-gui.exe" and (new_root / "clai-reopen.exe").exists():
            check = new_root / "clai-reopen.exe"  # the console one prints the version
        _check_installed(check, version)
        swapped: list[tuple[Path, Path]] = []
        try:
            for n in names:
                cur, old = folder / n, _free_old_name(folder / n)
                cur.rename(old)
                try:
                    (new_root / n).rename(cur)
                except OSError:
                    old.rename(cur)
                    raise
                swapped.append((cur, old))
        except OSError as exc:
            for cur, old in reversed(swapped):  # put the old version back
                _remove(cur)
                old.rename(cur)
            raise UpdateError(_("Couldn't replace the program in {folder}: {error}").format(folder=folder, error=exc)) from exc
        log.info("updated %s in %s to %s", ", ".join(names), folder, version)
        return names
    finally:
        _remove(work)


def cleanup_after_update() -> None:
    """At start: remove what an earlier update left (the old program files, a finished download; not the
    .msi of this version, see installed_package)."""
    if not frozen():
        return
    folder = program_folder()
    for n in PROGRAMS:
        for old in folder.glob(n + OLD_SUFFIX + "*"):
            _remove(old)
    try:
        for f in updates_dir().iterdir():
            if f.suffix != ".log" and not is_newer(_download_version(f.name)) and not installed_package(f):
                _remove(f)
    except OSError:
        pass


# -- restarting ---------------------------------------------------------------------------------------
def restart_command(agent: bool, show: bool = False) -> list[str]:
    """How to start the (updated) program again: the background watcher (with its window open if it was),
    or the window."""
    args = (["agent"] if show else ["agent", "--background"]) if agent else ["gui"]
    exe = Path(sys.executable)
    if not frozen():
        if sys.platform == "win32" and exe.with_name("pythonw.exe").exists():
            exe = exe.with_name("pythonw.exe")
        return [str(exe), "-m", "clai_reopen", *args]
    if sys.platform == "win32":
        gui = exe.with_name("clai-reopen-gui.exe")
        if gui.exists():
            exe = gui
    return [str(exe), *args]


def spawn_detached(cmd: list[str], env: dict[str, str] | None = None) -> None:
    """Start a process that outlives this one (and the Windows installer's custom action)."""
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:  # out of a job object that would end it with us, if the job allows that
            subprocess.Popen(cmd, close_fds=True, env=env,
                             creationflags=flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
        except OSError:
            subprocess.Popen(cmd, close_fds=True, env=env, creationflags=flags)
    else:
        subprocess.Popen(cmd, close_fds=True, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def restart(agent: bool, show: bool = False) -> None:
    """Start the program again once this process has exited (the caller quits right after)."""
    env = dict(os.environ)
    env[WAIT_PID_ENV] = str(os.getpid())
    cmd = restart_command(agent, show)
    log.info("restarting: %s", subprocess.list2cmdline(cmd))
    spawn_detached(cmd, env=env)


def pid_running(pid: int) -> bool:
    if sys.platform == "win32":
        from clai_reopen.sysinfo import winapi

        return winapi.process_creation_filetime(pid) is not None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_for_previous(timeout: float = 30) -> None:
    """A restarted copy: wait until the one that started it has exited (it still holds the agent lock and
    the window's port)."""
    pid = os.environ.pop(WAIT_PID_ENV, None)
    if not pid:
        return
    end = time.monotonic() + timeout
    while time.monotonic() < end and pid.isdigit() and pid_running(int(pid)):
        time.sleep(0.2)
