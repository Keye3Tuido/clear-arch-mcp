"""Plugin entry: Java specific rules (CLS-02). See _java.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common  # noqa: E402
import _java  # noqa: E402

req = _common.read_request()
_common.emit(_java.checks(Path(req["root"]).resolve(), req.get("files") or [], req))
