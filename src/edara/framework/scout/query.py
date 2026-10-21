"""Short, deterministic query planning for Scout.

Long titles are poor arXiv queries: the public API splits them into OR terms and
returns unrelated papers. Keep a full phrase for provenance, then use bounded
short variants for recall.
"""
from __future__ import annotations

import re

STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
                  "has", "have", "not", "but", "can", "our", "their", "which", "into", "its",
                  "using", "based", "via", "paper", "study", "results", "method", "approach",
                  "framework", "system", "systems", "task", "tasks", "claims", "evidence"})


def terms(text: str) -> list[str]:
    words = [word for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9@.+-]*", text)
             if word.casefold() not in STOP]
    return list(dict.fromkeys(word.casefold() for word in words))


def short_query(text: str, n: int = 5) -> str:
    return " ".join(terms(text)[:n])


def plan_queries(text: str, max_queries: int = 4) -> list[str]:
    text = re.sub(r"^the topic of this paper is\s+", "", text.strip(), flags=re.I).strip(" .")
    text = " ".join(text.split())
    if not text:
        return []
    short = short_query(text)
    if not short:
        return [text]
    variants = [text, f"{text} survey", f"{text} benchmark", f"{text} method"]
    return list(dict.fromkeys(value for value in variants if value))[:max_queries]
