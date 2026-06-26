#!/usr/bin/env python3
import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path

SCRIPT = "python3"
ARGS = [
    "-u",
    str(Path(__file__).with_name("w3g_mmd_live.py")),
    "TempReplay.w3g",
    "--overlay-output",
]

BEGIN = "===W3G_SNAPSHOT_BEGIN==="
END = "===W3G_SNAPSHOT_END==="

q = queue.Queue()

_drag = {"x": 0, "y": 0}

def _start_drag(event):
    _drag["x"] = event.x
    _drag["y"] = event.y

def _drag_window(event):
    x = root.winfo_pointerx() - _drag["x"]
    y = root.winfo_pointery() - _drag["y"]
    root.geometry(f"+{x}+{y}")



def reader():
    proc = subprocess.Popen(
        [SCRIPT, *ARGS],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    for line in proc.stdout:
        q.put(line.rstrip("\n"))


def set_text(content: str):
    label.config(text=content)


def pump():
    global collecting, snapshot_lines

    while not q.empty():
        line = q.get_nowait()

        if line == BEGIN:
            collecting = True
            snapshot_lines = []
            continue

        if line == END:
            collecting = False
            set_text("\n".join(snapshot_lines))
            continue

        if collecting:
            snapshot_lines.append(line)
            continue

        # Optional: show startup/errors before first snapshot.
        if not line.startswith("following:") and not line.startswith("parsing blocks"):
            set_text(line)

    root.after(100, pump)


root = tk.Tk()
root.overrideredirect(True)
# root.title("W3G Live")
root.attributes("-topmost", True)
root.configure(bg="black")
root.wm_attributes("-transparent", True)
root.geometry("240x160+40+40")

# after root geometry and attributes are set
label = tk.Label(
    root,
    font=("Menlo", 12),
    bg="black",
    fg="white",
    justify=tk.LEFT,
    anchor="nw"
)
label.pack(fill="both", expand=True)
_drag = {"x": 0, "y": 0}
label.bind("<ButtonPress-1>", _start_drag)
label.bind("<B1-Motion>", _drag_window)

def _start_drag(event):
    _drag["x"] = event.x
    _drag["y"] = event.y

def _drag_window(event):
    x = root.winfo_pointerx() - _drag["x"]
    y = root.winfo_pointery() - _drag["y"]
    root.geometry(f"+{x}+{y}")

label.bind("<ButtonPress-1>", _start_drag)
label.bind("<B1-Motion>", _drag_window)
# text.configure(state="disabled")




collecting = False
snapshot_lines = []

threading.Thread(target=reader, daemon=True).start()
pump()

root.mainloop()
