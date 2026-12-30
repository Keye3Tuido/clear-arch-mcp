"""Swift module imports, declarations and lexical metrics. No inferred type binding."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common as C  # noqa: E402

IMPORT = re.compile(r"\bimport\s+(?:(?:class|struct|enum|protocol|typealias|func|var|let)\s+)?(\w+)")
TYPE = re.compile(r"\b(class|actor|struct|enum|protocol)\s+(\w+)")


def extract(root, files, _request):
    result = {"files": [], "external": [], "symbols": [], "facts": [], "notes": []}
    for path in files:
        result["files"].append({"path": path})
        text = C.read_text(root / path, notes=result["notes"])
        code = C.strip_c_like(text, keep_strings=False)
        for match in IMPORT.finditer(code):
            result["external"].append({"from": path, "name": match[1], "line": C.line_of(code, match.start())})
        for match in TYPE.finditer(code):
            result["symbols"].append({"file": path, "name": match[2], "abstract": match[1] == "protocol",
                                      "line": C.line_of(code, match.start())})
        result["facts"].extend(C.generic_facts(path, code, C.strip_c_like(text, keep_strings=True)))
    if files:
        result["notes"].append({"file": files[0], "line": 0, "message":
                                "Swift checks cover imports and declarations, not implicit cross-file type references."})
    return result


C.run_plugin(extract)
