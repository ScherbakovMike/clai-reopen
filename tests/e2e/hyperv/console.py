"""A Hyper-V VM's screen, keyboard and mouse, from the host: what a person at its console sees and does.

    python console.py shot clai-fedora45 out/x.png
    python console.py type clai-fedora45 "clai-reopen"
    python console.py key clai-fedora45 SUPER            (or ENTER, ctrl+ENTER, alt+F4, TAB, ...)
    python console.py click clai-fedora45 640 400 [right]

The input is the VM's virtual keyboard and mouse, so it works the same under X11 and Wayland. Needs
Windows PowerShell 5.1 (its CIM reaches Hyper-V's WMI here) and membership in "Hyper-V Administrators".
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

# Windows virtual-key codes (Msvm_Keyboard takes these)
KEYS = {
    "ENTER": 0x0D, "TAB": 0x09, "ESC": 0x1B, "SPACE": 0x20, "BACKSPACE": 0x08, "DELETE": 0x2E,
    "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "HOME": 0x24, "END": 0x23,
    "CTRL": 0x11, "SHIFT": 0x10, "ALT": 0x12, "SUPER": 0x5B,
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    **{c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
}

_PS = r"""
param([string]$Name, [string]$Action, [string]$A1, [string]$A2, [string]$A3)
$ErrorActionPreference = 'Stop'
$ns = 'root\virtualization\v2'
$vm = Get-CimInstance -Namespace $ns -ClassName Msvm_ComputerSystem -Filter "ElementName='$Name'"
if (-not $vm) { throw "no VM $Name" }
switch ($Action) {
  'shot' {
    $vssd = Get-CimAssociatedInstance -InputObject $vm -ResultClassName Msvm_VirtualSystemSettingData |
      Where-Object { $_.VirtualSystemType -eq 'Microsoft:Hyper-V:System:Realized' }
    $head = Get-CimAssociatedInstance -InputObject $vm -ResultClassName Msvm_VideoHead | Select-Object -First 1
    $w = [int]$head.CurrentHorizontalResolution; $h = [int]$head.CurrentVerticalResolution
    if ($w -le 0) { $w = 1024; $h = 768 }
    $svc = Get-CimInstance -Namespace $ns -ClassName Msvm_VirtualSystemManagementService
    $r = Invoke-CimMethod -InputObject $svc -MethodName GetVirtualSystemThumbnailImage `
      -Arguments @{ TargetSystem = $vssd; WidthPixels = [uint16]$w; HeightPixels = [uint16]$h }
    Add-Type -AssemblyName System.Drawing
    $bmp = New-Object System.Drawing.Bitmap($w, $h, [System.Drawing.Imaging.PixelFormat]::Format16bppRgb565)
    $data = $bmp.LockBits((New-Object System.Drawing.Rectangle(0, 0, $w, $h)), 'WriteOnly', $bmp.PixelFormat)
    for ($y = 0; $y -lt $h; $y++) {
      [Runtime.InteropServices.Marshal]::Copy($r.ImageData, $y * $w * 2, [IntPtr]($data.Scan0.ToInt64() + $y * $data.Stride), $w * 2)
    }
    $bmp.UnlockBits($data)
    $bmp.Save($A1, [System.Drawing.Imaging.ImageFormat]::Png)
    "$w x $h"
  }
  'type' {
    $kb = Get-CimAssociatedInstance -InputObject $vm -ResultClassName Msvm_Keyboard
    $null = Invoke-CimMethod -InputObject $kb -MethodName TypeText -Arguments @{ AsciiText = $A1 }
  }
  'key' {
    $kb = Get-CimAssociatedInstance -InputObject $vm -ResultClassName Msvm_Keyboard
    $codes = @($A1 -split ',' | ForEach-Object { [uint32]$_ })
    $mods = @(); if ($codes.Count -gt 1) { $mods = $codes[0..($codes.Count - 2)] }
    foreach ($m in $mods) { $null = Invoke-CimMethod -InputObject $kb -MethodName PressKey -Arguments @{ KeyCode = $m } }
    $null = Invoke-CimMethod -InputObject $kb -MethodName TypeKey -Arguments @{ KeyCode = $codes[-1] }
    [array]::Reverse($mods)
    foreach ($m in $mods) { $null = Invoke-CimMethod -InputObject $kb -MethodName ReleaseKey -Arguments @{ KeyCode = $m } }
  }
  'click' {
    $mouse = Get-CimAssociatedInstance -InputObject $vm -ResultClassName Msvm_SyntheticMouse
    $null = Invoke-CimMethod -InputObject $mouse -MethodName SetAbsolutePosition -Arguments @{ HorizontalPosition = [int]$A1; VerticalPosition = [int]$A2 }
    Start-Sleep -Milliseconds 150
    $null = Invoke-CimMethod -InputObject $mouse -MethodName ClickButton -Arguments @{ ButtonIndex = [uint32]$A3 }
  }
  'move' {
    $mouse = Get-CimAssociatedInstance -InputObject $vm -ResultClassName Msvm_SyntheticMouse
    $null = Invoke-CimMethod -InputObject $mouse -MethodName SetAbsolutePosition -Arguments @{ HorizontalPosition = [int]$A1; VerticalPosition = [int]$A2 }
  }
}
"""

_SCRIPT = Path(__file__).resolve().parent / "out" / "console.ps1"


def _run(name: str, action: str, *args: str) -> str:
    _SCRIPT.parent.mkdir(parents=True, exist_ok=True)
    if not _SCRIPT.exists() or _SCRIPT.read_text(encoding="utf-8") != _PS:
        _SCRIPT.write_text(_PS, encoding="utf-8")
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                        str(_SCRIPT), name, action, *args], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"console {action} on {name}: {r.stderr.strip()[-800:]}")
    return r.stdout.strip()


def shot(name: str, path: Path | str) -> Path:
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    _run(name, "shot", str(path))
    return path


_CHARS = {" ": (0x20, False), "-": (0xBD, False), "_": (0xBD, True), ".": (0xBE, False), "/": (0xBF, False),
          ":": (0xBA, True), "=": (0xBB, False)}


def type_text(name: str, text: str) -> None:
    """One key at a time: Msvm_Keyboard.TypeText garbles text in these Linux guests ("clai-reopen" came out
    as "x")."""
    for ch in text:
        if ch.isalpha():
            code, shift = ord(ch.upper()), ch.isupper()
        elif ch.isdigit():
            code, shift = ord(ch), False
        else:
            code, shift = _CHARS[ch]
        _run(name, "key", f"{KEYS['SHIFT']},{code}" if shift else str(code))


def key(name: str, combo: str) -> None:
    """ "ENTER", "ctrl+ENTER", "alt+F4", "SUPER" ..."""
    codes = [KEYS[k.upper()] for k in combo.split("+")]
    _run(name, "key", ",".join(str(c) for c in codes))


def click(name: str, x: int, y: int, button: str = "left") -> None:
    _run(name, "click", str(x), str(y), {"left": "1", "right": "2", "middle": "3"}[button])


def move(name: str, x: int, y: int) -> None:
    _run(name, "move", str(x), str(y))


def main() -> int:
    action, name, *rest = sys.argv[1:]
    if action == "shot":
        print(shot(name, rest[0]))
    elif action == "type":
        type_text(name, rest[0])
    elif action == "key":
        key(name, rest[0])
    elif action == "click":
        click(name, int(rest[0]), int(rest[1]), *(rest[2:3] or ["left"]))
    elif action == "move":
        move(name, int(rest[0]), int(rest[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
