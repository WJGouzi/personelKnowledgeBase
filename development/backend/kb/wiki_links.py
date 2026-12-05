"""Resolve explicit Markdown wiki links within a category."""

import re


LINK = re.compile(r"\[\[([^\]\n]{1,255})\]\]")


class WikiLinkIndex:
    def __init__(self, pages):
        self.by_id = {page.id: page for page in pages if page.status != "archived"}
        self.by_title = {}
        for page in self.by_id.values():
            aliases = {page.title, *[entry.get("title", "") for entry in page.history]}
            for alias in aliases:
                if alias:
                    self.by_title.setdefault((page.category_id, alias.casefold()), {})[page.id] = page

    def resolve(self, page, name):
        target = self.by_id.get(name)
        if target is not None and target.category_id != page.category_id:
            return None, "outside_category"
        if target is None:
            candidates = list(self.by_title.get((page.category_id, name.casefold()), {}).values())
            if len(candidates) != 1:
                return None, "ambiguous" if candidates else "missing"
            target = candidates[0]
        if target.id == page.id:
            return None, "self"
        return target, None


def inspect_links(pages):
    """Resolve directed links and return broken, ambiguous and self-link diagnostics."""
    index = WikiLinkIndex(pages)
    edges = set()
    issues = set()
    for page in index.by_id.values():
        for match in LINK.finditer(page.content):
            name = match.group(1).split("|", 1)[0].split("#", 1)[0].strip()
            target, reason = index.resolve(page, name)
            if target is not None:
                edges.add((page.id, target.id))
            else:
                issues.add((page.id, name, reason))
    return sorted(edges), sorted(issues)


def resolve_links(pages):
    return inspect_links(pages)[0]
