"""Compare local test entry points with contributor instructions, without running them."""
import hashlib
from pathlib import Path
import re

from . import ports


_COMPOSE = re.compile(r"(?:docker-)?compose(?:[.-]tests?)?\.ya?ml")
_GUIDE = re.compile(r"(?:(?:docs?|guide)/(?:community/)?)?(contributing|development|testing|project-management)\.md", re.I)
_TEST = re.compile(r"(?:running (?:the )?|local |database )?tests?|testing|测试|运行测试", re.I)
_DEV = re.compile(r"developing|development|local development|development setup|开发|开发环境", re.I)
_UP = re.compile(r"(?:\$\s+)?docker(?:-|\s+)compose\s+up(?:\s|$)")
_INSTALL = re.compile(r"(?:\$\s+)?(?:(?:python3?\s+-m|uv)\s+)?pip3?\s+install\s+(?:-r|--requirement)"
                      r"(?:\s+|=)(?:\./)?requirements\.txt(?:\s+#.*)?$")


def _guide(root, page, facts, limits):
    digest = next((f["detail"]["hash"] for f in facts if f["kind"] == "doc.file"), None)
    raw = ports.storage().source(root, Path(page), 65536)
    if not raw or hashlib.sha256(raw).hexdigest() != digest:
        limits.add("test_setup_unverified")
        return
    lines = raw.decode("utf-8-sig").splitlines()
    if any(f["detail"]["end"] > len(lines) for f in facts if f["kind"] == "doc.unit"):
        limits.add("test_setup_unverified")
        return
    excluded = {f["detail"]["section"] for f in facts if f["kind"] == "doc.unit"
                and f["detail"].get("section_role") == "history"}
    for f in facts:
        d, line = f["detail"], f["line"]
        if f["kind"] != "doc.unit" or d["section"] in excluded:
            continue
        if d["type"] == "heading":
            yield line, "heading", d["title"]
        elif d["type"] in ("literal", "paragraph"):
            if d["type"] == "literal" and lines[line - 1].strip().startswith(("```", "~~~")):
                language = lines[line - 1].strip().lstrip("`~").strip().casefold()
                if language not in {"", "bash", "sh", "console", "shell", "shell-session", "zsh"}:
                    continue
            for n in range(line, d["end"] + 1):
                if len(lines[n - 1]) <= 512:
                    yield n, d["type"], lines[n - 1].strip()


def reviews(root, base, dirty, facts, public, limits):
    if not base or base.startswith("-"):
        return
    compose = sorted(p for p in dirty if _COMPOSE.fullmatch(p))
    removed = {"requirements.txt", "pyproject.toml"} <= dirty
    if not compose and not removed:
        return
    guides = {f["file"]: [] for f in facts if f["kind"] == "doc.file"
              and _GUIDE.fullmatch(f["file"]) and public(f["file"])}
    if not guides:
        return
    for f in facts:
        page = f["file"]
        if page in guides:
            guides[page].append(f)
    paths = set(compose) | ({"requirements.txt"} if removed else set())
    try:
        prior = ports.vcs().run(root, "--literal-pathspecs", "ls-tree", "-z", "--name-only",
                                base, "--", *sorted(paths)).split("\0")
    except (ports.VcsError, OSError):
        limits.add("test_setup_unverified")
        return
    inventory = set(ports.inventory(root))
    present = paths.intersection(inventory)
    removed = removed and "requirements.txt" in prior and "requirements.txt" not in present and "pyproject.toml" in inventory
    services = [p for p in compose if p not in prior and p in present]
    fixture = next((p for p in ("tests/conftest.py", "test/conftest.py", "test/setup.js", "test/setup.ts",
                                "tests/setup.js", "tests/setup.ts") if p in dirty and p in inventory), None)
    if not (fixture and len(services) == 1):
        services = []
    if not removed and not services:
        return
    if len(guides) > 4:
        limits.add("test_setup_unverified")
        return
    headings, documented = [], set()
    directory = removed and "tox.ini" in dirty and "tox.ini" in inventory and any(
        p.startswith("requirements/") and p.endswith(".txt") and p not in inventory for p in dirty)
    count = 0
    for page in sorted(guides):
        for line, kind, text in _guide(root, page, guides[page], limits):
            if count >= 16:
                limits.add("test_setup_unverified")
                return
            if kind == "heading":
                if _TEST.fullmatch(text) or _DEV.fullmatch(text):
                    headings.append((0 if _TEST.fullmatch(text) else 1, page, line))
            elif kind == "literal":
                if _UP.match(text):
                    documented.add(page)
                if removed and _INSTALL.fullmatch(text):
                    count += 1
                    yield dict(action="review_test_setup", file=page, line=line, target="pyproject.toml",
                               setup_change="removed_requirements")
            elif directory and "`tox.ini`" in text and "`requirements`" in text:
                count += 1
                yield dict(action="review_test_setup", file=page, line=line, target="tox.ini",
                           setup_change="requirements_directory")
    if services and headings and "test_setup_unverified" not in limits:
        best = min(h[0] for h in headings)
        choices = [(page, line) for rank, page, line in headings if rank == best]
        if len(choices) == 1 and choices[0][0] not in documented:
            page, line = choices[0]
            yield dict(action="review_test_setup", file=page, line=line, target=services[0],
                       setup_change="new_services", test_file=fixture)
