"""Plugin entry: resolve include specifiers. See _cfamily.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _cfamily  # noqa: E402
import _common  # noqa: E402

_common.run_resolve(_cfamily.resolve)
