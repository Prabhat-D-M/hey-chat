"""Only these desktop operations can be requested by speech or by the model."""
from datetime import datetime
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode

from gi.repository import Gio, GLib

APPS = {
    "calculator": "org.gnome.Calculator.desktop",
    "files": "org.gnome.Nautilus.desktop",
    "settings": "org.gnome.Settings.desktop",
    "text editor": "org.gnome.TextEditor.desktop",
    "system monitor": "org.gnome.SystemMonitor.desktop",
    "clocks": "org.gnome.clocks.desktop",
    "visual studio code": "com.microsoft.VSCode.desktop",
    "firefox": "firefox_firefox.desktop",
    "brave": "brave-browser.desktop",
    "vlc": "vlc.desktop",
    "browser": None,
}
ALIASES = {"vs code": "visual studio code", "v s code": "visual studio code",
           "v l c": "vlc", "file manager": "files", "file": "files", "clock": "clocks",
           "web browser": "browser", "code": "visual studio code",
           "brave browser": "brave", "editor": "text editor"}
FOLDERS = ["Downloads", "Documents", "Desktop", "Music", "Pictures", "Videos"]


SITES = {
    "youtube": "www.youtube.com", "youtube music": "music.youtube.com",
    "google": "www.google.com", "gmail": "mail.google.com", "google drive": "drive.google.com",
    "maps": "maps.google.com", "google maps": "maps.google.com", "github": "github.com",
    "reddit": "www.reddit.com", "netflix": "www.netflix.com", "spotify": "open.spotify.com",
    "wikipedia": "www.wikipedia.org", "chatgpt": "chatgpt.com", "claude": "claude.ai",
    "linkedin": "www.linkedin.com", "calendar": "calendar.google.com",
}
BROWSERS = ["default", "brave", "firefox"]


def website(site):
    site = site.lower().strip()
    host = SITES.get(site, site.removeprefix("https://").rstrip("/"))
    # Only public-looking DNS names. Never forward schemes, credentials, ports or paths.
    if (len(host) > 253 or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith((".local", ".localhost", ".internal", ".lan"))):
        return None
    return "https://" + host + "/"


def browse(url, browser, title):
    info = (Gio.AppInfo.get_default_for_uri_scheme("https") if browser == "default"
            else Gio.DesktopAppInfo.new(APPS[browser]))
    if not info or not info.launch_uris([url], None):
        return f"I couldn't open {title}."
    label = "your browser" if browser == "default" else browser.title()
    return f"Opening {title} in {label}."


def media(action):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    def call(dest, path, iface, method, args=None):
        return bus.call_sync(dest, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 1500, None).unpack()
    names = call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")[0]
    path = "/org/mpris/MediaPlayer2"
    interface = "org.mpris.MediaPlayer2.Player"
    players = []
    for name in names:
        if name.startswith("org.mpris.MediaPlayer2."):
            try:
                status = call(name, path, "org.freedesktop.DBus.Properties", "Get",
                              GLib.Variant("(ss)", (interface, "PlaybackStatus")))[0]
                players.append((status != "Playing", status != "Paused", name))
            except GLib.Error:
                continue
    if not players:
        return "No media player is available yet."
    call(min(players)[2], path, interface, action.title())
    return "Media control sent."


def brightness(percent):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    bus.call_sync("org.gnome.SettingsDaemon.Power", "/org/gnome/SettingsDaemon/Power",
                  "org.freedesktop.DBus.Properties", "Set", GLib.Variant("(ssv)",
                  ("org.gnome.SettingsDaemon.Power.Screen", "Brightness", GLib.Variant("i", percent))),
                  None, Gio.DBusCallFlags.NONE, 2000, None)
    return f"Brightness set to {percent} percent."


def tool(name, description, **props):
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": props,
                           "required": list(props), "additionalProperties": False}}


def choices(values):
    return {"type": "string", "enum": list(values)}


TOOLS = [
    tool("open_website", "Open a website directly in the requested browser. Pass a site name like "
         "youtube or a bare domain like example.org. Use default if no browser was specified.",
         site={"type": "string"}, browser=choices(BROWSERS)),
    tool("search_site", "Open requested search results in the selected browser. Use youtube "
         "for videos. Only send queries explicitly requested by the user.",
         service=choices(["youtube", "google", "github"]), query={"type":"string"}, browser=choices(BROWSERS)),
    tool("media", "Control a current media player or playing browser tab.",
         action=choices(["play", "pause", "next", "previous", "stop"])),
    tool("brightness", "Set laptop display brightness from 5 to 100 percent.",
         percent={"type":"integer", "minimum":5, "maximum":100}),
    tool("open_app", "Open an application without arguments.", app=choices(APPS)),
    tool("open_folder", "Show a home folder in Files.", folder=choices(FOLDERS)),
    tool("local_time", "Get today's date and local time."),
    tool("battery", "Read laptop battery charge."),
    tool("volume", "Read or change speaker volume. Up and down change it by 5 percent.",
         action=choices(["get", "up", "down", "mute", "unmute"])),
    tool("set_volume", "Set speaker volume from 0 to 100 percent.",
         percent={"type": "integer", "minimum": 0, "maximum": 100}),
    tool("web_search", "Open a Google search in the browser only when explicitly requested. "
         "The query goes to Google. You cannot read results.", query={"type": "string"}),
    tool("dismiss", "End the conversation if asked to go away or if you hear Bye Chat."),
]


def volume(*args):
    return subprocess.run(["wpctl", args[0], "@DEFAULT_AUDIO_SINK@", *args[1:]],
                          capture_output=True, text=True, timeout=3, check=True).stdout


