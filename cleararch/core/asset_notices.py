"""Review existing attribution records and new icon families without guessing ownership."""
from pathlib import Path
import re

from . import ports


_BUNDLE = re.compile(r"([\w.-]+?)(?:\.bundle)?\.min\.(?:css|js|mjs)", re.I)
_SVG = re.compile(r"""<svg(?=\s)[^>]{0,768}?\sclass=(["'])([^"']{1,160})\1""", re.I)


def _families(root, base, icons, limits):
    if len(icons) < 2 or not base or base.startswith("-"):
        return
    if len(icons) > 32 or sum(map(len, icons)) > 4096:
        limits.add("asset_notice_budget")
        return
    try:
        previous = ports.vcs().run(root, "--literal-pathspecs", "ls-tree", "-z", "--name-only",
                                   base, "--", *sorted(icons))
    except (ports.VcsError, OSError, ValueError):
        limits.add("asset_notice_unverified")
        return
    groups = {}
    for name in sorted(icons.difference(previous.split("\0"))):
        path = Path(name)
        raw = ports.storage().source(root, path, 8192)
        if not raw:
            limits.add("asset_notice_unverified")
            continue
        # Match only the opening tag. Never load XML entities or follow references.
        tag = _SVG.match(raw[:1024].decode("utf-8-sig", errors="replace").lstrip())
        if not tag:
            continue
        tokens = tag[2].split()
        prefixes = [t for t in tokens if re.fullmatch(r"[a-z][\w-]{1,31}", t)
                    and t + "-" + path.stem in tokens]
        if len(prefixes) == 1:
            groups.setdefault((path.parent, prefixes[0]), []).append(name)
    for (folder, _), names in groups.items():
        if len(names) >= 2:
            yield folder, names


def reviews(root, facts, dirty, base, visible, limits):
    candidates = [name for name in dirty if name.lower().endswith((".min.js", ".min.mjs", ".min.css", ".svg"))]
    if not candidates:
        return
    catalogs = {}
    for f in facts:
        if f["kind"] != "doc.file":
            continue
        page = Path(f["file"])
        if page.parent.name.lower() in ("licenses", "licences", "notices") and visible(f["file"]):
            by_name = catalogs.setdefault(page.parent.parent, {})
            by_name.setdefault(page.stem.casefold(), []).append(f["file"])
    if not catalogs:
        return
    bundles, icons = {}, set()
    for name in sorted(candidates):
        path = Path(name)
        if not visible(name):
            continue
        scope = next((p for p in path.parents if p in catalogs), None)
        if scope is None:
            continue
        if path.suffix.lower() == ".svg":
            icons.add(name)
        elif match := _BUNDLE.fullmatch(path.name):
            pages = catalogs[scope].get(match[1].casefold(), ())
            if len(pages) == 1:
                bundles.setdefault(pages[0], []).append(name)
    for page, names in sorted(bundles.items()):
        yield dict(file=page, line=1, action="review_asset_notice", status="candidate",
                   target=names[0], asset_count=len(names), notice_edited=page in dirty)
    for folder, names in _families(root, base, icons, limits):
        scope = next(p for p in (folder, *folder.parents) if p in catalogs)
        label = folder.name.casefold()
        related = [page for stem, pages in catalogs[scope].items()
                   if stem == label or stem.endswith("-" + label)
                   for page in pages if page in dirty]
        row = dict(file=names[0], line=1, action="review_asset_origin", status="candidate",
                   asset_count=len(names))
        if len(related) == 1:
            row["notice_candidate"] = related[0]
        yield row
