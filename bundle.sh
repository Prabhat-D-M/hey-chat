#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
/usr/bin/python3 fetch_models.py
temp="$(mktemp -d)"
trap 'rm -rf -- "$temp"' EXIT
dest="$temp/HeyChat"
mkdir -p "$dest"/{heychat,privacy,tests}
cp -p README.md fetch_models.py VOSK-LICENSE.txt WHISPER-LICENSE.txt ggml-base.en-q5_1.bin heychat.png requirements.txt bundle.sh install.sh heychat.sh "$dest/"
cp -p heychat/*.py "$dest/heychat/"
cp -p privacy/{*.py,*.sh,*.service,*.svg} "$dest/privacy/"
cp -p tests/test_*.py "$dest/tests/"
(cd listening; sha256sum --check SHA256SUMS)
cp -R listening "$dest/"
cp -R kokoro "$dest/"
mkdir -p "$dest/window-extension"
cp -p window-extension/{metadata.json,extension.js} "$dest/window-extension/"
[[ ! -d vosk-model ]] || cp -R vosk-model "$dest/"
for stats in optional/system-stats@local ../system-stats/system-stats@local; do
    if [[ -d "$stats" ]]; then
        mkdir -p "$dest/optional/system-stats@local"
        cp "$stats"/{*.js,stylesheet.css,metadata.json} "$dest/optional/system-stats@local/"
        break
    fi
done
tar -C "$temp" -czf "$temp/HeyChat-Portable.tar.gz" HeyChat
mv "$temp/HeyChat-Portable.tar.gz" ../HeyChat-Portable.tar.gz
(cd ..; sha256sum HeyChat-Portable.tar.gz > HeyChat-Portable.tar.gz.sha256)
