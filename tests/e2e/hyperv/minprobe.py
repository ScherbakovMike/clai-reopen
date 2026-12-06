"""What Tk sees when the window manager minimizes a window: events, `wm state`, and the EWMH state.

    python3 minprobe.py        (in the desktop session); then minimize it, e.g. xdotool windowminimize
Writes ~/minprobe.txt.
"""

import subprocess
import time
import tkinter as tk
from pathlib import Path

out = Path.home() / "minprobe.txt"
out.write_text("")
root = tk.Tk(className="minprobe")
root.title("minprobe")
root.geometry("400x200+80+80")
tk.Label(root, text="minprobe").pack(expand=True)
t0 = time.monotonic()


def log(msg: str) -> None:
    with out.open("a") as f:
        f.write(f"{time.monotonic() - t0:6.2f} {msg}\n")


def net_state() -> str:
    wid = root.wm_frame()
    r = subprocess.run(["xprop", "-id", wid, "_NET_WM_STATE", "WM_STATE"], capture_output=True, text=True)
    return " | ".join(ln.strip() for ln in r.stdout.splitlines() if ln.strip())


for ev in ("<Map>", "<Unmap>", "<Visibility>", "<FocusIn>", "<FocusOut>", "<Activate>", "<Deactivate>"):
    root.bind(ev, lambda e, ev=ev: e.widget is root and log(f"{ev} state={root.state()}"), add="+")

last = None


def poll() -> None:
    global last
    now = f"wm state={root.state()} ismapped={root.winfo_ismapped()} viewable={root.winfo_viewable()} " \
          f"{net_state()}"
    if now != last:
        log(now)
        last = now
    root.after(250, poll)


log(f"Tk {root.tk.call('info', 'patchlevel')}, frame {root.wm_frame()}")
root.after(500, poll)
root.mainloop()
