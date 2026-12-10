"""Plugin entry: resolve Java import names. See _java.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common  # noqa: E402
import _java  # noqa: E402

_common.run_resolve(_java.resolve_specs)
