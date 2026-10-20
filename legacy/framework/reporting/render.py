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
FORMULA_VERSION = "edara.report-paired-squared-loss/v1"
LOSSES = {"mse": r"\ell_{igj}=(\widehat{\theta}_{igj}-\theta_i)^2",
          "brier": r"\ell_{igj}=(p_{igj}-y_i)^2,\quad y_i\in\{0,1\}"}
PAIRED_FORMULAS = (r"\overline{L}_{ig}=\frac{1}{|J_i|}\sum_{j\in J_i}\ell_{igj}",
                   r"\Delta_i=\overline{L}_{i,b}-\overline{L}_{i,c}",
                   r"\widehat{\Delta}=\frac{1}{n}\sum_{i=1}^{n}\Delta_i")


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


def _formulas(basis, content):
    used = {key for claim in content.claims for key in claim.basis_keys}
    used.update(key for table in content.tables for key in table.quantity_keys)
    groups = {}
    for key in sorted(used):
        item = basis.get(key)
        if item is None or item.kind != "quantity":
            continue
        data = item.data
        if (data.get("metric") not in LOSSES or data.get("direction") != "lower"
                or data.get("aggregation") != "mean_loss_within_unit"
                or not all(isinstance(data.get(field), str) and data[field]
                           for field in ("analysis_id", "analysis_spec_id"))):
            continue
        identity = (data["analysis_id"], data["analysis_spec_id"])
        if identity in groups:
            if groups[identity]["metric"] != data["metric"]:
                raise FrameworkError("report_quantity", "One exact analysis has conflicting metric definitions")
            groups[identity]["basis_keys"].append(key)
        else:
            groups[identity] = {"formula_version": FORMULA_VERSION,
                "analysis_id": identity[0], "analysis_spec_id": identity[1], "basis_keys": [key],
                "metric": data["metric"], "direction": "lower", "aggregation": "mean_loss_within_unit",
                "latex": [LOSSES[data["metric"]], *PAIRED_FORMULAS]}
    return [groups[key] for key in sorted(groups)]


def _identity_tex(value):
    # Version IDs can be long; only controlled break points enter trusted TeX.
    return escape_tex(value).replace(":", r":\allowbreak{}").replace("-", r"-\allowbreak{}").replace(r"\_", r"\_\allowbreak{}")


