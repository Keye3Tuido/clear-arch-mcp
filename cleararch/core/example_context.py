"""Bounded reading context for an exact inline API hit. No code is evaluated."""
import re


_OPEN = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*([\w+.-]*)[ \t]*")
_TERMINAL = {"console", "shell", "sh", "bash", "zsh", "powershell", "ps1", "text", "plaintext", "output"}


def _fence(lines, start, end):
    if end <= start + 1 or not (opening := _OPEN.fullmatch(lines[start - 1])):
        return None
    marker = opening[1]
    closing = lines[end - 1].rstrip()
    if not re.fullmatch(r" {0,3}" + marker[0] + "{" + str(len(marker)) + ",}", closing):
        return None
    return opening[2].lower()


def _mentions_api(lines, names):
    for name in names:
        # A documented empty call can be illustrated with concrete arguments.
        term = re.escape(name[:-1] if name.endswith("()") else name)
        prefix = "" if name.startswith(".") else r"(?<![\w-])"
        suffix = "" if name.endswith("()") else r"(?![\w-])"
        pattern = re.compile(prefix + term + suffix)
        if any(pattern.search(line) for line in lines):
            return True
    return False


def _caption(body, spans):
    """Allow a brief label plus links, but never cross another explanatory paragraph."""
    if not spans or len(spans) > 8 or any(len(span) != 4 for span in spans):
        return False
    prefix = body[:spans[0][0]].strip()
    if prefix and not re.fullmatch(r"[\w -]{1,32}[:：]", prefix):
        return False
    for i, span in enumerate(spans):
        gap = body[span[1]:spans[i + 1][0] if i + 1 < len(spans) else None]
        if gap.strip(" \t,，、。.;；"):
            return False
    return True


def linked(lines, units, targets):
    """A single source link labels the immediately following example."""
    for index, (start, unit) in enumerate(units):
        if (start not in targets or unit["type"] != "paragraph" or unit["end"] != start
                or len(unit.get("prose_spans") or ()) != 1
                or not _caption(lines[start - 1], unit["prose_spans"])):
            continue
        if context := _following(lines, units, index, None):
            yield start, (targets[start], context), "linked_example"


def following(lines, units, index, names):
    if names:
        return _following(lines, units, index, names)


def _following(lines, units, index, names):
    """Require one adjacent closed example. A terminal transcript may follow it."""
    _, unit = units[index]
    if unit["type"] != "paragraph":
        return None
    previous = unit["end"]
    result = {}
    for start, other in units[index + 1:index + 4]:
        end = other["end"]
        if (other["section"] != unit["section"] or start - previous not in (1, 2)
                or start == previous + 2 and lines[previous].strip()
                or end - unit["end"] > 48):
            break
        previous = end
        if names and other["type"] == "paragraph" and not result and start == end:
            if not _caption(lines[start - 1], other.get("prose_spans")):
                break
            result["caption_line"] = start
            continue
        if other["type"] != "literal" or (language := _fence(lines, start, end)) is None:
            break
        if "line" in result:
            if language in _TERMINAL:
                result.update(example_end=result["end"], transcript_line=start, end=end)
            break
        if names and not _mentions_api(lines[start:end - 1], names):
            break
        result.update(line=start, end=end)
    return result if "line" in result else None
