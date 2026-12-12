"""Create desktop VMs of the Linux distributions clai-reopen's packages are for, in Hyper-V.

    .venv\\Scripts\\python tests\\e2e\\hyperv\\distro_vm.py create debian13 fedora45 leap16
    .venv\\Scripts\\python tests\\e2e\\hyperv\\distro_vm.py wait debian13

Each VM gets, from the distribution's official cloud image (its checksum is checked) and cloud-init:
- user "tester" with the SSH key and console password of tests/e2e/hyperv/out (made by New-TestVM.ps1,
  or here) and sudo without a password;
- a desktop that signs "tester" in automatically, without a screen lock: GNOME on Wayland (Fedora),
  KDE Plasma (openSUSE Leap) or Xfce (Debian);
- the Hyper-V guest services (the host sees the VM's address);
- a polkit rule that lets "tester" run the package manager through pkexec without a password: the
  app's update installs the package that way, and an automated test can't type into the password
  dialog. Only for these throwaway VMs.

Needs: membership in "Hyper-V Administrators", qemu-img, ssh, and uv (the seed ISO is built with pycdlib).
Disks go to $CLAI_VM_DIR/<vm>/ (tests/e2e/hyperv/out/<vm>/, git-ignored, if it isn't set); downloaded images to
out/images/. Set CLAI_VM_DIR when the repository sits in a folder that is synced or backed up (OneDrive, Google
Drive, ...): those tools read a VM's disk file again each time the VM writes to it, and the VM slows to a crawl.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
VM_DIR = Path(os.environ.get("CLAI_VM_DIR") or OUT)  # the VMs' disks and seed ISOs
KEY = OUT / "id_ed25519"
# the VMs' host keys (they change with every new VM); not NUL, which Git Bash's ssh writes as a file
KNOWN_HOSTS = OUT / "known_hosts"
PASSWORD_FILE = OUT / "tester-password.txt"
READY = "/var/lib/cloud/instance/clai-reopen-ready"

POLKIT_RULE = """\
// clai-reopen desktop tests, throwaway VM only: the app installs its update through pkexec, and an
// automated test can't type into the password dialog
polkit.addRule(function (action, subject) {
  if (action.id == "org.freedesktop.policykit.exec" && subject.user == "tester") {
    var program = action.lookup("program") || "";
    if (/\\/(apt-get|dpkg|dnf|dnf5|zypper|rpm)$/.test(program)) return polkit.Result.YES;
  }
});
"""

GNOME_DCONF = """\
[org/gnome/desktop/session]
idle-delay=uint32 0

[org/gnome/desktop/screensaver]
lock-enabled=false

