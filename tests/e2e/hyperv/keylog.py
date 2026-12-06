"""A window that writes every key it receives to ~/keylog.txt: which keysym the VM's virtual keyboard sends.

    python3 keylog.py        (in the desktop session; click into it, then send keys from the host)
"""

import tkinter as tk
from pathlib import Path

out = Path.home() / "keylog.txt"
out.write_text("")
root = tk.Tk()
root.title("keylog")
root.geometry("400x200+50+50")
tk.Label(root, text="keylog: click here, then type").pack(expand=True)


def log(e: tk.Event) -> None:
    with out.open("a") as f:
        f.write(f"{e.keysym} state={e.state:#x} keycode={e.keycode}\n")


root.bind_all("<Key>", log)
root.mainloop()
