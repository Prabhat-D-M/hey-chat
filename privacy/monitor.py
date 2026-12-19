"""Capture indicators for Linux. Observes metadata only. Does not open capture devices."""
from collections import Counter
import ctypes
import glob
import json
import logging
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import threading

ROOT = Path(__file__).resolve().parent
if (ROOT / "typelib").exists():
    os.environ.setdefault("GI_TYPELIB_PATH", str(ROOT / "typelib"))
import gi
from gi.repository import GLib
if __name__ == "__main__" or __name__ == "<run_path>":
    gi.require_version("Gtk", "3.0")
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import Gtk, AyatanaAppIndicator3 as Indicator

MIC, CAM = "microphone", "camera"
OPEN, CLOSE_WRITE, CLOSE_READ, OVERFLOW = 32, 8, 16, 16384
EVENT = struct.Struct("iIII")


def device(path):
    if re.fullmatch(r"/dev/(?:video\d+|v4l-subdev\d+)", path):
        return CAM
    if re.fullmatch(r"/dev/snd/pcmC\d+D\d+c", path):
        return MIC


def existing():
    """Pick up descriptors already held at service startup, including browsers."""
    counts = Counter()
    for pid in os.listdir("/proc"):
        if not pid.isdecimal():
            continue
        folder = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(folder)
        except OSError:
            continue
        for fd in fds:
            try:
                path = os.readlink(f"{folder}/{fd}")
            except OSError:
                continue
            if device(path):
                counts[path] += 1
    return counts


def alsa_running():
    for filename in glob.iglob("/proc/asound/card*/pcm*c/sub*/status"):
        try:
            if "state: RUNNING" in Path(filename).read_text():
                return True
        except OSError:
            pass
    return False


class Graph:
    def __init__(self):
        self.nodes = {}

    def update(self, changes):
        for obj in changes:
            ident = obj["id"]
            info = obj.get("info")
            if not info:
                self.nodes.pop(ident, None)
                continue
            if obj.get("type") != "PipeWire:Interface:Node" and ident not in self.nodes:
                continue
            state, props = self.nodes.setdefault(ident, ("", {}))
            props.update(info.get("props") or {})
            self.nodes[ident] = info.get("state", state), props
        active = set()
        for state, props in self.nodes.values():
            if state != "running":
                continue
            kind = props.get("media.class", "")
            if kind in ("Audio/Source", "Audio/Source/Virtual"):
                active.add(MIC)
            if kind in ("Video/Source", "Video/Source/Virtual") and (
                    props.get("media.role") not in ("Screen", "ScreenCapture") and
                    "gnome-shell" not in props.get("node.name", "")):
                active.add(CAM)
        return active


def follow_pipewire(on_update):
    # pw-dump -m emits one pretty-printed top-level JSON array per change.
    while True:
        graph = Graph()
        try:
            with subprocess.Popen(["pw-dump", "--monitor", "--no-colors"], stdout=subprocess.PIPE,
                                  text=True, errors="replace") as proc:
                try:
                    lines = []
                    for line in proc.stdout:
                        lines.append(line)
                        if line.startswith("]"):
                            active = graph.update(json.loads("".join(lines)))
                            GLib.idle_add(on_update, active)
                            lines.clear()
                finally:
                    proc.terminate()
        except (ValueError, OSError, KeyError, TypeError):
            logging.warning("Could not read the PipeWire graph, retrying")
        GLib.idle_add(on_update, set())
        threading.Event().wait(2)


class Panel:
    def __init__(self, kind):
        self.active = False
        self.label = kind.capitalize() + " in use"
        name = "heychat-" + kind
        self.icon = Indicator.Indicator.new_with_path(
            name, name, Indicator.IndicatorCategory.HARDWARE, str(ROOT))
        self.icon.set_title(self.label)
        self.icon.set_icon_full(name, self.label)
        self.menu = Gtk.Menu()
        info = Gtk.MenuItem(label=self.label)
        info.set_sensitive(False)
        self.menu.append(info)
        self.menu.show_all()
        self.icon.set_menu(self.menu)
        self.icon.set_status(Indicator.IndicatorStatus.PASSIVE)

    def set(self, active):
        if active != self.active:
            self.active = active
            self.icon.set_status(Indicator.IndicatorStatus.ACTIVE if active
                                 else Indicator.IndicatorStatus.PASSIVE)


class Monitor:
    def __init__(self):
        self.panels = {kind: Panel(kind) for kind in (MIC, CAM)}
        self.pw = set()
        self.alsa = False
        self.counts = Counter()
        self.watches = {}
        self.lib = ctypes.CDLL(None, use_errno=True)
        self.fd = self.lib.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify unavailable")
        self.watch()
        self.held = existing()
        GLib.io_add_watch(self.fd, GLib.PRIORITY_DEFAULT, GLib.IO_IN, self.events)
        self.poll()
        GLib.timeout_add(350, self.poll)
        GLib.timeout_add_seconds(5, self.watch)
        threading.Thread(target=follow_pipewire, args=(self.graph,), daemon=True).start()

    def watch(self):
        for directory in ("/dev", "/dev/snd"):
            if directory in self.watches.values():
                continue
            wd = self.lib.inotify_add_watch(self.fd, directory.encode(), OPEN | CLOSE_READ | CLOSE_WRITE)
            if wd >= 0:
                self.watches[wd] = directory
            elif os.path.isdir(directory):
                logging.error("Cannot watch %s", directory)
        return True

    def events(self, *_):
        data = os.read(self.fd, 65536)
        pos = 0
        closed = set()
        while pos < len(data):
            wd, mask, _, size = EVENT.unpack_from(data, pos)
            pos += EVENT.size
            name = data[pos:pos+size].split(b"\0", 1)[0].decode(errors="replace")
            pos += size
            if mask & OVERFLOW:
                self.counts.clear()
                self.held = existing()
                continue
            if mask & 0x8000:  # IN_IGNORED when the directory disappears
                self.watches.pop(wd, None)
                continue
            path = self.watches.get(wd, "") + "/" + name
            if not device(path):
                continue
            if mask & OPEN:
                self.counts[path] += 1
            else:
                self.counts[path] = max(0, self.counts[path] - 1)
                closed.add(path)
            self.render()
        # Linux can coalesce identical open events. Check for a second client
        # still holding the device when the first one closes.
        if closed:
            self.held = existing()
            self.render()
        return True

    def graph(self, active):
        self.pw = active
        self.render()

    def poll(self):
        self.alsa = alsa_running()
        self.render()
        return True

    def render(self):
        active = self.pw | {device(path) for path, count in (self.counts | self.held).items() if count}
        if self.alsa:
            active.add(MIC)
        for kind, panel in self.panels.items():
            panel.set(kind in active)


if __name__ == "__main__":
    GLib.set_application_name("Capture indicators")
    monitor = Monitor()
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    Gtk.main()