[org/gnome/settings-daemon/plugins/power]
sleep-inactive-ac-type='nothing'
"""


@dataclass
class Distro:
    name: str  # the VM's name and host name
    image_url: str
    sums_url: str
    admin_group: str
    files: dict[str, str] = field(default_factory=dict)
    runcmd: list[str] = field(default_factory=list)
    memory_gb: int = 4

    @property
    def image(self) -> Path:
        return OUT / "images" / self.image_url.rsplit("/", 1)[1]


FEDORA = "https://download.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/"
LEAP = "https://download.opensuse.org/distribution/leap/16.0/appliances/"
DEBIAN = "https://cloud.debian.org/images/cloud/trixie/latest/"

DISTROS = {
    "fedora45": Distro(
        "clai-fedora45",
        FEDORA + "Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2",
        FEDORA + "Fedora-Cloud-45-1.4-x86_64-CHECKSUM",
        "wheel",
        files={
            "/etc/gdm/custom.conf": "[daemon]\nAutomaticLoginEnable=True\nAutomaticLogin=tester\n",
            "/etc/dconf/db/local.d/00-clai-reopen-test": GNOME_DCONF,
            "/etc/dconf/profile/user": "user-db:user\nsystem-db:local\nsystem-db:site\nsystem-db:distro\n",
        },
        runcmd=[
            "dnf -y install @workstation-product-environment hyperv-daemons",
            "dnf -y remove gnome-tour gnome-initial-setup || true",
            "dconf update",
            "systemctl enable hypervkvpd.service || true",
            "systemctl set-default graphical.target",
        ],
    ),
    "leap16": Distro(
        "clai-leap16",
        LEAP + "Leap-16.0-Minimal-VM.x86_64-Cloud.qcow2",
        LEAP + "Leap-16.0-Minimal-VM.x86_64-Cloud.qcow2.sha256",
        "wheel",
        # SDDM's greeter crashes in this VM (Qt5 SDDM, X11 by default; Plasma 6 here is Wayland only), so
        # tester is signed in on tty1 by getty and the profile starts Plasma on Wayland: still a full
        # Plasma session on seat0, with its tray and Konsole
        files={
            "/etc/systemd/system/getty@tty1.service.d/autologin.conf":
                "[Service]\nExecStart=\nExecStart=-/sbin/agetty --autologin tester --noclear %I $TERM\n",
            "/etc/xdg/kscreenlockerrc": "[Daemon]\nAutolock=false\nLockOnResume=false\n",
        },
        runcmd=[
            "zypper -n --gpg-auto-import-keys refresh",
            "zypper -n install -t pattern kde_plasma",
            "zypper -n install konsole hyper-v",
            "zypper -n remove plasma6-welcome plasma-welcome || true",
            "systemctl enable hv_kvp_daemon.service || true",
            "systemctl mask display-manager-legacy.service sddm.service",
            "systemctl set-default multi-user.target",
            "printf '%s\\n' '# clai-reopen desktop test: Plasma on Wayland after the automatic sign-in on tty1' "
            "'if [ \"$(tty)\" = /dev/tty1 ] && [ -z \"${WAYLAND_DISPLAY:-}\" ]; then "
            "exec startplasma-wayland > ~/.plasma-session.log 2>&1; fi' >> /home/tester/.bash_profile",
            "chown tester:tester /home/tester/.bash_profile",
            "sync",
        ],
    ),
    "debian13": Distro(
        "clai-debian13",
        DEBIAN + "debian-13-generic-amd64.qcow2",
        DEBIAN + "SHA512SUMS",
        "sudo",
        files={
            "/etc/lightdm/lightdm.conf.d/50-clai-reopen-test.conf":
                "[Seat:*]\nautologin-user=tester\nautologin-session=xfce\n",
        },
        runcmd=[
            "DEBIAN_FRONTEND=noninteractive apt-get update",
            "DEBIAN_FRONTEND=noninteractive apt-get install -y xfce4 xfce4-terminal lightdm xorg dbus-x11 "
            "pkexec hyperv-daemons xdotool x11-utils",
            "DEBIAN_FRONTEND=noninteractive apt-get remove -y light-locker xfce4-screensaver || true",
            # without a panel configuration, Xfce asks at the first sign-in which one to use
            "install -D -o tester -g tester -m 644 /etc/xdg/xfce4/panel/default.xml "
            "/home/tester/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml",
            "chown -R tester:tester /home/tester/.config",
            "systemctl set-default graphical.target",
        ],
    ),
}


def ps(script: str, timeout: float = 300) -> str:
    """Windows PowerShell 5.1: its Hyper-V module and CIM work here (pwsh's CIM doesn't)."""
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "$ErrorActionPreference='Stop'; " + script],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"PowerShell failed: {r.stderr.strip()[-1500:]}")
    return r.stdout.strip()


def credentials() -> tuple[str, str]:
    OUT.mkdir(parents=True, exist_ok=True)
    if not KEY.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "clai-reopen-test", "-f", str(KEY)],
                       check=True)
    if not PASSWORD_FILE.exists():
        alphabet = string.ascii_letters + string.digits
        PASSWORD_FILE.write_text("".join(secrets.choice(alphabet) for _ in range(16)), encoding="utf-8")
    return KEY.with_suffix(".pub").read_text().strip(), PASSWORD_FILE.read_text(encoding="utf-8").strip()


def fetch(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    print(f"downloading {url}", flush=True)
    subprocess.run(["curl.exe", "-fL", "--retry", "3", "-s", "-o", str(part), url], check=True)
    part.replace(dest)


def expected_digest(d: Distro) -> tuple[str, str]:
    """(algorithm, hex) for the image from the distribution's checksum file."""
    with urllib.request.urlopen(d.sums_url, timeout=60) as r:
        text = r.read().decode("utf-8", "replace")
    name = d.image.name
    for line in text.splitlines():
        m = re.match(r"SHA256 \((.+)\) = ([0-9a-f]{64})$", line.strip())  # Fedora
        if m and m[1] == name:
            return "sha256", m[2]
        m = re.match(r"([0-9a-f]{64}|[0-9a-f]{128})\s+\*?(\S+)$", line.strip())  # sha256sum / sha512sum
        if m and (m[2] == name or len(text.splitlines()) == 1):
            return ("sha256" if len(m[1]) == 64 else "sha512"), m[1]
    raise RuntimeError(f"no checksum for {name} in {d.sums_url}")


