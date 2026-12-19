"""Hey Chat for Ubuntu."""
from pathlib import Path
import sys
import gi

# Ubuntu can package the Cairo bridge separately. Keep a local copy in our venv.
bridge = Path(sys.prefix) / "deps/usr/lib/python3/dist-packages/gi"
if bridge.is_dir():
    gi.__path__.append(str(bridge))
