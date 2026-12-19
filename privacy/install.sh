#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
dest="$HOME/.local/share/heychat-privacy"
units="$HOME/.config/systemd/user"
mkdir -p "$dest" "$units"
install -m644 monitor.py heychat-*.svg "$dest"
if ! /usr/bin/python3 -c 'import gi; gi.require_version("AyatanaAppIndicator3", "0.1")' 2>/dev/null; then
    temp="$(mktemp -d)"
    (cd "$temp" && apt-get download gir1.2-ayatanaappindicator3-0.1 &&
        dpkg-deb -x gir1.2-ayatanaappindicator3*.deb .)
    mkdir -p "$dest/typelib"
    install -m644 "$temp"/usr/lib/*/girepository-1.0/AyatanaAppIndicator3*.typelib "$dest/typelib"
    rm -rf -- "$temp"
fi
/usr/bin/python3 -c 'import runpy,sys; runpy.run_path(sys.argv[1])' "$dest/monitor.py"
install -m644 heychat-privacy.service "$units"
systemctl --user daemon-reload
systemctl --user enable heychat-privacy.service
systemctl --user restart heychat-privacy.service
