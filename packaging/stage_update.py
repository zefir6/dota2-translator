"""For tests: put a package in place as if the updater had just downloaded it. Args: program folder, package."""
import hashlib
import json
import shutil
import sys
from pathlib import Path

root, package = Path(sys.argv[1]), Path(sys.argv[2])
folder = root / "dota-translator-update"
folder.mkdir()
shutil.copy(package, folder)
digest = "sha256:" + hashlib.sha256(package.read_bytes()).hexdigest()
(folder / "ready.json").write_text(json.dumps({"version": "99.0.0", "digest": digest}))
(root / "LICENSE").write_text("old")
