"""Darwin Core term names: canonical ``prefix:local`` form and resolution.

The Tests declare their input terms in the prefixed form (``dwc:eventDate``,
``dcterms:license``, ``dc:type``). Data arrives with headers in any of three
forms: the prefixed form, the full IRI, or the bare local name. A
:class:`TermResolver` maps all three to the prefixed form.
"""

from collections.abc import Iterable

NAMESPACES = {
    "dwc": "http://rs.tdwg.org/dwc/terms/",
    "dwciri": "http://rs.tdwg.org/dwc/iri/",
    "dcterms": "http://purl.org/dc/terms/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "bdqval": "https://rs.tdwg.org/bdqval/terms/",
    "bdq": "https://rs.tdwg.org/bdqval/terms/",
    "oa": "http://www.w3.org/ns/oa#",
}
_BY_NAMESPACE = {iri: prefix for prefix, iri in NAMESPACES.items() if prefix != "bdq"}


class TermResolver:
    """Resolve column names to canonical terms.

    ``known`` is the set of canonical terms expected in data, normally those
    the selected Tests declare. A bare local name resolves to the known term
    with that local name (``type`` to ``dc:type``, ``license`` to
    ``dcterms:license``), preferring ``dwc:`` when several have it, and to
    ``dwc:{name}`` when none does.
    """

    def __init__(self, known: Iterable[str] = ()) -> None:
        self.known = frozenset(known)
        self._by_local: dict[str, str] = {}
        for term in sorted(self.known, key=lambda t: (not t.startswith("dwc:"), t)):
            self._by_local.setdefault(term.split(":", 1)[-1], term)

    def resolve(self, name: str) -> str:
        text = name.strip()
        if text in self.known:
            return text
        for namespace, prefix in _BY_NAMESPACE.items():
            if text.startswith(namespace):
                return f"{prefix}:{text[len(namespace) :]}"
        if "://" in text:  # the IRI of a term from another vocabulary stays as written
            return text
        head, colon, local = text.partition(":")
        if colon and head in NAMESPACES and not local.startswith("//"):
            return text
        return self._by_local.get(text, f"dwc:{text}")
