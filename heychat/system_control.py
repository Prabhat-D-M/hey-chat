"""Allowlisted user-session controls. No shell, discovery, pairing or credentials."""
from pathlib import Path
import re
import shutil

from gi.repository import Gio, GLib

from .actions import choices, tool
from .realtime import Cancelled


# The pair of values describes "on" and "off" from the user's perspective.
INTERFACE = "org.gnome.desktop.interface"
PREFS = {
    "dark_mode": (INTERFACE, "color-scheme", "prefer-dark", "default"),
    "do_not_disturb": ("org.gnome.desktop.notifications", "show-banners", False, True),
    "night_light": ("org.gnome.settings-daemon.plugins.color", "night-light-enabled", True, False),
    "animations": (INTERFACE, "enable-animations", True, False),
    "battery_percentage": (INTERFACE, "show-battery-percentage", True, False),
    "clock_seconds": (INTERFACE, "clock-show-seconds", True, False),
    "24_hour_clock": (INTERFACE, "clock-format", "24h", "12h"),
}
PANELS = {
    "appearance": "background", "about": "about", "accessibility": "universal-access",
    "applications": "applications", "bluetooth": "bluetooth", "date and time": "datetime",
    "display": "display", "keyboard": "keyboard", "mouse": "mouse", "network": "network",
    "notifications": "notifications", "power": "power", "printers": "printers",
    "sound": "sound", "system": "system", "wifi": "wifi", "multitasking": "multitasking",
    "ubuntu desktop": "ubuntu", "search": "search",
}
TOPICS = ("overview", "cpu", "gpu", "temperatures", "memory", "storage", "uptime", "network")
PROFILES = ("power-saver", "balanced", "performance")
TOOLS = [
    tool("desktop_setting", "Read or set an explicit desktop preference. Wi-Fi and Bluetooth "
         "control the radios only. Night Light keeps its schedule. Do Not Disturb mutes normal "
         "notification banners. Use get for status questions.",
         setting=choices(["wifi", "bluetooth", *PREFS]), action=choices(["get", "on", "off"])),
    tool("open_settings", "Open a specific GNOME Settings panel without changing anything.",
         panel=choices(PANELS)),
    tool("bluetooth_device", "Check, connect or disconnect one already paired Bluetooth device. "
         "Use its exact spoken name or headphones, speaker, mouse or keyboard. Never pair.",
         action=choices(["get", "connect", "disconnect"]), device={"type": "string"}),
    tool("power_profile", "Read or switch the laptop power profile.",
         action=choices(["get", *PROFILES])),
    tool("system_status", "Read local system diagnostics. CPU and GPU include usage and temperature "
         "where available. Network reports cached internet connectivity.", topic=choices(TOPICS)),
]
_NAMES = {spec["name"]: spec["parameters"]["properties"] for spec in TOOLS}

NM = "org.freedesktop.NetworkManager"
BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
RFKILL = "org.gnome.SettingsDaemon.Rfkill"
POWER = "org.freedesktop.UPower.PowerProfiles"
PROPERTIES = "org.freedesktop.DBus.Properties"


def _check(cancelled):
    if cancelled.is_set():
        raise Cancelled()


def _approve(review, cancelled, prompt):
    _check(cancelled)
    if review is None or review(prompt) is False:
        raise Cancelled()
    _check(cancelled)


def _call(service, method, args=None, *, path=None, interface=None, timeout=2000):
    kind = Gio.BusType.SESSION if service.startswith("org.gnome.") else Gio.BusType.SYSTEM
    bus = Gio.bus_get_sync(kind, None)
    path = path or "/" + service.replace(".", "/")
    return bus.call_sync(service, path, interface or service, method, args, None,
                         Gio.DBusCallFlags.NO_AUTO_START, timeout, None).unpack()


def _read(service, interface=None, path=None):
    return _call(service, "GetAll", GLib.Variant("(s)", (interface or service,)),
                 path=path, interface=PROPERTIES)[0]


