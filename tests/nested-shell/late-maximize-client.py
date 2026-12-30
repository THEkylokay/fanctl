import gi, os, sys, time
gi.require_version('Gtk','4.0')
from gi.repository import Gtk, GLib
t0=time.time()
def log(m): print("%5.1fs %s"%(time.time()-t0,m), flush=True)
class A(Gtk.Application):
    def __init__(s): super().__init__(application_id="late.max.test")
    def do_activate(s):
        w=Gtk.ApplicationWindow(application=s); w.set_default_size(900,700); w.present(); s.w=w
        w.connect("notify::maximized", lambda *a: log("maximized=%s"%w.is_maximized()))
        if not os.environ.get("NOMAX"): GLib.timeout_add(2500, lambda: (log("app maximizes itself"), w.maximize(), False)[2])
        GLib.timeout_add(7000, lambda: (log("size %dx%d maximized=%s"%(w.get_width(),w.get_height(),w.is_maximized())), False)[1])
        GLib.timeout_add(9000, lambda: (s.quit(), False)[1])
A().run()