def image(d: Distro) -> Path:
    algo, want = expected_digest(d)
    if not d.image.exists():
        fetch(d.image_url, d.image)
    h = hashlib.new(algo)
    with open(d.image, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != want:
        d.image.unlink()
        raise RuntimeError(f"{d.image.name}: {algo} doesn't match {d.sums_url}; deleted")
    print(f"{d.image.name}: {algo} ok", flush=True)
    return d.image


def disk(d: Distro, folder: Path, size_gb: int = 40) -> Path:
    vhdx = folder / f"{d.name}.vhdx"
    if vhdx.exists():
        return vhdx
    sparse = folder / f"{d.name}.sparse.vhdx"
    subprocess.run(["qemu-img", "convert", "-f", "qcow2", "-O", "vhdx", "-o", "subformat=dynamic",
                    str(image(d)), str(sparse)], check=True)
    # qemu-img on Windows writes an NTFS sparse file, which Hyper-V won't attach: copy it into a plain one
    with open(sparse, "rb") as src, open(vhdx, "wb") as dst:
        shutil.copyfileobj(src, dst, 8 << 20)
    sparse.unlink()
    ps(f"Resize-VHD -Path '{vhdx}' -SizeBytes {size_gb}GB")
    return vhdx


def user_data(d: Distro, pubkey: str, password: str) -> str:
    files = {**d.files, "/etc/polkit-1/rules.d/49-clai-reopen-test.rules": POLKIT_RULE}
    cfg = {
        "hostname": d.name,
        "users": [{
            "name": "tester", "gecos": "clai-reopen tester", "groups": [d.admin_group], "shell": "/bin/bash",
            "sudo": "ALL=(ALL) NOPASSWD:ALL", "lock_passwd": False, "plain_text_passwd": password,
            "ssh_authorized_keys": [pubkey],
        }],
        "ssh_pwauth": False,
        "write_files": [{"path": p, "content": c, "permissions": "0644"} for p, c in files.items()],
        "runcmd": [*d.runcmd, f"touch {READY}"],
        "power_state": {"mode": "reboot", "message": "rebooting into the desktop", "condition": True},
    }
    return "#cloud-config\n" + json.dumps(cfg, indent=2) + "\n"  # JSON is YAML


def seed(d: Distro, folder: Path) -> Path:
    pubkey, password = credentials()
    files = {
        "user-data": user_data(d, pubkey, password),
        "meta-data": f"instance-id: {d.name}-{time.strftime('%Y%m%d%H%M%S')}\nlocal-hostname: {d.name}\n",
        "network-config": 'version: 2\nethernets:\n  primary:\n    match: {name: "e*"}\n    dhcp4: true\n',
    }
    src = folder / "seed"
    src.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (src / name).write_text(text, encoding="utf-8", newline="\n")
    iso = folder / f"{d.name}-seed.iso"
    subprocess.run(["uv", "run", "--no-project", "--isolated", "--quiet", "--with", "pycdlib", "python",
                    str(HERE / "make_seed.py"), str(iso), *(str(src / n) for n in files)], check=True)
    return iso


def create(key: str) -> None:
    d = DISTROS[key]
    if ps(f"@(Get-VM -Name '{d.name}' -ErrorAction SilentlyContinue).Count") != "0":
        raise SystemExit(f"VM {d.name} already exists (Remove-VM -Name {d.name} -Force to start over)")
    folder = VM_DIR / d.name
    folder.mkdir(parents=True, exist_ok=True)
    vhdx, iso = disk(d, folder), seed(d, folder)
    ps(f"""
$vm = New-VM -Name '{d.name}' -Generation 2 -MemoryStartupBytes {d.memory_gb}GB -VHDPath '{vhdx}' -SwitchName 'Default Switch'
Set-VMMemory -VMName '{d.name}' -DynamicMemoryEnabled $false
Set-VMProcessor -VMName '{d.name}' -Count 4
Set-VMFirmware -VMName '{d.name}' -EnableSecureBoot On -SecureBootTemplate MicrosoftUEFICertificateAuthority `
  -FirstBootDevice (Get-VMHardDiskDrive -VMName '{d.name}')
Add-VMDvdDrive -VMName '{d.name}' -Path '{iso}'
Set-VMVideo -VMName '{d.name}' -HorizontalResolution 1280 -VerticalResolution 800 -ResolutionType Single
Set-VM -Name '{d.name}' -AutomaticCheckpointsEnabled $false -CheckpointType Standard
Enable-VMIntegrationService -VMName '{d.name}' -Name 'Guest Service Interface'
Start-VM -Name '{d.name}'
""")
    print(f"{d.name}: started; the desktop installs in 15-40 minutes", flush=True)


def vm_ip(name: str) -> str | None:
    out = ps(f"@((Get-VMNetworkAdapter -VMName '{name}').IPAddresses | Where-Object {{ $_ -match '^\\d+\\.\\d+\\.\\d+\\.\\d+$' }}) -join ' '")
    if out:
        return out.split()[0]
    try:
        return ps(f"(Resolve-DnsName '{name}.mshome.net' -Type A | Select-Object -First 1).IPAddress") or None
    except RuntimeError:
        return None


def ssh(ip: str, cmd: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", "-i", str(KEY), "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={KNOWN_HOSTS}",
                           "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR",
                           f"tester@{ip}", cmd], capture_output=True, text=True, timeout=timeout)


