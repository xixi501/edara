"""Liveness probes over synthetic Golden r7/r12/r14/r16 databases (no model or network calls)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from edara.framework.storage.readonly import readonly_connection
from tests.framework.fixtures.golden_policy_probes import (
    build_synthetic_r7_db,
    build_synthetic_r12_db,
    build_synthetic_r14_db,
    build_synthetic_r16_db,
)

ROOT = Path(__file__).resolve().parents[2]


def _db(probe: str, tmp_path: Path) -> Path:
    db_path = tmp_path / f"{probe}-research.db"
    builders = {
        "r7": build_synthetic_r7_db,
        "r12": build_synthetic_r12_db,
        "r14": build_synthetic_r14_db,
        "r16": build_synthetic_r16_db,
    }
    return builders[probe](db_path)


def _tool(probe: str, db: Path) -> dict:
    from tools.policy_liveness import replay_r7, replay_r12

    return replay_r7(db) if probe == "r7" else replay_r12(db)


def test_r7_review_portfolio_snapshot_is_accepted_on_current_code(tmp_path):
    result = _tool("r7", _db("r7", tmp_path))
    assert result["action"] == "review_portfolio"
    assert result["reproduced"] is False, result
    assert result["outcome"] == "accepted"


def test_r12_author_revision_snapshot_is_accepted_on_current_code(tmp_path):
    db_path = _db("r12", tmp_path)
    result = _tool("r12", db_path)
    assert result["action"] == "author_artifact"
    assert result["reproduced"] is False, result
    foreign = "problem-7ec8868397810597ff645dd6f5109764e7ca6968735b4180fcefccc3854dc9cf"
    with readonly_connection(db_path) as conn:
        row = conn.execute("SELECT family_id FROM policy_science_problems WHERE problem_id=?", (foreign,)).fetchone()
    assert row is not None
    assert foreign not in result.get("problem_ids", [])


@pytest.mark.parametrize("probe", ["r7", "r12"])
def test_frozen_probe_has_at_most_one_bundle_per_unrevised_version(probe, tmp_path):
    path = _db(probe, tmp_path)
    with readonly_connection(path) as conn:
        versions = conn.execute(
            "SELECT json_extract(binding_json,'$.version_id') AS version_id, COUNT(*) AS n "
            "FROM research_review_bundles GROUP BY version_id HAVING n > 1"
        ).fetchall()
    assert versions == [], f"{probe} has repeated bundles for one version: {versions}"


@pytest.mark.parametrize("probe", ["r7", "r12"])
def test_frozen_probe_never_reached_a_user_decision(probe, tmp_path):
    path = _db(probe, tmp_path)
    with readonly_connection(path) as conn:
        statuses = [row[0] for row in conn.execute("SELECT status FROM policy_runs ORDER BY rowid")]
    assert "needs_user_decision" not in statuses


@pytest.mark.skipif(
    os.environ.get("EDARA_LIVENESS_OLD_COMMITS") != "1",
    reason="Set EDARA_LIVENESS_OLD_COMMITS=1 to replay against old git worktrees",
)
@pytest.mark.parametrize("probe,commit", [("r7", "c3a1a921fe"), ("r12", "90d68fec")])
def test_liveness_tool_reproduces_the_old_commit_failure(probe, commit, tmp_path):
    """The tool is only useful if it detects the defect it was built for."""
    database = _db(probe, tmp_path)
    worktree = tmp_path / commit
    subprocess.run(
        ["git", "-C", str(ROOT), "worktree", "add", "--detach", str(worktree), commit],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        tools = worktree / "tools"
        tools.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "tools" / "policy_liveness.py", tools / "policy_liveness.py")
        env = {**os.environ, "PYTHONPATH": str(worktree / "src")}
        completed = subprocess.run(
            [
                sys.executable,
                str(tools / "policy_liveness.py"),
                "--probe",
                probe,
                f"--{probe}-db",
                str(database),
            ],
            cwd=worktree,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert completed.returncode == 0, completed.stderr
        result = json.loads(completed.stdout)[0]
        assert result["reproduced"] is True, result
        assert result["code"] == ("runtime_inputs_changed" if probe == "r7" else "problem_unbound")
    finally:
        subprocess.run(
            ["git", "-C", str(ROOT), "worktree", "remove", "--force", str(worktree)],
            capture_output=True,
            text=True,
        )


def test_portfolio_menu_removes_route_navigation_and_collection_browsing(tmp_path):
    from edara.framework.policy.offers import offers_from_view
    from edara.framework.policy.program_schedule import next_program_obligation

    path = _db("r12", tmp_path)
    with readonly_connection(path) as conn:
        rows = [
            json.loads(value)
            for (value,) in conn.execute(
                "SELECT observation_json FROM policy_steps WHERE observation_json IS NOT NULL ORDER BY step"
            )
        ]
    observation = next(
        item for item in rows if len((item.get("idea_portfolio") or {}).get("candidates") or ()) >= 3
    )
    offers = offers_from_view(observation)
    assert not [offer for offer in offers if offer.action == "focus_candidate"]
    assert not [
        offer
        for offer in offers
        if offer.action == "inspect" and (offer.parameters or {}).get("collection")
    ]
    obligation = next_program_obligation(observation)
    assert obligation is None or obligation["action"] in {
        "review_version",
        "author_artifact",
        "review_portfolio",
        "select_candidate",
    }


def test_three_selection_strategies_stay_inside_the_problem_scope(tmp_path):
    """Menu-level liveness: scripted, random and adversarial selections."""
    import random

    from edara.framework.policy.offers import offers_from_view
    from edara.framework.policy.problem_scope import problem_scope

    path = _db("r12", tmp_path)
    with readonly_connection(path) as conn:
        rows = [
            json.loads(value)
            for (value,) in conn.execute(
                "SELECT observation_json FROM policy_steps WHERE observation_json IS NOT NULL ORDER BY step"
            )
        ]
    observation = next(
        item for item in rows if len((item.get("idea_portfolio") or {}).get("candidates") or ()) >= 3
    )
    offers = offers_from_view(observation)
    enabled = [offer for offer in offers if offer.enabled]
    assert enabled

    # scripted: the portfolio stage still exposes concrete evidence/content work.
    assert any(
        offer.action in {"author_artifact", "review_version", "review_portfolio", "seek_evidence", "assess_evidence"}
        for offer in enabled
    )

    # random: every enabled problem enum is a subset of the shared scope.
    for seed in (1, 2, 3):
        offer = random.Random(seed).choice(enabled)
        allowed = problem_scope(
            offer.action,
            offer.target_version,
            observation,
            creates_candidate=(
                offer.action == "author_artifact"
                and offer.artifact_kind == "idea"
                and not offer.target_version
            ),
        )
        for entry in offer.catalog.values():
            if entry["kind"] == "problem":
                assert entry["id"] in allowed, (seed, offer.action, entry["id"])

    # adversarial: a targeted offer's problem enum is exactly the shared scope.
    targeted = next((offer for offer in enabled if offer.target_version), None)
    if targeted:
        allowed = problem_scope(targeted.action, targeted.target_version, observation)
        for entry in targeted.catalog.values():
            if entry["kind"] == "problem":
                assert entry["id"] in allowed


def test_portfolio_obligation_locks_menu_to_single_progress_step(tmp_path):
    from edara.framework.policy.offers import offers_from_view
    from edara.framework.policy.program_schedule import next_program_obligation

    path = _db("r7", tmp_path)
    with readonly_connection(path) as conn:
        rows = {
            step: json.loads(value)
            for step, value in conn.execute(
                "SELECT step, observation_json FROM policy_steps "
                "WHERE step IN (16,17,19,23) AND observation_json IS NOT NULL"
            )
        }
    assert sorted(rows) == [16, 17, 19, 23]
    for step, observation in rows.items():
        obligation = next_program_obligation(observation)
        assert obligation is not None, step
        enabled = [offer for offer in offers_from_view(observation) if offer.enabled]
        assert len(enabled) == 1, (step, obligation, [(offer.action, offer.target_version) for offer in enabled])
        offer = enabled[0]
        if offer.action == obligation["action"]:
            assert offer.target_version == obligation.get("target"), (step, offer.target_version, obligation)
        else:
            # A Review waiting on a mandatory search/repair yields exactly its
            # preparation action, never a generic inspect/conclude/admission.
            assert obligation["action"] == "review_version", (step, obligation)
            if offer.action == "seek_evidence":
                assert offer.operation in {"atom_evidence_batch", "atom_evidence"}, (step, offer.operation)
            else:
                assert offer.action == "author_artifact", (step, offer.action)
                assert offer.target_version == obligation.get("target"), (step, offer.target_version)
        assert offer.action not in {"inspect", "conclude", "admit_evidence"}, (step, offer.action)


def test_author_review_yields_when_menu_lock_adds_a_program_reason(tmp_path):
    """r14 Step 3: the only enabled offer was an atom batch; Review must yield."""
    from types import SimpleNamespace

    from edara.framework.p1a.db import Database
    from edara.framework.policy.author_review import choose

    target = _db("r14", tmp_path)
    database = Database(target)
    try:
        with readonly_connection(target) as conn:
            observation = json.loads(
                conn.execute("SELECT observation_json FROM policy_steps WHERE step=3").fetchone()[0]
            )
            config = json.loads(
                conn.execute("SELECT config_json FROM execution_state ORDER BY rowid DESC LIMIT 1").fetchone()[0]
            )
        loop = SimpleNamespace(db=database, config=config)
        assert choose(loop, {"step": 3}, observation) is None
    finally:
        database.close()


def test_single_eligible_portfolio_offer_accepts_one_candidate(tmp_path):
    from edara.framework.policy.offers import OfferSelection, compile_selection, offers_from_view

    path = _db("r16", tmp_path)
    with readonly_connection(path) as conn:
        observation = json.loads(
            conn.execute("SELECT observation_json FROM policy_steps WHERE step=23").fetchone()[0]
        )
    offer = next(
        item for item in offers_from_view(observation) if item.action == "review_portfolio" and item.enabled
    )
    schema = offer.task_schema["properties"]["candidate_refs"]
    assert schema["minItems"] == 1 and schema["maxItems"] == 1
    alias = next(
        alias
        for alias, item in offer.catalog.items()
        if item["kind"] == "version" and item["id"] in observation["idea_portfolio"]["review_candidate_ids"]
    )
    selection = OfferSelection(
        offer_id=offer.offer_id,
        reason="Review the only admissible direction",
        research_task={"purpose": "Review the single admissible direction", "candidate_refs": [alias]},
    )
    decision = compile_selection(offer, selection)
    assert decision.action == "review_portfolio"
    assert decision.parent_versions == tuple(observation["idea_portfolio"]["review_candidate_ids"])


def test_multi_candidate_portfolio_offer_requires_its_exact_set(tmp_path):
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.policy.offers import OfferSelection, compile_selection, offers_from_view

    path = _db("r7", tmp_path)
    with readonly_connection(path) as conn:
        observation = json.loads(
            conn.execute("SELECT observation_json FROM policy_steps WHERE step=23").fetchone()[0]
        )
    offer = next(
        item for item in offers_from_view(observation) if item.action == "review_portfolio" and item.enabled
    )
    candidate_ids = observation["idea_portfolio"]["review_candidate_ids"]
    assert len(candidate_ids) == 3
    assert offer.task_schema["properties"]["candidate_refs"]["minItems"] == 3
    aliases = {
        item["id"]: alias
        for alias, item in offer.catalog.items()
        if item["kind"] == "version" and item["id"] in candidate_ids
    }
    only_one = OfferSelection(
        offer_id=offer.offer_id,
        reason="Incomplete portfolio",
        research_task={"purpose": "Compare all frozen directions", "candidate_refs": [aliases[candidate_ids[0]]]},
    )
    with pytest.raises(FrameworkError) as error:
        compile_selection(offer, only_one)
    assert error.value.code == "invalid_policy_selection"
    complete = OfferSelection(
        offer_id=offer.offer_id,
        reason="Compare all frozen directions",
        research_task={
            "purpose": "Compare all frozen directions",
            "candidate_refs": [aliases[v] for v in candidate_ids],
        },
    )
    decision = compile_selection(offer, complete)
    assert set(decision.parent_versions) == set(candidate_ids)
