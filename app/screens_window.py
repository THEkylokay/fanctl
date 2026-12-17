"""Per-screen brightness window (opened from the "Screens" button of the main fanctl window).

One slider per connected screen. The back-end of each screen (laptop backlight, DDC/CI, or the
software veil of the fanctl-dim GNOME extension) is picked by display.py and shown next to the
name, so it is always clear whether a slider changes the real backlight or only darkens the image.

All hardware / D-Bus calls run on worker threads; Tk is only touched from the main thread.
"""

import os
import sys
import threading
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import display  # noqa: E402

BG = "#1e1f2b"
CARD = "#2a2c3d"
FG = "#e8e9f2"
MUTED = "#9aa0b5"
ACCENT = "#5b8cff"
WARN = "#e0a030"
TROUGH = "#3a3d52"

BACKEND_TEXT = {
    "backlight": ("real backlight", FG),
    "ddc": ("real backlight (DDC/CI)", FG),
    "dim": ("software veil — backlight unchanged", WARN),
    "none": ("not controllable", WARN),
}
SEND_DELAY_MS = 250   # coalesce slider drags: DDC writes are slow (hundreds of ms)


class ScreensWindow:
    def __init__(self, root):
        self.root = root
        self.win = tk.Toplevel(root)
        self.win.title("fanctl — screens")
        self.win.configure(bg=BG)
        self.win.geometry("620x420")
        self.win.minsize(520, 200)
        self.rows = {}       # connector -> dict(screen, scale, value_lbl, status_lbl)
        self._pending = {}   # connector -> after-id
        self._busy = {}      # connector -> True while a worker is applying
        self._latest = {}    # connector -> level to apply next

        head = tk.Frame(self.win, bg=BG)
        head.pack(fill="x", padx=16, pady=(14, 4))
        tk.Label(head, text="Screens", bg=BG, fg=FG, font=("Sans", 16, "bold")).pack(side="left")
        self.refresh_btn = tk.Button(head, text="Refresh", relief="flat", bd=0, padx=10,
                                     bg=CARD, fg=FG, activebackground=ACCENT, cursor="hand2",
                                     command=self.refresh)
        self.refresh_btn.pack(side="right")
        self.status = tk.Label(self.win, text="", bg=BG, fg=MUTED, font=("Sans", 9), anchor="w")
        self.status.pack(fill="x", padx=16)
        self.body = tk.Frame(self.win, bg=BG)
        self.body.pack(fill="both", expand=True, padx=16, pady=8)
        self.refresh()

    # -- discovery -------------------------------------------------------
    def refresh(self):
        self.refresh_btn.configure(state="disabled")
        self.status.configure(text="Looking for screens (DDC probing can take a few seconds)…", fg=MUTED)

        def work():
            try:
                screens, err = display.discover(), None
            except Exception as e:  # noqa: BLE001 - shown to the user
                screens, err = [], str(e)
            self.root.after(0, self._show, screens, err)

        threading.Thread(target=work, daemon=True).start()

    def _show(self, screens, err):
        if not self.win.winfo_exists():
            return
        self.refresh_btn.configure(state="normal")
        for w in self.body.winfo_children():
            w.destroy()
        self.rows.clear()
        if err:
            self.status.configure(text="Cannot list screens: %s" % err, fg=WARN)
            return
        self.status.configure(text="%d screen(s). Sliders apply live." % len(screens), fg=MUTED)
        # leftmost first, like the physical layout
        for s in sorted(screens, key=lambda s: (s.x, s.y)):
            self._build_row(s)

    def _build_row(self, s):
        card = tk.Frame(self.body, bg=CARD)
        card.pack(fill="x", pady=4)
        top = tk.Frame(card, bg=CARD)
        top.pack(fill="x", padx=12, pady=(8, 0))
        title = s.name + ("  (primary)" if s.primary else "")
        tk.Label(top, text=title, bg=CARD, fg=FG, font=("Sans", 11, "bold")).pack(side="left")
        tk.Label(top, text="%s  %dx%d" % (s.connector, s.w, s.h), bg=CARD, fg=MUTED,
                 font=("Sans", 9)).pack(side="left", padx=10)
        text, color = BACKEND_TEXT.get(s.backend, BACKEND_TEXT["none"])
        tk.Label(card, text=text + (" — " + s.note if s.note and s.backend == "none" else ""),
                 bg=CARD, fg=color, font=("Sans", 9), anchor="w").pack(fill="x", padx=12)
        line = tk.Frame(card, bg=CARD)
        line.pack(fill="x", padx=12, pady=(2, 8))
        lo = int(display.DIM_MIN * 100) if s.backend == "dim" else 0
        scale = tk.Scale(line, from_=lo, to=100, orient="horizontal", showvalue=False, bg=CARD,
                         fg=FG, troughcolor=TROUGH, highlightthickness=0, bd=0, width=18,
                         sliderlength=26, activebackground=ACCENT,
                         state="normal" if s.backend != "none" else "disabled",
                         command=lambda v, c=s.connector: self._on_slide(c, v))
        scale.pack(side="left", fill="x", expand=True)
        value_lbl = tk.Label(line, text="—", width=5, bg=CARD, fg=ACCENT, font=("Sans", 12, "bold"))
        value_lbl.pack(side="left", padx=(8, 0))
        row = {"screen": s, "scale": scale, "value_lbl": value_lbl, "init": True}
        self.rows[s.connector] = row
        if s.level is not None:
            scale.set(int(round(s.level * 100)))
            value_lbl.configure(text="%d%%" % round(s.level * 100))
        row["init"] = False

    # -- applying ----------------------------------------------------------
    def _on_slide(self, connector, raw):
        row = self.rows.get(connector)
        if not row or row["init"]:
            return
        pct = int(float(raw))
        row["value_lbl"].configure(text="%d%%" % pct)
        self._latest[connector] = pct / 100.0
        if connector in self._pending:
            self.win.after_cancel(self._pending[connector])
        self._pending[connector] = self.win.after(SEND_DELAY_MS, self._flush, connector)

    def _flush(self, connector):
        self._pending.pop(connector, None)
        if self._busy.get(connector):
            # a write is still running: retry shortly, only the newest value is kept
            self._pending[connector] = self.win.after(SEND_DELAY_MS, self._flush, connector)
            return
        row = self.rows.get(connector)
        if not row:
            return
        level = self._latest[connector]
        self._busy[connector] = True

        def work():
            try:
                display.set_level(row["screen"], level)
                err = None
            except Exception as e:  # noqa: BLE001 - shown to the user
                err = str(e)
            self.root.after(0, self._applied, connector, err)

        threading.Thread(target=work, daemon=True).start()

    def _applied(self, connector, err):
        self._busy[connector] = False
        if not self.win.winfo_exists():
            return
        if err:
            self.status.configure(text="%s: %s" % (connector, err), fg=WARN)
        else:
            self.status.configure(text="%d screen(s). Sliders apply live." % len(self.rows), fg=MUTED)
