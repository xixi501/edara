"""Real R2 batch calls with fixed transport; no external model calls."""
import hashlib
import json
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.p1b.agents import Critic
from edara.framework.p1b.fake import FixtureJsonClient
from edara.framework.p2.agents import CrossLinker
from edara.framework.policy.entrypoints import start_job
from edara.framework.scout.query import atom_binding, limits, make_target
from tests.framework.test_research_versions import research
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile


def _target(db, **bounds):
    return make_target(atom_binding(db.conn, "e1"), "support", "Test the stated mechanism across domains", limits(bounds))


def _source(db, identity="other", *, mode="fake"):
    text = "The bounded effect reverses when the observation threshold changes."
    stamp = now()
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)", (identity, "Different-domain observation", "fixture", "raw-" + identity, "fixture", mode, "parsed", stamp))
        for ordinal, title, body in ((1, "Topic background", "The topic vocabulary supplies background without the tested mechanism."),
                                     (2, "Threshold measurement", text)):
            section_id = identity + "-" + str(ordinal)
            conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) VALUES(?,?,?,?,?,?,1,1,?)",
                (section_id, identity, ordinal, title, body, hashlib.sha256(body.encode()).hexdigest(), stamp))
    return text


def _evidence(db, paper, identity, *, claim=None):
    section = db.fetchone("SELECT * FROM sections WHERE section_id=?", (paper + "-2",))
    with db.transaction() as conn:
        conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (identity, paper, section["section_id"], "statement", claim or section["text"], '{"metric":"bounded response","conditions":["changed threshold"]}',
             section["text"], 0, len(section["text"]), "admitted", "accepted_with_limits", now()))


def verdict(index=0):
    return {'verdict': ['accepted', 'accepted_with_limits', 'insufficient', 'rejected'][index % 4],
            'reason': 'Bounded fixture judgment', 'scores': {}, 'findings': []}


def edges(db, target, parent, count, start=0):
    ids = ['candidate-' + str(i) for i in range(start, start+count)]
    for identity in ids:
        _evidence(db, 'other', identity)
    client = FixtureJsonClient(atom_evidence_relations=lambda _: {'assessments': [
        {'evidence_id': i, 'actual_relation': ['supports','contradicts','bounds','supports'][n%4],
         'reason': 'Comparable bounded observation', 'conditions': [], 'limitations': []} for n,i in enumerate(ids)]})
    return CrossLinker(db, client).run_target(target, ids, parent)['edge_ids']