def render_report(snapshot: ReportSnapshot, content: ReportContent) -> dict[str, bytes]:
    basis = {item.key: item for item in snapshot.basis}
    if len(basis) != len(snapshot.basis):
        raise FrameworkError("report_reference", "Frozen basis keys are duplicated")
    citations, citation_links = collect_citations(snapshot, content)
    numbering = {entry["key"]: index for index, entry in enumerate(citations, 1)}
    claims = {claim.key: claim for claim in content.claims}
    rendered = {claim.key: _resolve(claim.text, basis, claim.basis_keys) for claim in content.claims}
    formulas = _formulas(basis, content)
    formula_bindings = {key: {name: formula[name] for name in ("analysis_id", "analysis_spec_id", "formula_version")}
                        for formula in formulas for key in formula["basis_keys"]}
    chinese = content.language == "zh-CN"
    labels = ({"abstract": "摘要", "disclosures": "结果边界与开放事项", "references": "参考文献",
               "conditions": "适用条件", "uncertainty": "不确定性", "quote": "原文摘录",
               "quantity": "数值项目", "value": "数值", "unit": "单位", "target": "研究目标"}
              if chinese else
              {"abstract": "Abstract", "disclosures": "Results, limitations and open issues", "references": "References",
               "conditions": "Conditions", "uncertainty": "Uncertainty", "quote": "Source quotation",
               "quantity": "Quantity", "value": "Value", "unit": "Unit", "target": "Research target"})
    snapshot_notice = (("快照截止点：" + snapshot.as_of + "。本报告仅代表该冻结快照，不保证其内容在当前仍然有效。")
                       if chinese else ("Snapshot as of: " + snapshot.as_of +
                           ". This report represents only this frozen snapshot; it does not guarantee current validity."))
    md = ["# " + _markdown(content.title), "", _markdown(snapshot_notice), "", "## " + labels["abstract"], ""]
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
    tex.extend([r"\begin{document}", r"\maketitle", escape_tex(snapshot_notice) + r"\par", r"\begin{abstract}"])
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
    if formulas:
        title = "冻结计算定义" if chinese else "Frozen calculation definitions"
        note = ("以下为绑定分析版本的程序固定定义，仅解释冻结计算口径；不重算数值，不新增科学结论。"
                if chinese else "These program-defined formulas describe only the bound frozen analysis versions; they do not recompute values or add scientific conclusions.")
        md.extend(["## " + title, "", note, ""])
        tex.extend([r"\section{" + title + "}", escape_tex(note) + r"\par"])
        for formula in formulas:
            title = formula["metric"].upper()
            binding = (f"analysis_id: {formula['analysis_id']}; analysis_spec_id: {formula['analysis_spec_id']}; "
                       f"formula_version: {formula['formula_version']}")
            md.extend(["### " + title, "", _markdown(binding), ""])
            tex.extend([r"\subsection{" + title + "}", _identity_tex(binding) + r"\par"])
            # A single display box keeps the complete definition on one PDF page.
            math = [r"\begin{gathered}", (" \\\\\n").join(formula["latex"]), r"\end{gathered}"]
            md.extend(["$$", *math, "$$", ""])
            tex.extend([r"\[", *math, r"\]"])
            variables = (("i 表示纳入的独立分析单元，j 属于该单元的完整配对记录集合 J_i；"
                          "b 和 c 分别表示该分析规格的基线组和候选组，n 是独立分析单元数，重复记录不增加 n。")
                         if chinese else ("i indexes included independent analysis units; j belongs to the complete paired record set J_i within that unit. "
                             "b and c denote the baseline and candidate groups in this analysis specification; n counts independent units, not repeated records."))
            metric_note = (("θ 是评价真值，θ̂ 是估计值。" if formula["metric"] == "mse" else "y 是二元结果，p 是预测概率。")
                           if chinese else ("theta is the evaluation truth and theta-hat is its estimate." if formula["metric"] == "mse"
                                            else "y is the binary outcome and p is the predicted probability."))
            md.extend([_markdown(variables + " " + metric_note), ""])
            # Symbols outside math use ordinary prose to avoid font-dependent combining marks.
            tex.append(escape_tex(variables) + " " + (r"$\theta$ " + ("为评价真值，" if chinese else "is the evaluation truth; ") +
                r"$\widehat{\theta}$ " + ("为估计值。" if chinese else "is its estimate.") if formula["metric"] == "mse"
                else escape_tex(metric_note)) + r"\par")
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
                "snapshot_as_of": snapshot.as_of, "snapshot_notice": snapshot_notice, "formulas": formulas,
                "number_format": "12 significant digits; original values retained",
                "claims": [{**claim.model_dump(mode="json"), "rendered_text": rendered[claim.key],
                            "locations": locations[claim.key],
                            "bindings": [{"basis_key": key, "target_id": basis[key].target_id, "object_id": basis[key].object_id,
                                          "content_hash": basis[key].content_hash, "kind": basis[key].kind,
                                          "citation_key": citation_links.get(key),
                                          **({name: basis[key].data.get(name) for name in ("analysis_id", "analysis_spec_id")}
                                             if basis[key].kind == "quantity" else {}),
                                          **formula_bindings.get(key, {})} for key in claim.basis_keys]}
                           for claim in content.claims], "tables": tables, "references": citations,
                "disclosures": [item.model_dump(mode="json") for item in snapshot.disclosures]}
    return {"report.md": ("\n".join(md) + "\n").encode("utf-8"),
            "report.tex": ("\n".join(tex) + "\n").encode("utf-8"),
            "references.bib": bibliography(citations).encode("utf-8"),
            "claim-evidence.json": canonical(manifest)}
