"""Render the same frozen claims, quantities and disclosures into every format."""
from __future__ import annotations

import html
import math
import re

from ..domain.contracts import FrameworkError
from ..domain.reporting import ReportContent, ReportSnapshot
from ..storage.blobs import canonical
from .citations import bibliography, citation_url, collect_citations, escape_tex

TOKEN = re.compile(r"\{\{quantity:([^{}\s]+)\}\}")


def _markdown(value: str) -> str:
    value = html.escape(str(value), quote=False)
    return re.sub(r"([\\`*_\[\]#|])", r"\\\1", value).replace("\r", "").replace("\n", " ")


def _quantity(basis, key):
    item = basis.get(key)
    if item is None or item.kind != "quantity":
        raise FrameworkError("report_quantity", "A numerical token must name a frozen quantity")
    value = item.data.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise FrameworkError("report_quantity", "A frozen quantity must have a finite numerical value")
    if not isinstance(item.data.get("unit"), str) or not item.data["unit"]:
        raise FrameworkError("report_quantity", "A numerical quantity requires its original unit")
    return item, str(value) if isinstance(value, int) else format(value, ".12g")


def _resolve(text, basis, allowed=None):
    def replacement(match):
        key = match.group(1)
        if allowed is not None and key not in allowed:
            raise FrameworkError("report_quantity", "A claim uses a quantity outside its declared bases")
        return _quantity(basis, key)[1]
    value = TOKEN.sub(replacement, text)
    if "{{" in value or "}}" in value:
        raise FrameworkError("report_quantity", "An unresolved or malformed report token remains")
    return value


