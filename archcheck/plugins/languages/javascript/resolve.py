"""Plugin entry: resolve import specifiers. See _jsfamily.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common  # noqa: E402
import _jsfamily  # noqa: E402

_common.run_resolve(_jsfamily.resolve_specs)
