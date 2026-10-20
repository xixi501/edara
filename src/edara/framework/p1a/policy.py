"""P1a policy: a small explicit commander interface.

P1a uses a rule policy so the slice is reproducible; the same state/action
contract is intended for a model Policy in P1b. The policy chooses the next
scientific move, while the runner only executes the chosen job.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .db import Database
from .models import PolicyDecision


@dataclass(frozen=True)
class PolicyState:
    paper_id: str
    selected_sections: tuple[str, ...]
    unatomized_sections: tuple[str, ...]
    admitted_evidence: int
    admitted_atoms: int
    admitted_statements: int
    rejected_evidence: int
    relations: int
    link_attempted: bool
    unreviewed: int
    map_written: bool

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True).encode("utf-8")).hexdigest()


def load_state(db: Database, paper_id: str) -> PolicyState:
    sections = db.fetchall("SELECT section_id FROM sections WHERE paper_id=? AND selected=1 ORDER BY ordinal", (paper_id,))
    selected = tuple(r["section_id"] for r in sections)
    unatomized = tuple(r["section_id"] for r in db.fetchall(
        "SELECT section_id FROM sections WHERE paper_id=? AND selected=1 AND atomized=0 ORDER BY ordinal", (paper_id,)))
    admitted = db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='admitted'", (paper_id,))["n"]
    admitted_atoms = db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='admitted' AND kind='atom'",
                                 (paper_id,))["n"]
    admitted_statements = db.fetchone(
        "SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='admitted' AND kind='statement'",
        (paper_id,))["n"]
    rejected = db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='rejected'", (paper_id,))["n"]
    relations = db.fetchone("SELECT COUNT(*) n FROM relations WHERE paper_id=?", (paper_id,))["n"]
    unreviewed = db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND review_status='not_reviewed'",
                             (paper_id,))["n"]
    unreviewed += db.fetchone("SELECT COUNT(*) n FROM relations WHERE paper_id=? AND review_status='not_reviewed'",
                              (paper_id,))["n"]
    return PolicyState(paper_id=paper_id, selected_sections=selected, unatomized_sections=unatomized,
                       admitted_evidence=admitted, admitted_atoms=admitted_atoms,
                       admitted_statements=admitted_statements, rejected_evidence=rejected, relations=relations,
                       link_attempted=db.meta_get("link_attempted:" + paper_id) == "1",
                       unreviewed=unreviewed, map_written=db.meta_get("map_written:" + paper_id) == "1")


class RulePolicy:
    """Deterministic P1a commander; records a reason for every choice."""

    def choose(self, state: PolicyState) -> PolicyDecision:
        if state.unatomized_sections:
            return PolicyDecision(action="atomize", target=state.unatomized_sections[0],
                                  reason="Selected section has no extraction attempt yet.")
        if state.map_written:
            return PolicyDecision(action="stop", target=None,
                                  reason="Evidence Map is already written for this paper.")
        if state.admitted_evidence == 0 and state.rejected_evidence > 0:
            return PolicyDecision(action="write", target=state.paper_id,
                                  reason="No quoted evidence survived the source gate; write an explicit incomplete map.")
        if (not state.link_attempted and state.admitted_atoms >= 1 and state.admitted_statements >= 1):
            return PolicyDecision(action="link", target=state.paper_id,
                                  reason="Admitted atom and statement exist and no link attempt has been made.")
        if state.unreviewed > 0:
            return PolicyDecision(action="review", target=state.paper_id,
                                  reason="Evidence/relations require source-fidelity review before the map is final.")
        if not state.map_written:
            return PolicyDecision(action="write", target=state.paper_id,
                                  reason="Admission and review are complete; write the Evidence Map.")
        return PolicyDecision(action="stop", target=None, reason="Evidence Map is complete; no further P1a action.")