def _write(service, prop, value, cancelled, *, interface=None, path=None):
    variant = GLib.Variant("b" if type(value) is bool else "s", value)
    args = GLib.Variant("(ssv)", (interface or service, prop, variant))
    _check(cancelled)
    _call(service, "Set", args, path=path, interface=PROPERTIES)


def _verified(test, cancelled):
    for _ in range(16):
        _check(cancelled)
        if test():
            return True
        if cancelled.wait(.125):
            raise Cancelled()
    return False


def _wifi(action, review, cancelled):
    radio = _read(NM)
    if not radio.get("RadioFlags", 1) & 1:
        return "No Wi-Fi adapter was detected."
    if not radio.get("WirelessHardwareEnabled"):
        return "Wi-Fi is blocked by a hardware switch."
    if not radio.get("NetworkingEnabled"):
        return "Networking is disabled in the system settings."
    enabled = radio["WirelessEnabled"]
    if action == "get" or enabled == (action == "on"):
        if not enabled:
            return "Wi-Fi is off."
        # Report actual association separately from the radio state. Never read SSIDs.
        for path in radio.get("Devices", []):
            device = _read(NM, NM + ".Device", path)
            if device.get("DeviceType") == 2 and device.get("State") == 100:
                return "Wi-Fi is on and connected."
        return "Wi-Fi is on. No active Wi-Fi connection was detected."
    permissions = _call(NM, "GetPermissions")[0]
    if permissions.get(NM + ".enable-disable-wifi") != "yes":
        return "Wi-Fi changes aren't available to this account."
    warning = "This may disconnect the internet." if enabled else "Saved networks may reconnect."
    _approve(review, cancelled, f"Turn {action} Wi-Fi? {warning}")
    _write(NM, "WirelessEnabled", action == "on", cancelled)
    if not _verified(lambda: _read(NM)["WirelessEnabled"] == (action == "on"), cancelled):
        return "I couldn't verify the Wi-Fi change."
    return f"Wi-Fi is {action}."


def _bluez():
    return _call(BLUEZ, "GetManagedObjects", path="/",
                 interface="org.freedesktop.DBus.ObjectManager")[0]


def _bluetooth(action, review, cancelled):
    graph = _bluez()
    adapters = [path for path, interfaces in graph.items() if ADAPTER in interfaces]
    if len(adapters) != 1:
        return "I need a single Bluetooth adapter. Check Bluetooth Settings."
    path = adapters[0]
    enabled = graph[path][ADAPTER]["Powered"]
    if action == "get" or enabled == (action == "on"):
        if not enabled:
            return "Bluetooth is off."
        paired = [d[DEVICE] for d in graph.values() if d.get(DEVICE, {}).get("Paired")]
        count = sum(bool(d.get("Connected")) for d in paired)
        if not paired:
            return "Bluetooth is on. I found no paired devices."
        if len(paired) == 1:
            return f"Bluetooth is on. The paired device is {'connected' if count else 'disconnected'}."
        return f"Bluetooth is on with {count} connected out of {len(paired)} paired devices."
    try:
        rfkill = _read(RFKILL)
    except GLib.Error:
        rfkill = {}  # A non-GNOME session can still use BlueZ directly.
    if rfkill.get("BluetoothHardwareAirplaneMode"):
        return "Bluetooth is blocked by a hardware switch."
    warning = "Audio and input devices may disconnect." if enabled else "Paired devices may reconnect."
    _approve(review, cancelled, f"Turn {action} Bluetooth? {warning}")
    desired = action == "on"
    # Mirror GNOME's Bluetooth switch. Never touch the global airplane-mode flag.
    if rfkill.get("BluetoothHasAirplaneMode") and rfkill["BluetoothAirplaneMode"] == desired:
        _write(RFKILL, "BluetoothAirplaneMode", not desired, cancelled)
        if not _verified(lambda: _read(RFKILL)["BluetoothAirplaneMode"] != desired, cancelled):
            return "I couldn't verify the Bluetooth radio switch."
    def powered():
        return _read(BLUEZ, ADAPTER, path)["Powered"] == desired

    if not powered():
        _write(BLUEZ, "Powered", desired, cancelled, interface=ADAPTER, path=path)
    if not _verified(powered, cancelled):
        return "I couldn't verify the Bluetooth change."
    return f"Bluetooth is {action}."