def test_nine_relations_three_calls_and_exact_receipt_reuse(research, monkeypatch):
    db, _, _ = research
    _source(db)
    target = _target(db)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, 'offline-fixture')
    sends = []
    async def send(prepared, configured):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sends.append(packet)
        value = {'assessments': {key: verdict(n) for n,key in enumerate(packet['items'])}} if 'items' in packet else verdict()
        return _raw(prepared, content=json.dumps(value), model=configured.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with execution_scope(db, kind='atom-fixture', budget_microusd=1_000_000):
        parent = start_job(db, kind='atom-fixture', phase='fixture', payload={})
        with job_scope(db,parent):
            ids=edges(db,target,parent,9)
            critic=Critic(db,LiveModelClient(db,profile,budget_microusd=1_000_000))
            result=critic.run_cross_edges(target,ids,parent)
            assert len(result['reviews'])==9 and len(sends)==3
            assert {r['verdict'] for r in result['reviews']} == {'accepted','accepted_with_limits','insufficient','rejected'}
            repeated=critic.run_cross_edges(target,list(reversed(ids)),parent)
            assert all(r['reused'] for r in repeated['reviews']) and len(sends)==3
            assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']==3


@pytest.mark.parametrize('broken', ['missing', 'invalid_verdict', 'extra_identity'])
def test_batch_contract_rejects_broken_outputs_without_resend_or_review_writes(research, monkeypatch, broken):
    db, _, _ = research
    _source(db); target = _target(db); profile = _profile()
    monkeypatch.setenv(profile.credential_env, 'offline-fixture')
    sends = []

    async def send(prepared, configured):
        packet = json.loads(prepared.body['messages'][-1]['content'])
        sends.append(packet)
        keys = list(packet['items'])
        value = {'assessments': {key: verdict(n) for n, key in enumerate(keys)}}
        if broken == 'missing':
            del value['assessments'][keys[-1]]
        elif broken == 'invalid_verdict':
            value['assessments'][keys[-1]]['verdict'] = 'invented'
        else:
            value['assessments']['outside'] = verdict()
        return _raw(prepared, content=json.dumps(value), model=configured.model)

    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with execution_scope(db, kind='atom-fixture', budget_microusd=1_000_000):
        parent = start_job(db, kind='atom-fixture', phase='fixture', payload={})
        with job_scope(db, parent):
            ids = edges(db, target, parent, 4)
            critic = Critic(db, LiveModelClient(db, profile, budget_microusd=1_000_000))
            if broken == 'extra_identity':
                result = critic.run_cross_edges(target, ids, parent)
                assert len(result['reviews']) == 4
                assert {r['edge_id'] for r in result['reviews']} == set(ids)
                assert len(sends) == 1
                assert not db.fetchone("SELECT 1 FROM reviews WHERE target_kind='cross_relation' AND target_id='outside'")
            else:
                with pytest.raises(OutputIssue) as err:
                    critic.run_cross_edges(target, ids, parent)
                assert err.value.code == 'output_contract_blocked'
                assert len(sends) == 1
                assert not db.fetchone("SELECT 1 FROM reviews WHERE target_kind='cross_relation'")


def test_prepared_group_survives_new_hits_and_unknown_is_not_resent(research, monkeypatch):
    import httpx
    from edara.framework.domain.contracts import FrameworkError
    db, _, _=research
    _source(db); target=_target(db); profile=_profile()
    monkeypatch.setenv(profile.credential_env,'offline-fixture')
    sent=[]
    async def send(prepared,configured):
        sent.append(json.loads(prepared.body['messages'][-1]['content']))
        raise httpx.ReadTimeout('Fixed response lost after dispatch')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    with execution_scope(db,kind='atom-fixture',budget_microusd=1_000_000):
        parent=start_job(db,kind='atom-fixture',phase='fixture',payload={})
        with job_scope(db,parent):
            ids=edges(db,target,parent,4)
            critic=Critic(db,LiveModelClient(db,profile,budget_microusd=1_000_000))
            with pytest.raises(FrameworkError) as error: critic.run_cross_edges(target,ids,parent)
            assert error.value.code=='outcome_unknown'
            original=db.fetchone("SELECT payload FROM jobs WHERE kind='edge_critic_batch'")['payload']
            # New source material is retained but cannot replace or bypass the unresolved group.
            added=edges(db,target,parent,1,start=4)
            with pytest.raises(FrameworkError): critic.run_cross_edges(target,[*added,*reversed(ids)],parent)
            assert len(sent)==1
            assert db.fetchone("SELECT payload FROM jobs WHERE kind='edge_critic_batch'")['payload']==original
            assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']==1
            assert db.fetchone('SELECT held_microusd FROM execution_attempts')['held_microusd']>0


def test_waiting_group_keeps_members_new_material_is_separate_and_capacity_splits(research):
    from edara.framework.domain.contracts import FrameworkError
    db, _, _=research
    _source(db); target=_target(db)
    class Client:
        def __init__(self): self.wait=True; self.calls=[]; self.maximum=4
        def prepare_json(self,system,user,**kwargs):
            if len(json.loads(user).get('items',{}))>self.maximum:
                raise FrameworkError('context_capacity','Fixed original model bound')
        def complete_json(self,system,user,**kwargs):
            packet=json.loads(user)
            if self.wait:
                self.wait=False
                raise FrameworkError('retry_waiting','Fixed capacity wait before HTTP')
            self.calls.append(packet)
            return {'assessments':{key:verdict() for key in packet['items']}} if 'items' in packet else verdict()
    with execution_scope(db,kind='atom-fixture',budget_microusd=0):
        parent=start_job(db,kind='atom-fixture',phase='fixture',payload={})
        with job_scope(db,parent):
            ids=edges(db,target,parent,4); client=Client(); critic=Critic(db,client)
            with pytest.raises(FrameworkError): critic.run_cross_edges(target,ids,parent)
            saved=json.loads(db.fetchone("SELECT payload FROM jobs WHERE kind='edge_critic_batch'")['payload'])['user']
            added=edges(db,target,parent,3,start=4)
            client.maximum=2
            result=critic.run_cross_edges(target,[*added,*reversed(ids)],parent)
            assert len(result['reviews'])==7 and len(client.calls)==3
            assert client.calls[0]==json.loads(saved)  # Never resize the already frozen group.
            assert len(client.calls[1]['items'])==2
            assert client.calls[2]['target_kind']=='cross_relation'


def test_batch_contract_rejects_foreign_identity_and_mixed_target(research):
    from edara.framework.p1b.cross_review import batch_schema
    from edara.framework.domain.contracts import FrameworkError
    from jsonschema import Draft202012Validator
    db, _, _=research
    _source(db); target=_target(db); packets=[]
    def batch_output(user):
        packet=json.loads(user);packets.append(packet)
        return {'assessments':{key:verdict() for key in packet['items']}}
    with execution_scope(db,kind='atom-fixture',budget_microusd=0):
        parent=start_job(db,kind='atom-fixture',phase='fixture',payload={})
        with job_scope(db,parent):
            ids=edges(db,target,parent,2)
            Critic(db,FixtureJsonClient(edge_critic_batch=batch_output)).run_cross_edges(target,ids,parent)
    packet=packets[0]; schema=batch_schema(packet)
    assert not Draft202012Validator(schema).is_valid({'assessments':{ids[0]:verdict(),'foreign':verdict()}})
    mixed=deepcopy(packet); mixed['items'][ids[-1]]['artifact']['evidence_target']['need_id']='foreign-target'
    with pytest.raises(FrameworkError): batch_schema(mixed)
