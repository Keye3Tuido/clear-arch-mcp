"""Static Shell script references. Never source scripts or evaluate expansions."""
import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common as C  # noqa: E402

SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
PREFIXES = {"then", "if", "elif", "else", "while", "until", "do", "!", "{", "exec", "command", "env"}
ASSIGN = re.compile(r"[a-zA-Z_]\w*=")
DIRNAME = re.compile(r'\$\(dirname[ \t]+(?:--[ \t]+)?"?(?:\$0|\$\{BASH_SOURCE(?:\[0\])?\})"?\)')
ANCHOR = "\x01"
# Keep quoted separators inside their word. Match continuations before newlines.
TOKEN = re.compile(r"""(?P<space>[ \t]+|\\\n)|(?P<comment>\#[^\n]*)|(?P<arithmetic>\(\(.*?\)\))|(?P<sep>[\n;&|()])
    |(?P<redirect><<<|<<-?|>>?|<)
    |(?P<word>(?:[^\\\s'"`;&|()<>]+|'[^']*'|"(?:\\.|[^"\\])*"|`[^`]*`|\\.)+)""", re.X | re.S)


def anchored(text):
    # Mask only known dirname forms before tokenizing nested quotes.
    text = DIRNAME.sub(ANCHOR, text)
    return re.sub(r'\$\(cd[ \t]+(?:--[ \t]+)?"?\x01"?[ \t]*&&[ \t]*pwd(?: -P)?\)', ANCHOR, text)


def operand(raw):
    """Decode one static word identically for preflight and extraction."""
    if not raw or any(c in raw for c in "$`*?~[{}"):
        return None
    # Single quotes or an escaped dollar make dirname literal, not an anchor.
    if ANCHOR in raw and not raw.startswith((ANCHOR + "/", '"' + ANCHOR + "/", '"' + ANCHOR + '"/')):
        return None
    try:
        words = shlex.split(raw)
    except ValueError:
        return None
    # Preflight also accepts an already decoded path containing spaces.
    return words[0] if len(words) == 1 else raw


def commands(text, note):
    """Yield simple commands with their original line numbers, omitting here-doc bodies."""
    text = anchored(text)
    pos = 0
    line = 1
    words = []
    documents = []
    redirect = None
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if not match:
            note(line, "unsupported or unclosed shell quoting; remaining commands not checked")
            return
        token = match[0]
        start = line
        pos = match.end()
        line += token.count("\n")
        if match.lastgroup == "word":
            if redirect:
                if redirect in ("<<", "<<-"):
                    try:
                        delimiter, = shlex.split(token)
                    except ValueError:
                        note(start, "unsupported here-document delimiter; remaining commands not checked")
                        return
                    documents.append((delimiter, redirect == "<<-"))
                redirect = None
            else:
                if not words:
                    first = start
                words.append(token.replace("\\\n", ""))
        elif match.lastgroup == "redirect":
            redirect = token
        elif match.lastgroup == "sep":
            if words:
                yield first, words
                words = []
            redirect = None
            if token == "\n":
                for delimiter, tabs in documents:
                    while pos < len(text):
                        end = text.find("\n", pos)
                        body = text[pos:end if end >= 0 else len(text)]
                        pos = end + 1 if end >= 0 else len(text)
                        line += 1
                        if (body.lstrip("\t") if tabs else body) == delimiter:
                            break
                    else:
                        note(start, "unterminated here-document")
                documents.clear()
    if words:
        yield first, words


def reference(words):
    """Only interpret a path in command position or as a script operand."""
    i = 0
    while i < len(words) and (words[i] in PREFIXES or ASSIGN.match(words[i])):
        i += 1
    if i == len(words):
        return None
    cmd = words[i]
    args = iter(words[i + 1:])
    if cmd in (".", "source"):
        arg = next(args, None)
        return "source", next(args, None) if arg == "--" else arg
    if "/" in cmd and cmd.rstrip("'\"").endswith((".sh", ".bash", ".zsh")):
        return "execute", cmd
    if cmd.rsplit("/", 1)[-1] in SHELLS:
        for arg in args:
            if arg == "--":
                return "execute", next(args, None)
            if not arg.startswith("-"):
                return "execute", arg
            if arg in ("-o", "-O", "--rcfile", "--init-file"):
                next(args, None)
            elif not arg.startswith("--") and ("c" in arg or "s" in arg):
                return "execute", None
        return None
    return None


def targets(root, src, path):
    """Check both common working directories. Do not select between distinct hits."""
    parent = (root / src).parent
    if path.startswith(ANCHOR + "/"):
        bases = [parent]
        path = path[2:]
    else:
        bases = [root, parent]
    hits = set()
    for base in bases:
        try:
            candidate = (base / path).resolve()
            if not candidate.is_relative_to(root):
                continue
            hit = C.rel(root, candidate)
        except (ValueError, OSError, RuntimeError):
            continue
        if hit:
            hits.add(hit)
    return sorted(hits)


def resolve(root, src, specs):
    out = []
    for spec in specs:
        if not spec:
            continue
        path = operand(anchored(spec.strip()))
        if not path:
            out.append({"spec": spec, "unresolved": "dynamic shell target; provide the concrete file path"})
            continue
        hits = targets(root, src, path)
        if len(hits) > 1:
            out.append({"spec": spec, "ambiguous": hits})
        elif hits:
            out.append({"spec": spec, "file": hits[0]})
        elif path.startswith(ANCHOR):
            out.append({"spec": spec, "unresolved": "script-relative shell target not found"})
    return out


def extract(root, files, _request):
    notes = []
    out = {"files": files, "deps": [], "external": [], "notes": notes}
    for src in files:
        def note(line, message):
            notes.append({"file": src, "line": line, "message": message})

        text = C.read_text(root / src, notes=notes)
        for line, words in commands(text, note):
            ref = reference(words)
            if not ref:
                continue
            kind, raw = ref
            path = operand(raw)
            if not path:
                note(line, "dynamic shell target or inline command; dependency not checked")
                continue
            hits = targets(root, src, path)
            if len(hits) == 1:
                out["deps"].append({"from": src, "to": hits[0], "line": line, "kind": kind})
            elif hits:
                note(line, "ambiguous shell target: " + ", ".join(hits))
            else:
                name = path.replace(ANCHOR, ".")
                out["external"].append({"from": src, "name": name, "line": line})
                if "/" in name:
                    note(line, f"shell target {name} not resolved inside the project")
    return out


if __name__ == "__main__":
    if sys.argv[1:] == ["resolve"]:
        C.run_resolve(resolve)
    else:
        C.run_plugin(extract)
