import math
import time

import cairo
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk
from .art import WIDTH, HEIGHT, SCALE, CENTER_Y, draw


class Overlay(Gtk.Window):
    def __init__(self, dismiss):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_title("Hey Chat Voice")
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_keep_above(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.set_app_paintable(True)
        self.set_visual(self.get_screen().get_rgba_visual())
        self.set_size_request(WIDTH, HEIGHT)
        self.set_resizable(False)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.POINTER_MOTION_MASK |
                        Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.connect("draw", self.paint)
        self.connect("button-press-event", lambda w, e: dismiss())
        self.connect("motion-notify-event", self.motion)
        self.connect("leave-notify-event", self.leave)
        self.get_screen().connect("monitors-changed", lambda *_: self.position_overlay())
        self.hover = False
        self.level = 0
        self.status = None
        self.add_tick_callback(self.animate)

    def position_overlay(self):
        display = self.get_display()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        bounds = monitor.get_geometry()
        self.move(bounds.x + (bounds.width - WIDTH)//2, monitor.get_workarea().y + 2)

    def set_status(self, status):
        if status.phase == "review" and (not self.status or self.status.phase != "review"):
            self.set_size_request(WIDTH, 530)
            self.resize(WIDTH, 530)
        elif self.status and self.status.phase == "review" and status.phase != "review":
            self.set_size_request(WIDTH, HEIGHT)
            self.resize(WIDTH, HEIGHT)
        self.status = status
        if status.phase not in ("listening", "speaking", "working", "error", "review"):
            self.hide()
        elif not self.get_visible():
            self.started = time.monotonic()
            self.level = 0
            self.position_overlay()
            self.show_all()
            # Only the visible close button catches clicks. Text and waves pass through.
            region = cairo.Region(cairo.RectangleInt(WIDTH//2+round(126*SCALE)-16, CENTER_Y-16, 32, 32))
            self.input_shape_combine_region(region)

    def animate(self, widget, clock):
        self.level += (self.status.level-self.level)*.25
        self.queue_draw()
        return True

    def motion(self, widget, event):
        self.hover = True

    def leave(self, widget, event):
        self.hover = False

    def paint(self, widget, ctx):
        t = time.monotonic()-self.started
        caption = self.status.caption
        if self.status.phase == "review":
            shared = "Shared · " if self.status.shared else ""
            caption = shared + "Say “confirm action” to allow · × to cancel\n" + caption
        elif self.status.shared:
            caption = "Screen shared · " + (caption or "× to stop")
        draw(ctx, self.status.phase, t, self.level, caption, self.hover,
             1-math.exp(-16*t))
        return True