def wait(key: str, minutes: float = 60) -> str:
    """Until cloud-init is done, the VM rebooted into the desktop and tester is signed in there."""
    d = DISTROS[key]
    end = time.time() + minutes * 60
    last = ""
    while time.time() < end:
        ip = vm_ip(d.name)
        if ip:
            try:
                r = ssh(ip, f"test -f {READY} && cloud-init status 2>/dev/null | grep -q done && "
                            "loginctl list-sessions --no-legend | grep -w tester | grep -q seat0 && echo ready")
                state = r.stdout.strip() or (r.stderr.strip().splitlines() or ["(no answer)"])[-1]
                if state == "ready":
                    info = OUT / d.name / "vm.json"
                    info.write_text(json.dumps({"name": d.name, "ip": ip, "key": str(KEY), "user": "tester"}),
                                    encoding="utf-8")
                    print(f"{d.name}: ready at {ip}", flush=True)
                    return ip
                if state != last:
                    print(f"{d.name}: {ip}: {state[:150]}", flush=True)
                    last = state
            except subprocess.TimeoutExpired:
                pass
        time.sleep(20)
    raise SystemExit(f"{d.name}: not ready after {minutes} min; look at its console (vmconnect localhost {d.name})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["create", "wait"])
    ap.add_argument("distros", nargs="+", choices=sorted(DISTROS))
    ap.add_argument("--minutes", type=float, default=60)
    args = ap.parse_args()
    for key in args.distros:
        if args.action == "create":
            create(key)
        else:
            wait(key, args.minutes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