KINDS = {"headphones": ("audio-headphones", "audio-headset"), "mouse": ("input-mouse",),
         "keyboard": ("input-keyboard",), "speaker": ("audio-card", "audio-speakers")}
DEVICE_ALIASES = {"headset": "headphones", "earbuds": "headphones", "earphones": "headphones",
                  "speakers": "speaker"}


def _device(action, device, review, cancelled):
    # Treat the paired-device alias as untrusted data. Keep it local to the review.
    def key(name):
        return "".join(c for c in name.casefold() if c.isalnum())
    query = key(device)
    category = DEVICE_ALIASES.get(query, query)
    matches = []
    for path, interfaces in _bluez().items():
        info = interfaces.get(DEVICE, {})
        alias = info.get("Alias") or info.get("Name", "")
        if not info.get("Paired") or not query or not alias:
            continue
        if key(alias) == query or info.get("Icon") in KINDS.get(category, ()):
            matches.append((path, alias, info))
    if not matches:
        return "I couldn't find that paired device. Check Bluetooth Settings."
    if len(matches) > 1:
        return "More than one paired device matches. Please use the exact name."
    path, alias, info = matches[0]
    connected = info["Connected"]
    if action == "get" or connected == (action == "connect"):
        return "That device is connected." if connected else "That device is disconnected."
    if (not info.get("Trusted") or info.get("Blocked") or
            not re.fullmatch(r"[\w .()'’+\-]{1,64}", alias) or "confirmaction" in key(alias)):
        return "Please manage that device in Bluetooth Settings."
    _approve(review, cancelled, f"{action.title()} Bluetooth device “{alias}”?")
    current = _read(BLUEZ, DEVICE, path)
    if any(info.get(k) != current.get(k) for k in ("Alias", "Name", "Paired", "Trusted", "Blocked", "Connected")):
        return "The device changed during approval. Please try again."
    _check(cancelled)
    _call(BLUEZ, action.title(), path=path, interface=DEVICE, timeout=8000)
    if not _verified(lambda: _read(BLUEZ, DEVICE, path)["Connected"] == (action == "connect"), cancelled):
        return "I couldn't verify the Bluetooth connection."
    return "Bluetooth device connected." if action == "connect" else "Bluetooth device disconnected."


def _profile(action, review, cancelled):
    service = POWER
    try:
        props = _read(service)
    except GLib.Error as exc:
        # Older versions of power-profiles-daemon provide only the original bus name.
        if Gio.DBusError.get_remote_error(exc) not in (
            "org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner"
        ):
            raise
        service = "net.hadess.PowerProfiles"
        props = _read(service)
    active = props["ActiveProfile"]
    if action == "get" or action == active:
        return f"Power profile is {active}." if active in PROFILES else "Unknown power profile."
    if not any(p.get("Profile") == action for p in props["Profiles"]):
        return "This laptop doesn't offer that power profile."
    _approve(review, cancelled, f"Switch the power profile to {action}?")
    _write(service, "ActiveProfile", action, cancelled)
    if not _verified(lambda: _read(service)["ActiveProfile"] == action, cancelled):
        return "I couldn't verify the new power profile."
    return f"Power profile is {action}."


