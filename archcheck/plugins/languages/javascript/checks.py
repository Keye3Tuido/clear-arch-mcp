"""Plugin entry: JS/TS specific rules (CLS-02). See _jsfamily.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common  # noqa: E402
import _jsfamily  # noqa: E402

req = _common.read_request()
_common.emit(_jsfamily.checks(Path(req["root"]).resolve(), req.get("files") or [], req))
