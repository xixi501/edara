"""Bibliography entries come from source metadata, never from author prose."""
from __future__ import annotations

import hashlib
from urllib.parse import quote

from ..domain.contracts import FrameworkError
from ..domain.reporting import ReportContent, ReportSnapshot
from ..storage.blobs import canonical


def escape_tex(value: str) -> str:
    replacements = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "_": r"\_",
                    "#": r"\#", "$": r"\$", "{": r"\{", "}": r"\}",
                    "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(replacements.get(char, char) for char in str(value))


def collect_citations(snapshot: ReportSnapshot, content: ReportContent) -> tuple[list[dict], dict[str, str]]:
    basis = {item.key: item for item in snapshot.basis}
    used = {key for claim in content.claims for key in claim.basis_keys}
    if not used <= basis.keys():
        raise FrameworkError("report_reference", "A claim cites an absent frozen basis")
    entries, links = {}, {}
    for key in sorted(used):
        item = basis[key]
        source = item.data.get("source")
        if source is None:
            if item.kind == "span":
                raise FrameworkError("report_citation", "A source passage lacks its frozen metadata")
            continue
        if not isinstance(source, dict) or not all(isinstance(source.get(k), str) and source[k].strip()
                                                   for k in ("source_id", "title")):
            raise FrameworkError("report_citation", "Source identity and title are required")
        authors = source.get("authors")
        if not isinstance(authors, (list, tuple)) or not all(isinstance(a, str) and a.strip() for a in authors):
            raise FrameworkError("report_citation", "Source authors must be explicit metadata")
        metadata = {name: source.get(name) for name in
                    ("source_id", "title", "authors", "doi", "arxiv_id", "version", "year", "journal")}
        metadata["authors"] = list(authors)
        for name in ("doi", "arxiv_id", "version", "journal"):
            if metadata[name] is not None and not isinstance(metadata[name], str):
                raise FrameworkError("report_citation", "Bibliographic fields have invalid types")
        if metadata["year"] is not None and (isinstance(metadata["year"], bool)
                                              or not isinstance(metadata["year"], (str, int))):
            raise FrameworkError("report_citation", "Source year has an invalid type")
        identity = (source["source_id"], source.get("version"))
        citation_key = "source" + hashlib.sha256(canonical(identity)).hexdigest()[:16]
        if citation_key in entries and entries[citation_key]["metadata"] != metadata:
            raise FrameworkError("report_citation", "One frozen source identity has conflicting metadata")
        entries[citation_key] = {"key": citation_key, "metadata": metadata}
        links[key] = citation_key
    return [entries[key] for key in sorted(entries)], links


def bibliography(entries: list[dict]) -> str:
    records = []
    for entry in entries:
        source = entry["metadata"]
        fields = [("title", source["title"])]
        if source["authors"]:
            fields.append(("author", " and ".join(source["authors"])))
        for name in ("year", "journal", "doi"):
            if source[name] is not None:
                fields.append((name, source[name]))
        if source["arxiv_id"]:
            fields.extend((("archivePrefix", "arXiv"), ("eprint", source["arxiv_id"])))
        if source["version"]:
            fields.append(("note", "Source version: " + source["version"]))
        body = ",\n".join("  " + name + "={" + escape_tex(value) + "}" for name, value in fields)
        locator = citation_url(source)
        if locator:
            # The URI is generated with an allowed scheme and encoded metadata;
            # authors cannot supply executable TeX here. plain.bst prints this.
            body += ",\n  howpublished={\\url{" + locator + "}}"
        records.append("@misc{" + entry["key"] + ",\n" + body + "\n}")
    return "\n\n".join(records) + ("\n" if records else "% No literature citations.\n")


def citation_url(source: dict) -> str | None:
    if source["doi"]:
        return "https://doi.org/" + quote(source["doi"], safe="/():")
    if source["arxiv_id"]:
        return "https://arxiv.org/abs/" + quote(source["arxiv_id"], safe="/.")
    return None