def _preference(setting, action, review, cancelled):
    schema_id, key, on, off = PREFS[setting]
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(schema_id, True) if source else None
    if not schema or not schema.has_key(key):
        return "This desktop doesn't provide that setting."
    prefs = Gio.Settings.new_full(schema, None, None)
    enabled = prefs.get_value(key).unpack() == on
    if action != "get" and enabled != (action == "on"):
        value = GLib.Variant("b" if type(on) is bool else "s", on if action == "on" else off)
        if not prefs.is_writable(key) or not schema.get_key(key).range_check(value):
            return "This desktop preference isn't writable."
        if setting == "do_not_disturb":
            _approve(review, cancelled, f"Turn {action} Do Not Disturb?")
        _check(cancelled)
        if not prefs.set_value(key, value):
            return "The desktop declined that preference change."
        Gio.Settings.sync()
        if prefs.get_value(key).unpack() != value.unpack():
            return "I couldn't verify the new preference."
        enabled = action == "on"
    if setting == "night_light" and enabled:
        return "Night Light is enabled. Its schedule controls when it takes effect."
    label = {"animations":"Desktop animations are", "clock_seconds":"Clock seconds are",
             "24_hour_clock":"The 24-hour clock is", "battery_percentage":"The battery percentage display is",
             "dark_mode":"Dark mode is", "do_not_disturb":"Do Not Disturb is", "night_light":"Night Light is"}
    return f"{label[setting]} {'on' if enabled else 'off'}."


