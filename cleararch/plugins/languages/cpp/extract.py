"""Plugin entry: C-family includes, types and abstract-type detection. See _cfamily.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _cfamily  # noqa: E402
import _common  # noqa: E402

_common.run_plugin(_cfamily.extract)
