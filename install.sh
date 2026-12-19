#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
dest="$HOME/.local/share/heychat"
python=/usr/bin/python3
for tool in pw-record pw-play pw-dump wpctl systemctl; do
    command -v "$tool" >/dev/null || { echo "Missing $tool. See README.md for packages." >&2; exit 1; }
done
"$python" - <<'PY'
import gi, cairo, ctypes, sys
assert sys.version_info >= (3,10), "Python 3.10 or later required"
for name, version in [('Gtk','3.0'),('Secret','1'),('PangoCairo','1.0')]:
    gi.require_version(name, version)
ctypes.CDLL("libespeak-ng.so.1")
PY
"$python" fetch_models.py
mkdir -p "$dest/heychat"
install -m644 heychat/*.py "$dest/heychat"
install -m644 heychat.png requirements.txt ggml-base.en-q5_1.bin "$dest"
install -m755 heychat.sh "$dest"
for folder in listening kokoro vosk-model; do
    mkdir -p "$dest/$folder"
    cp -R "$folder/." "$dest/$folder/"
done
"$python" -m venv --system-site-packages "$dest/.venv"
"$dest/.venv/bin/python" -m pip install --disable-pip-version-check -r requirements.txt
if ! "$python" -c 'import gi; gi.require_foreign("cairo")' 2>/dev/null; then
    mkdir -p "$dest/.venv/deps"
    (cd "$dest/.venv/deps"; apt-get download python3-gi-cairo
     dpkg-deb -x "$(ls -t python3-gi-cairo_*.deb | head -1)" .)
fi
"$dest/heychat.sh" --install-launcher
if [[ -f "$HOME/.config/autostart/heychat.desktop" ]]; then
    "$dest/heychat.sh" --install-autostart
fi
# Only add the new extension on first install. Preserve the user's other toggles.
if command -v gnome-shell >/dev/null && [[ -f window-extension/metadata.json ]]; then
    uuid=heychat-windows@local
    ext="${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions/$uuid"
    new=0
    [[ -f "$ext/metadata.json" ]] || new=1
    mkdir -p "$ext"
    install -m644 window-extension/{metadata.json,extension.js} "$ext/"
    "$python" - "$uuid" "$new" <<'PYEXT'
import sys
from gi.repository import Gio
uuid = sys.argv[1]
source = Gio.SettingsSchemaSource.get_default()
if source and source.lookup("org.gnome.shell", True):
    s = Gio.Settings.new("org.gnome.shell")
    enabled = s.get_strv("enabled-extensions")
    if sys.argv[2] == "1" and uuid not in enabled and uuid not in s.get_strv("disabled-extensions"):
        if s.is_writable("enabled-extensions"):
            s.set_strv("enabled-extensions", enabled + [uuid])
            Gio.Settings.sync()
    print("Window extension installed. GNOME may require a new login.")
PYEXT
fi
if [[ ${1:-} != --voice-only ]]; then
    ./privacy/install.sh
fi
echo "Installed. Open Hey Chat from the application menu."