def _text(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _temperature(component):
    drivers = {"cpu": ("coretemp", "k10temp", "zenpower", "cpu_thermal"),
               "gpu": ("amdgpu", "nouveau", "i915", "xe", "nvidia")}
    readings = []
    for hw in Path("/sys/class/hwmon").glob("hwmon*"):
        if _text(hw / "name") not in drivers[component]:
            continue
        for sensor in hw.glob("temp*_input"):
            value = _text(sensor)
            if value.isdigit() and 0 < int(value) < 180000:
                readings.append(int(value))
    if not readings:
        return ""
    return f"The hottest {component.upper()} sensor reads {max(readings)/1000:.0f} degrees Celsius."


def _processor(component, cancelled):
    if component == "gpu":
        values = [_text(p) for p in Path("/sys/class/drm").glob("card*/device/gpu_busy_percent")]
        valid = [int(v) for v in values if v.isdigit() and int(v) <= 100]
        return f"GPU usage is {max(valid)} percent." if valid else ""

    def ticks():
        # guest times are already included in user/nice. Exclude them from the sum.
        fields = _text(Path("/proc/stat")).partition("\n")[0].split()
        if len(fields) < 6 or fields[0] != "cpu":
            return 0, 0
        return sum(map(int, fields[1:9])), int(fields[4]) + int(fields[5])

    start, idle = ticks()
    if cancelled.wait(.25):
        raise Cancelled()
    end, idle_end = ticks()
    if end <= start:
        return ""
    percent = max(0, min(100, round(100*(1 - (idle_end-idle)/(end-start)))))
    return f"CPU usage is {percent} percent."


def _status(topic, cancelled):
    if topic == "network":
        state = _read(NM).get("Connectivity")
        return "Network Manager reports " + {
            1: "no network connection.", 2: "a network sign-in page.",
            3: "limited connectivity.", 4: "internet access.",
        }.get(state, "unknown internet connectivity.")
    if topic == "uptime":
        minutes = int(float(_text(Path("/proc/uptime")).partition(" ")[0])) // 60
        return f"Uptime is {minutes//60} hours and {minutes%60} minutes."
    readings = []
    for component in ("cpu", "gpu"):
        if topic in ("overview", component):
            readings.append(_processor(component, cancelled))
        if topic in ("overview", "temperatures", component):
            readings.append(_temperature(component))
    if topic in ("overview", "memory"):
        info = dict(re.findall(r"^(MemTotal|MemAvailable):\s*(\d+)", _text(Path("/proc/meminfo")), re.M))
        if len(info) == 2:
            total = int(info["MemTotal"])/1024**2
            used = total - int(info["MemAvailable"])/1024**2
            readings.append(f"Memory usage is {used:.1f} of {total:.1f} GiB.")
    if topic in ("overview", "storage"):
        disk = shutil.disk_usage(Path.home())
        readings.append(f"{disk.free/1024**3:.1f} GiB free on the home drive.")
    return " ".join(filter(None, readings)) or "That system reading isn't available."


def perform(name, args, review, cancelled):
    """Validate here too, since offline requests and model tool calls share this path."""
    _check(cancelled)
    fields = _NAMES.get(name) if isinstance(name, str) else None
    if not fields or not isinstance(args, dict) or fields.keys() != args.keys():
        return "Unsupported system action."
    for key, value in args.items():
        if (not isinstance(value, str) or not 1 <= len(value) <= 80 or not value.isprintable() or
                ("enum" in fields[key] and value not in fields[key]["enum"])):
            return "Invalid system option."
    try:
        if name == "open_settings":
            panel = args["panel"]
            application = Gio.DesktopAppInfo.new(f"gnome-{PANELS[panel]}-panel.desktop")
            _check(cancelled)
            if not application or not application.launch([], None):
                return "That settings panel isn't available."
            return f"Opening {panel} settings."
        if name == "system_status":
            return _status(args["topic"], cancelled)
        action = args["action"]
        if name == "power_profile":
            return _profile(action, review, cancelled)
        if name == "bluetooth_device":
            return _device(action, args["device"], review, cancelled)
        setting = args["setting"]
        if setting == "wifi":
            return _wifi(action, review, cancelled)
        if setting == "bluetooth":
            return _bluetooth(action, review, cancelled)
        return _preference(setting, action, review, cancelled)
    except (GLib.Error, OSError, KeyError, ValueError):
        return "I couldn't verify that with the system. Check Settings."


SETTING_WORDS = {
    "wifi": "wifi", "bluetooth": "bluetooth", "dark mode": "dark_mode", "dark theme": "dark_mode",
    "do not disturb": "do_not_disturb", "do not disturb mode": "do_not_disturb",
    "dnd": "do_not_disturb", "night light": "night_light",
    "nightlight": "night_light", "animations": "animations", "desktop animations": "animations",
    "battery percentage": "battery_percentage", "clock seconds": "clock_seconds",
    "seconds on the clock": "clock_seconds", "24 hour clock": "24_hour_clock",
}
STATUS_WORDS = {
    "system status": "overview", "system stats": "overview", "system diagnostics": "overview",
    "cpu usage": "cpu", "cpu temperature": "cpu", "processor temperature": "cpu",
    "gpu usage": "gpu", "gpu temperature": "gpu", "graphics card temperature": "gpu",
    "cpu temp": "cpu", "gpu temp": "gpu", "laptop temperature": "temperatures", "temperatures": "temperatures",
    "temperature of my laptop": "temperatures", "computer temperature": "temperatures",
    "cpu and gpu temperatures": "temperatures", "memory usage": "memory", "ram usage": "memory",
    "disk space": "storage", "free disk space": "storage", "storage": "storage",
    "uptime": "uptime", "system uptime": "uptime", "network status": "network",
    "internet status": "network", "internet connection": "network",
}


def _setting(feature, action):
    return "desktop_setting", {"setting": feature, "action": action}


def parse(text):
    """Only whole, explicit commands. Never mistake an 'is X off?' query for a change."""
    s = " ".join(re.findall(r"[a-z0-9]+", text.lower()))
    s = re.sub(r"^(?:(?:hey chat|can you|could you|would you|please|now) )+", "", s)
    s = s.removesuffix(" please")
    s = re.sub(r"\bwi fi\b", "wifi", s)
    s = re.sub(r"\bblue tooth\b", "bluetooth", s)
    s = re.sub(r"\bd n d\b", "dnd", s)
    panel = re.fullmatch(r"(?:open|launch|show|go to) (?:my |the )?(.+?) settings", s)
    if panel:
        name = {"audio": "sound", "screen": "display", "touchpad": "mouse",
                "notification": "notifications", "displays": "display", "printer": "printers",
                "background": "appearance", "microphone": "sound", "speakers": "sound",
                "bluetooth device": "bluetooth", "theme": "appearance"}.get(panel[1], panel[1])
        if name in PANELS:
            return "open_settings", {"panel": name}
    if s in ("show my bluetooth devices", "show paired bluetooth devices", "open bluetooth devices"):
        return "open_settings", {"panel": "bluetooth"}

    mode = re.fullmatch(r"(?:switch (?:from (?:dark|light) mode )?to|use|change to|set (?:the )?theme to|enable|turn on) "
                        r"(?:the )?(dark|light)(?: mode| theme)", s)
    if not mode:
        mode = re.fullmatch(r"(?:set|change) (?:the |my )?theme to (dark|light)", s)
    if mode:
        return _setting("dark_mode", "on" if mode[1] == "dark" else "off")
    if s in ("mute notifications", "silence notifications", "unmute notifications"):
        return _setting("do_not_disturb", "off" if s.startswith("unmute") else "on")
    indicator = re.fullmatch(r"(show|hide) (?:the )?battery percentage (?:in|on|from) (?:the )?"
                             r"(?:top bar|panel|menu bar|status bar)", s)
    if indicator:
        return _setting("battery_percentage", "on" if indicator[1] == "show" else "off")
    switch = re.fullmatch(r"(?:turn|switch|set) (?:my |the )?(.+?) (?:to )?(on|off)", s)
    prefix = re.fullmatch(r"((?:turn|switch) (?:on|off)|enable|disable) (?:my |the )?(.+)", s)
    if switch and switch[1] in SETTING_WORDS:
        return _setting(SETTING_WORDS[switch[1]], switch[2])
    if prefix and prefix[2] in SETTING_WORDS:
        action = "off" if prefix[1] == "disable" or prefix[1].endswith("off") else "on"
        return _setting(SETTING_WORDS[prefix[2]], action)
    if s in ("am i connected to wifi", "is wifi connected", "is my wifi connected"):
        return _setting("wifi", "get")
    if s in ("how many bluetooth devices are connected", "how many devices are connected to bluetooth"):
        return _setting("bluetooth", "get")
    query = re.fullmatch(r"(?:is|are|check|what s|what is|tell me if) (?:my |the )?(.+?)"
                         r"(?: status| enabled| disabled| (?:turned )?(?:on|off))?", s)
    if query and query[1] in SETTING_WORDS:
        if query[1] == "battery percentage" and not s.startswith("is "):
            return None  # The battery charge query belongs to the basic command handler.
        return _setting(SETTING_WORDS[query[1]], "get")

    if s in ("what is my power profile", "what s my power profile", "check power profile",
             "what power profile am i using", "what power mode am i in"):
        return "power_profile", {"action": "get"}
    power = re.fullmatch(r"(?:switch to|use|enable|turn on|set (?:the )?power (?:mode|profile) to) "
                         r"(power saver|battery saver|balanced|performance)(?: power)?(?: mode| profile)?", s)
    if power:
        choice = "power-saver" if power[1].endswith("saver") else power[1]
        return "power_profile", {"action": choice}

    device = re.fullmatch(r"(connect|disconnect)(?: to| from)? (?:my |the )?(bluetooth )?(.+)", s)
    status = re.fullmatch(r"(?:is|are) (?:my |the )?(bluetooth )?(.+) connected", s)
    if device or status:
        action, explicit, target = device.groups() if device else ("get", *status.groups())
        if ((explicit or target in KINDS or target in DEVICE_ALIASES) and len(target) <= 64 and
                not re.search(r"\b(?:and|then|or|if|when|later)\b", target)):
            return "bluetooth_device", {"device": target, "action": action}

    words = re.sub(r"^(?:check|show(?: me)?|tell me|what is|what s|read) (?:my |the )?(?:current )?", "", s)
    topic = STATUS_WORDS.get(words)
    if not topic:
        topic = {"how much memory is being used": "memory", "how much ram am i using": "memory",
                 "how much disk space do i have": "storage", "how much storage is left": "storage",
                 "how hot is my laptop": "temperatures", "how hot is my cpu": "cpu",
                 "how hot is my gpu": "gpu", "am i online": "network",
                 "am i connected to the internet": "network"}.get(s)
    if topic:
        return "system_status", {"topic": topic}
    return None