def render_report(snapshot: ReportSnapshot, content: ReportContent) -> dict[str, bytes]:
    basis = {item.key: item for item in snapshot.basis}
    if len(basis) != len(snapshot.basis):
        raise FrameworkError("report_reference", "Frozen basis keys are duplicated")
    citations, citation_links = collect_citations(snapshot, content)
    numbering = {entry["key"]: index for index, entry in enumerate(citations, 1)}
    claims = {claim.key: claim for claim in content.claims}
    rendered = {claim.key: _resolve(claim.text, basis, claim.basis_keys) for claim in content.claims}
    chinese = content.language == "zh-CN"
    labels = ({"abstract": "摘要", "disclosures": "结果边界与开放事项", "references": "参考文献",
               "conditions": "适用条件", "uncertainty": "不确定性", "quote": "原文摘录",
               "quantity": "数值项目", "value": "数值", "unit": "单位", "target": "研究目标"}
              if chinese else
              {"abstract": "Abstract", "disclosures": "Results, limitations and open issues", "references": "References",
               "conditions": "Conditions", "uncertainty": "Uncertainty", "quote": "Source quotation",
               "quantity": "Quantity", "value": "Value", "unit": "Unit", "target": "Research target"})
    md = ["# " + _markdown(content.title), "", "## " + labels["abstract"], ""]
    tex = [r"\documentclass[11pt]{article}", r"\usepackage[a4paper,margin=22mm]{geometry}",
           r"\usepackage{fontspec,xeCJK}",
           r"\setmainfont{texgyrepagella}[Extension=.otf,UprightFont=*-regular,BoldFont=*-bold,ItalicFont=*-italic,BoldItalicFont=*-bolditalic]",
           r"\setsansfont{texgyreheros}[Extension=.otf,UprightFont=*-regular,BoldFont=*-bold,ItalicFont=*-italic,BoldItalicFont=*-bolditalic]",
           r"\setmonofont{texgyrecursor}[Extension=.otf,UprightFont=*-regular,BoldFont=*-bold,ItalicFont=*-italic,BoldItalicFont=*-bolditalic]",
           r"\setCJKmainfont{NotoSerifCJKsc-Regular.otf}[Path=fonts/,BoldFont=NotoSerifCJKsc-Bold.otf]",
           r"\setCJKsansfont{NotoSerifCJKsc-Regular.otf}[Path=fonts/,BoldFont=NotoSerifCJKsc-Bold.otf]",
           r"\setCJKmonofont{NotoSerifCJKsc-Regular.otf}[Path=fonts/,BoldFont=NotoSerifCJKsc-Bold.otf]",
           r"\usepackage{amsmath,amssymb,booktabs,longtable,array,graphicx,xurl}",
           r"\usepackage[hidelinks]{hyperref}", r"\title{" + escape_tex(content.title) + "}",
           r"\date{}"]
    if chinese:
        tex.extend([r"\renewcommand{\abstractname}{摘要}", r"\renewcommand{\refname}{参考文献}", r"\renewcommand{\tablename}{表}"])
    tex.extend([r"\begin{document}", r"\maketitle", r"\begin{abstract}"])
    locations = {key: [] for key in claims}

    def emit_claim(key, block):
        claim = claims[key]
        keys = sorted({citation_links[k] for k in claim.basis_keys if k in citation_links})
        suffix = " " + " ".join("[" + str(numbering[k]) + "]" for k in keys) if keys else ""
        md.extend([_markdown(rendered[key]) + suffix, ""])
        tex.extend([escape_tex(rendered[key]) + (r" \cite{" + ",".join(keys) + "}" if keys else "") + r"\par", ""])
        for label, values in (("conditions", claim.conditions), ("uncertainty", (claim.uncertainty,) if claim.uncertainty else ())):
            if values:
                value = "; ".join(_resolve(item, basis, claim.basis_keys) for item in values)
                md.extend([labels[label] + ": " + _markdown(value), ""])
                tex.append(r"\textit{" + escape_tex(labels[label]) + "}: " + escape_tex(value) + r"\par")
        if claim.quote:
            md.extend(["> " + _markdown(claim.quote), ""])
            tex.extend([r"\begin{quote}", escape_tex(claim.quote), r"\end{quote}"])
        locations[key].append({"block": block, "occurrence": len(locations[key]) + 1})

    for key in content.abstract_claim_keys:
        emit_claim(key, "abstract")
    tex.append(r"\end{abstract}")
    for section in content.sections:
        md.extend(["## " + _markdown(section.heading), ""])
        tex.append(r"\section{" + escape_tex(section.heading) + "}")
        for key in section.claim_keys:
            emit_claim(key, section.key)
    tables = []
    for table in content.tables:
        md.extend(["### " + _markdown(table.title), "",
                   "| " + " | ".join(labels[k] for k in ("target", "quantity", "value", "unit")) + " |",
                   "| --- | --- | ---: | --- |"])
        tex.extend([r"\begin{longtable}{p{.14\linewidth}p{.39\linewidth}rp{.19\linewidth}}",
                    r"\caption{" + escape_tex(table.title) + r"}\\",
                    r"\toprule " + " & ".join(escape_tex(labels[k]) for k in ("target", "quantity", "value", "unit")) + r"\\\midrule\endfirsthead",
                    r"\toprule " + " & ".join(escape_tex(labels[k]) for k in ("target", "quantity", "value", "unit")) + r"\\\midrule\endhead"])
        rows = []
        for key in table.quantity_keys:
            item, value = _quantity(basis, key)
            descriptor = " / ".join(str(item.data[k]) for k in ("metric", "key", "unit_id") if item.data.get(k) is not None)
            if not descriptor:
                raise FrameworkError("report_quantity", "A table quantity lacks its scientific label")
            cells = (item.target_id, descriptor, value, item.data["unit"])
            md.append("| " + " | ".join(_markdown(cell) for cell in cells) + " |")
            tex.append(" & ".join(escape_tex(cell) for cell in cells) + r"\\")
            rows.append({"basis_key": key, "value": item.data["value"], "display": value, "unit": item.data["unit"],
                         "object_id": item.object_id, "content_hash": item.content_hash, "data": item.data})
        md.append("")
        tex.extend([r"\bottomrule", r"\end{longtable}"])
        tables.append({"key": table.key, "rows": rows})
    md.extend(["## " + labels["disclosures"], ""])
    tex.append(r"\section{" + escape_tex(labels["disclosures"]) + "}")
    for disclosure in snapshot.disclosures:
        text = disclosure.kind + ": " + disclosure.text
        md.extend(["- " + _markdown(text), ""])
        tex.append(escape_tex(text) + r"\par")
    if citations:
        md.extend(["## " + labels["references"], ""])
        for entry in citations:
            source = entry["metadata"]
            text = "; ".join(str(part) for part in (", ".join(source["authors"]), source["title"], source["year"], source["journal"], source["version"]) if part)
            url = citation_url(source)
            md.append(str(numbering[entry["key"]]) + ". " + _markdown(text) + (" " + url if url else ""))
        tex.extend([r"\bibliographystyle{plain}", r"\bibliography{references}"])
    tex.append(r"\end{document}")
    manifest = {"schema_version": "edara.report-claim-evidence/v1", "run_id": snapshot.run_id,
                "snapshot_id": snapshot.snapshot_id, "source_version": snapshot.source_version,
                "number_format": "12 significant digits; original values retained",
                "claims": [{**claim.model_dump(mode="json"), "rendered_text": rendered[claim.key],
                            "locations": locations[claim.key],
                            "bindings": [{"basis_key": key, "target_id": basis[key].target_id, "object_id": basis[key].object_id,
                                          "content_hash": basis[key].content_hash, "kind": basis[key].kind,
                                          "citation_key": citation_links.get(key)} for key in claim.basis_keys]}
                           for claim in content.claims], "tables": tables, "references": citations,
                "disclosures": [item.model_dump(mode="json") for item in snapshot.disclosures]}
    return {"report.md": ("\n".join(md) + "\n").encode("utf-8"),
            "report.tex": ("\n".join(tex) + "\n").encode("utf-8"),
            "references.bib": bibliography(citations).encode("utf-8"),
            "claim-evidence.json": canonical(manifest)}
