#!/usr/bin/env python3
"""Fake user inside the nested shell (Mutter RemoteDesktop): args = mode. 'kbmove' = Alt+F7 then arrows (keyboard move); 'drag' = grab the title bar of the test window
and move it by (+200,+150); 'key' = press a key in the focused window; 'none' = nothing."""
import sys, time
import gi
from gi.repository import Gio, GLib
mode = sys.argv[1]
delay = float(sys.argv[2]) if len(sys.argv) > 2 else 1.5
time.sleep(delay)
if mode == "none":
    sys.exit(0)
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
def call(path, iface, method, params=None, sig=None):
    return bus.call_sync("org.gnome.Mutter.RemoteDesktop", path, iface, method, params, None, Gio.DBusCallFlags.NONE, 5000, None)
r = call("/org/gnome/Mutter/RemoteDesktop", "org.gnome.Mutter.RemoteDesktop", "CreateSession")
sess = r.unpack()[0]
call(sess, "org.gnome.Mutter.RemoteDesktop.Session", "Start")
S = "org.gnome.Mutter.RemoteDesktop.Session"
def motion(dx, dy): call(sess, S, "NotifyPointerMotionRelative", GLib.Variant("(dd)", (float(dx), float(dy))))
def button(code, down): call(sess, S, "NotifyPointerButton", GLib.Variant("(ib)", (code, down)))
def key(sym): 
    call(sess, S, "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, True))); call(sess, S, "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, False)))
def keydown(sym, down): call(sess, S, "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, down)))
if mode == "kbmove":
    # Alt+F7 = GNOME "move window" with the keyboard, then arrows, then Enter: a real window grab by a user
    keydown(0xffe9, True); keydown(0xffc4, True); keydown(0xffc4, False); keydown(0xffe9, False)
    time.sleep(0.4)
    for _ in range(25): key(0xff53); time.sleep(0.02)      # Right
    for _ in range(18): key(0xff54); time.sleep(0.02)      # Down
    key(0xff0d)                                            # Enter
elif mode == "key":
    key(0x61)
elif mode == "drag":
    motion(-3000, -3000)                       # to the top-left corner (0,0)
    motion(350, 135)                           # window rule is at (100,120) 500x400: title bar around (350,135)
    time.sleep(0.3)
    button(272, True); time.sleep(0.2)
    for _ in range(10): motion(20, 15); time.sleep(0.05)
    time.sleep(0.2); button(272, False)
print("injected", mode, flush=True)
time.sleep(1)
