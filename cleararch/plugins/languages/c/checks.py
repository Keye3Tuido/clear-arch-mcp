"""Plugin entry: C-family specific rules (EMB-03, CLS-02). See _cfamily.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _cfamily  # noqa: E402
import _common  # noqa: E402

req = _common.read_request()
root = Path(req["root"]).resolve()
_common.emit(_cfamily.checks(root, req.get("files") or [], req))
