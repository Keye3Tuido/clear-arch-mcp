"""Toy language-specific rule: `ifdef` lines outside the outermost layers report EMB-03."""
import json
import sys
from pathlib import Path

req = json.load(sys.stdin)
root = Path(req["root"])
files = req["files"] if req["files"] is not None else [p.relative_to(root).as_posix() for p in sorted(root.rglob("*.toy"))]
out = []
for f in files:
    path = root / f
    if not path.is_file() or "/core/" not in "/" + f:
        continue
    for no, line in enumerate(path.read_text().splitlines(), 1):
        if line.startswith("ifdef "):
            out.append({"rule": "EMB-03", "file": f, "line": no, "subject": line.split()[1],
                        "message": f"platform macro {line.split()[1]} in inner code", "fix": "Move it to the platform layer."})
print(json.dumps(out))