def run_action(name, args):
    spec = next((t["parameters"] for t in TOOLS if t["name"] == name), None)
    if not spec or not isinstance(args, dict) or args.keys() != spec["properties"].keys():
        return "Unsupported action."
    for key, val in args.items():
        field = spec["properties"][key]
        if field["type"] == "integer":
            if type(val) is not int or not field["minimum"] <= val <= field["maximum"]:
                return "Invalid percentage."
        elif not isinstance(val, str) or ("enum" in field and val not in field["enum"]):
            return "Invalid option."

    if name == "open_website":
        url = website(args["site"])
        if not url:
            return "Please give me a website name or a domain."
        title = args["site"].strip()
        return browse(url, args["browser"], "YouTube" if title.lower() == "youtube" else title)
    if name == "search_site":
        base, param = {"youtube": ("https://www.youtube.com/results", "search_query"),
                       "google": ("https://www.google.com/search", "q"),
                       "github": ("https://github.com/search", "q")}[args["service"]]
        query = args["query"].strip()
        if not 1 <= len(query) <= 300:
            return "Please use a shorter, nonempty search."
        return browse(base+"?"+urlencode({param:query}), args["browser"], args["service"]+" results")
    if name == "media":
        return media(args["action"])
    if name == "brightness":
        return brightness(args["percent"])
    if name == "local_time":
        return datetime.now().astimezone().strftime("It's %-I:%M %p on %A, %B %-d, %Y.")
    if name == "battery":
        for path in Path("/sys/class/power_supply").glob("BAT*/capacity"):
            return f"Battery is at {int(path.read_text())} percent."
        return "I couldn't find the battery."
    if name == "open_app":
        app = args["app"]
        info = (Gio.DesktopAppInfo.new(APPS[app]) if APPS[app]
                else Gio.AppInfo.get_default_for_uri_scheme("https"))
        if not info or not info.launch([], None):
            return f"I couldn't open {app}."
        return f"Opening {app}."
    if name == "open_folder":
        path = Path.home() / args["folder"]
        if not path.is_dir() or not Gio.AppInfo.launch_default_for_uri(path.as_uri(), None):
            return "I couldn't open that folder."
        return f"Opening {path.name}."
    if name == "web_search":
        q = args["query"].strip()
        if not 1 <= len(q) <= 300:
            return "Please use a shorter, nonempty search."
        url = "https://www.google.com/search?" + urlencode({"q": q})
        if Gio.AppInfo.launch_default_for_uri(url, None):
            return "Opening the search in your browser."
        return "I couldn't open your browser."
    if name in ("volume", "set_volume"):
        action = args.get("action")
        if name == "set_volume":
            volume("set-volume", f"{args['percent']}%")
        elif action in ("up", "down"):
            volume("set-volume", "5%+" if action == "up" else "5%-", "--limit", "1")
        elif action in ("mute", "unmute"):
            volume("set-mute", "1" if action == "mute" else "0")
        status = volume("get-volume")
        if "MUTED" in status:
            return "Speakers muted."
        return f"Volume is {round(float(status.split()[1]) * 100)} percent."
    return "Dismissed."


def spoken_number(value):
    if value.isdecimal() and len(value) <= 3:
        return int(value)
    if value in ("one hundred", "hundred"):
        return 100
    small = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
             "fourteen fifteen sixteen seventeen eighteen nineteen").split()
    tens = "twenty thirty forty fifty sixty seventy eighty ninety".split()
    if value in small:
        return small.index(value)
    lead, _, rest = value.partition(" ")
    if lead in tens and (not rest or rest in small[1:10]):
        return (2+tens.index(lead))*10 + (small.index(rest) if rest else 0)


def local_command(text):
    """Parse a small offline vocabulary. Never treat dictated text as a command line."""
    words = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    words = re.sub(r"^(?:(?:hey chat|could you|can you|please) )+", "", words)
    words = words.removesuffix(" please")
    if words in {"bye chat", "by chat", "goodbye chat", "bye", "goodbye", "go to sleep"}:
        return "dismiss", {}
    if re.fullmatch(r"(?:what(?: s| is)? (?:the )?)?(?:time|date)(?: is it| today| now)?", words):
        return "local_time", {}
    if re.fullmatch(r"(?:how much |what (?:s|is) (?:my |the )?)?battery(?: level| status| percentage| do i have left| is left)?", words):
        return "battery", {}
    words = words.replace("you tube", "youtube").replace("git hub", "github")
    site = re.fullmatch(r"(?:launch|open|go to|visit) (.+?)(?: (?:on|in|using|with|and) (?:the )?(brave|firefox)(?: browser)?)?", words)
    if site and site[1] in SITES:
        return "open_website", {"site":site[1], "browser":site[2] or "default"}
    control = re.fullmatch(r"(pause|resume|play|next|previous|stop)(?: the)? (?:music|video|song|track|playback)", words)
    if control:
        return "media", {"action":"play" if control[1] == "resume" else control[1]}
    if words == "un mute":
        words = "unmute"
    if words in {"volume up", "volume down", "mute", "unmute", "volume"}:
        return "volume", {"action": "get" if words == "volume" else words.split()[-1]}
    match = re.fullmatch(r"(?:set )?(?:the )?volume (?:to )?(.+?)(?: percent)?", words)
    if match and (percent := spoken_number(match[1])) is not None:
        return "set_volume", {"percent": percent}
    match = re.match(r"(?:launch|start|open)(?: the| my)? (.+)", words)
    if match:
        target = match[1]
        target = ALIASES.get(target, target)
        if target in APPS:
            return "open_app", {"app": target}
        folder = target.removesuffix(" folder").title()
        if folder in FOLDERS:
            return "open_folder", {"folder": folder}
    return None
