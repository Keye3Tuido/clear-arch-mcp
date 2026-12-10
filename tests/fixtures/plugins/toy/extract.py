"""Toy language: each line is `use <project path>`, `lib <name>`, `class <Name>` or `abstract <Name>`."""
import json
import sys
from pathlib import Path

req = json.load(sys.stdin)
root = Path(req["root"])
files = req["files"]
out = {"api": 1, "files": [], "deps": [], "symbols": [], "external": []}
for f in files:
    path = root / f
    if not path.is_file():
        continue
    out["files"].append({"path": f})
    for no, line in enumerate(path.read_text().splitlines(), 1):
        word, _, arg = line.strip().partition(" ")
        if word == "use":
            out["deps"].append({"from": f, "to": arg, "line": no})
        elif word == "lib":
            out["external"].append({"from": f, "name": arg, "line": no})
        elif word in ("class", "abstract"):
            out["symbols"].append({"file": f, "name": arg, "abstract": word == "abstract"})
print(json.dumps(out))
