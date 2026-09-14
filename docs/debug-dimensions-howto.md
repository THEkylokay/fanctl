# Re-implementing the pixel-dimensions debug overlay

This documents the `DEBUG_DIMENSIONS` feature that existed in `app/gui.py`
during layout tuning (removed for the 3.2.2 release). If a future layout
change needs the same kind of measurement, here's how it worked and how to
bring it back quickly.

## What it did

A single-line label pinned to the bottom of the window, updated live, showing
the pixel size of the window and every card:

```
DEBUG  window=652x847  sensors=286x425  controls=326x425  curves=620x225  canvas=220x150
```

This let you resize the window by hand and watch exactly which card/canvas
was at which size in real time, instead of guessing from how things looked.

## How to bring it back

1. Add a module-level flag near the top of `gui.py`:

   ```python
   DEBUG_DIMENSIONS = True
   ```

2. In `FanctlApp._build_ui()`, after the footer label is created, add:

   ```python
   if DEBUG_DIMENSIONS:
       self.debug_lbl = tk.Label(r, text="", bg=BG, fg="#ffcc00",
                                 font=("Courier", 8), justify="left")
       self.debug_lbl.pack(pady=(0, 6))
   ```

3. Add an update method:

   ```python
   def _update_debug_dims(self):
       if not DEBUG_DIMENSIONS:
           return

       def d(w):
           return "%dx%d" % (w.winfo_width(), w.winfo_height())

       self.debug_lbl.configure(text=(
           "DEBUG  window=%s  sensors=%s  controls=%s  curves=%s  canvas=%s"
           % (d(self.root), d(self.sensors_card), d(self.controls_card),
              d(self.curves_card), d(self.curve_canvas))))
   ```

   (Adjust the card/canvas list to whatever's relevant for the layout change
   being made — e.g. add specific sub-frames.)

4. Call `self._update_debug_dims()` from three places so it stays live:
   - once at the end of `__init__`, after the first `_apply_minsize()`
   - from `_on_resize` (bound to the root's `<Configure>` event)
   - from `_tick()` (covers changes that aren't pure window resizes)

## How the real minimum size was measured (not guessed)

The actual technique for finding a card's true minimum size, used throughout
this session's layout work, doesn't need the visual overlay at all — it's a
short throwaway script, more precise than reading pixels off a screenshot:

```python
import tkinter as tk
import gui

class FakeHelper:
    def __init__(self, on_auth): self.authenticated = False
    def start(self): pass
    def send(self, *a, **k): pass
    def stop(self): pass

gui.PrivilegedHelper = FakeHelper  # skip the pkexec password prompt

root = tk.Tk()
root.withdraw()
app = gui.FanctlApp(root)
root.deiconify()
root.update_idletasks()

# Temporarily let a card size itself to its real content instead of being
# locked at its configured fixed size:
app.curves_card.grid_propagate(True)  # or pack_propagate(True)
root.update_idletasks()
print(app.curves_card.winfo_reqwidth(), app.curves_card.winfo_reqheight())
```

Run this under a real X display (`DISPLAY=:0 python3 script.py`) so fonts
actually get measured — a fully headless environment gives wrong numbers.
This is how every fixed card size in `gui.py` (sensors 230x425, controls
270x425, curves 500x175, canvas 220x120) was actually derived, not guessed.
