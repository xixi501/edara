"""Explicit research rounds over one Topic database and its existing R2 budget.

Round receipts are scientific scope, not another scheduler or financial ledger.
Old versions, executions, trees, responses and liabilities remain unchanged.
"""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..execution.read_scope import memoized_read

PROTOCOL = 'research-round/v1'
POLICY = 'topic-core-first-atom/v2'
FIELD = 'round_id'
_ACTIVE_SCOPE = object()
REQUEST_FIELDS = {'expected_round_id', 'expected_topic_contract_version', 'expected_mandate_version',
    'predecessor_execution_id', 'expected_control_revision', 'evidence_search_policy',
    'material_carryover', 'retained_billing_liabilities', 'reason',
    'processing_policy', 'input_document_sha256s', 'fresh_search_allowance', 'research_scope', 'completion_target'}


_read_scope = ContextVar('research_round_read_scope', default=None)


def read_scope_key(conn):
    selected = _read_scope.get()
    return ('selected', selected['round_id']) if selected and selected['connection'] is conn else ('active',)

def scope_id(conn):
    selected = _read_scope.get()
    return selected['round_id'] if selected and selected['connection'] is conn else active_id(conn)


@contextmanager
def historical_scope(conn, round_id):
    token = _read_scope.set({'connection': conn, 'round_id': round_id})
    try:
        yield
    finally:
        _read_scope.reset(token)


def version_scope(function):
    """Historical scientific reads use the version's scope, never current authority."""
    @wraps(function)
    def read(service, version_id, *args, **kwargs):
        version = service.get_version(version_id)
        with historical_scope(service.conn, version_round(version)):
            return function(service, version_id, *args, **kwargs)
    return read


FRESH_PROCESSING = 'fresh-derived/v1'


def processing_scope(conn, *, round_id=_ACTIVE_SCOPE):
    identity = scope_id(conn) if round_id is _ACTIVE_SCOPE else round_id
    return identity if (get(conn,identity) or {}).get('processing_policy') == FRESH_PROCESSING else None


def original_inputs(conn, *, round_id=_ACTIVE_SCOPE):
    identity = scope_id(conn) if round_id is _ACTIVE_SCOPE else round_id
    return list((get(conn,identity) or {}).get('original_inputs', []))


def contract_binding(conn, round_id):
    if not has_table(conn,'policy_research_round_contracts'):
        return None
    value = row(conn,'SELECT data_json FROM policy_research_round_contracts WHERE round_id=?',(round_id,))
    return json.loads(value['data_json']) if value else None


def contract_version(conn):
    identity = scope_id(conn)
    if identity is None:
        values = list_rounds(conn)
        return values[0]['topic_contract_version'] if values else None
    current = get(conn,identity)
    if current is None:return None
    # Explicit human amendments append to the existing contract event journal;
    # the original round receipt and all prior contract versions remain intact.
    amendment = row(conn, "SELECT reference FROM events WHERE paper_id='research' "
        "AND kind='research_contract_selected' AND json_extract(payload,'$.round_id')=? "
        "AND json_extract(payload,'$.amendment_protocol')='round-contract-amendment/v1' ORDER BY rowid DESC LIMIT 1",
        (identity,))
    if amendment:
        return amendment['reference']
    if current.get('processing_policy') == FRESH_PROCESSING:
        return (contract_binding(conn,identity) or {}).get('contract_version')
    return current['topic_contract_version']


def list_rounds(conn):
    return [json.loads(x['data_json']) for x in rows(conn, 'SELECT data_json FROM policy_research_rounds ORDER BY rowid')] if has_table(conn, 'policy_research_rounds') else []


def get(conn, round_id):
    if not round_id or not has_table(conn, 'policy_research_rounds'):
        return None
    saved = row(conn, 'SELECT data_json FROM policy_research_rounds WHERE round_id=?', (round_id,))
    return json.loads(saved['data_json']) if saved else None


def effective_policy(conn, round_id=None):
    """An explicit policy receipt changes future work, never the round's history."""
    identity = round_id or scope_id(conn)
    from .mainline_transition import latest
    adopted = latest(conn, identity)
    return adopted['policy'] if adopted else (get(conn, identity) or {}).get('evidence_search_policy')


def active(conn):
    if not has_table(conn, 'policy_research_rounds'):
        return None
    saved = row(conn, 'SELECT data_json FROM policy_research_rounds ORDER BY rowid DESC LIMIT 1')
    return json.loads(saved['data_json']) if saved else None


def active_id(conn):
    return (active(conn) or {}).get(FIELD)


def version_round(version):
    return (version or {}).get('provenance', {}).get(FIELD)


def belongs(conn, version):
    identity = active_id(conn)
    return identity is None or version_round(version) == identity


def execution_round(conn, execution_id):
    saved = row(conn, 'SELECT config_json FROM execution_state WHERE execution_id=?', (execution_id,)) if execution_id and has_table(conn, 'execution_state') else None
    return json.loads(saved['config_json']).get(FIELD) if saved else None


def job_in_round(conn, job_id):
    identity = active_id(conn)
    if identity is None:
        return True
    saved = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))
    return bool(saved and execution_round(conn, saved['execution_id']) == identity)


def stamp(conn, value):
    identity = active_id(conn)
    return {FIELD: identity, **value} if identity else dict(value)


def version_predicate(conn, alias='v'):
    identity = scope_id(conn)
    if active_id(conn) is not None or identity is not None:
        return (f"json_extract({alias}.provenance_json,'$.round_id') IS ?", (identity,))
    return ('1', ())


def carried_materials(conn):
    return (get(conn,scope_id(conn)) or {}).get('materials', {'papers': [], 'documents': []})


def source_admission_receipts(conn, paper_id, *, round_id=_ACTIVE_SCOPE):
    """Same-round source identity comes from consumed admission facts, never dates."""
    identity = active_id(conn) if round_id is _ACTIVE_SCOPE else round_id
    paper = row(conn, 'SELECT paper_id,raw_sha256,mode FROM papers WHERE paper_id=?', (paper_id,))
    if not identity or not paper or not has_table(conn, 'execution_state'):
        return []
    jobs = rows(conn, "SELECT j.job_id,j.kind,j.parent_job_id,j.payload,e.config_json,"
        "json_extract(j.result,'$.status') AS source_status,"
        "json_extract(j.result,'$.paper_id') AS source_paper_id,"
        "json_extract(j.result,'$.source_state.paper_id') AS state_paper_id,"
        "COALESCE(json_extract(j.result,'$.source_state.document_sha256'),json_extract(j.result,'$.paper_sha256'),json_extract(j.result,'$.document_sha256')) AS raw_sha256 "
        "FROM jobs j JOIN execution_state e ON e.execution_id=j.execution_id WHERE j.status='done' "
        "AND j.kind IN ('policy_admit_evidence','atom_evidence_source','core_source_batch_item','novelty_evidence_source') "
        "AND json_extract(e.config_json,'$.round_id')=? "
        "AND json_extract(j.result,'$.paper_id')=? ORDER BY j.rowid", (identity, paper_id))
    receipts = []
    for job in jobs:
        if (job['source_status'] != 'admitted' or job['state_paper_id'] not in (None, paper_id)
                or job['raw_sha256'] != paper['raw_sha256'] or json.loads(job['config_json']).get('mode') != paper['mode']):
            continue
        payload = json.loads(job['payload'] or '{}')
        if job['kind'] == 'policy_admit_evidence':
            if payload.get('decision', {}).get('action') != 'admit_evidence':
                continue
            event = row(conn, "SELECT event_id FROM events WHERE kind='source_action_completed' AND reference=? "
                "AND json_extract(payload,'$.result.paper_id')=? AND json_extract(payload,'$.result.status')='admitted' "
                "AND COALESCE(json_extract(payload,'$.result.source_state.document_sha256'),json_extract(payload,'$.result.paper_sha256'),json_extract(payload,'$.result.document_sha256'))=? LIMIT 1",
                (job['job_id'], paper_id, paper['raw_sha256']))
            if not event:
                continue
        else:
            parent = row(conn, "WITH RECURSIVE ancestors(job_id,parent_job_id,kind,execution_id) AS ("
                "SELECT job_id,parent_job_id,kind,execution_id FROM jobs WHERE job_id=? "
                "UNION SELECT j.job_id,j.parent_job_id,j.kind,j.execution_id "
                "FROM jobs j JOIN ancestors a ON j.job_id=a.parent_job_id) "
                "SELECT kind,execution_id FROM ancestors "
                "WHERE kind IN ('policy_seek_evidence','policy_organize_evidence') "
                "AND execution_id IN (SELECT execution_id FROM ancestors) LIMIT 1", (job['parent_job_id'],))
            if not parent or execution_round(conn,parent['execution_id']) != identity:
                continue
        pending = row(conn, "WITH RECURSIVE owned(job_id) AS (SELECT ? UNION SELECT j.job_id FROM jobs j JOIN owned p ON j.parent_job_id=p.job_id) "
            "SELECT 1 FROM calls c JOIN owned j ON j.job_id=c.job_id WHERE c.phase IN ('prepared','dispatching','unknown','received_raw','not_sent') LIMIT 1", (job['job_id'],))
        if pending:
            continue
        receipts.append({'job_id':job['job_id'],'kind':job['kind'],'paper_id':paper_id,'raw_sha256':paper['raw_sha256'],'round_id':identity})
    return receipts


@memoized_read
def paper_processing_scope(conn, paper_id):
    """Derivation ownership is an original ingestion receipt, not a raw hash match."""
    if not has_table(conn,'events'):return None
    paper=row(conn,'SELECT raw_sha256 FROM papers WHERE paper_id=?',(paper_id,))
    if not paper:return None
    for event in rows(conn,"SELECT payload FROM events WHERE kind='paper_ingested' AND reference=? ORDER BY rowid",(paper_id,)):
        value=json.loads(event['payload']);identity=value.get('processing_scope')
        if not identity or value.get('raw_sha256')!=paper['raw_sha256']:continue
        execution=value.get('execution_id');job=row(conn,'SELECT execution_id FROM jobs WHERE job_id=?',(value.get('job_id'),))
        if job and job['execution_id']==execution and execution_round(conn,execution)==identity and processing_scope(conn,round_id=identity)==identity:
            return identity
    return None


def allows_paper(conn, paper_id, *, round_id=_ACTIVE_SCOPE):
    identity = active_id(conn) if round_id is _ACTIVE_SCOPE else round_id
    return _allows_paper_in_round(conn, paper_id, identity)


@memoized_read
def _allows_paper_in_round(conn, paper_id, identity):
    """Reuse resolved-round source facts only within the current read snapshot."""
    current = get(conn, identity)
    if identity is None:
        return True
    if current is None:
        return False
    paper = row(conn, 'SELECT raw_sha256 FROM papers WHERE paper_id=?', (paper_id,))
    if not paper:
        return False
    if current.get('processing_policy')==FRESH_PROCESSING:
        return paper_processing_scope(conn,paper_id)==identity and bool(source_admission_receipts(conn,paper_id,round_id=identity))
    carried = next((p for p in current['materials']['papers'] if p['paper_id'] == paper_id), None)
    if carried and carried['raw_sha256'] == paper['raw_sha256']:
        return True
    if paper['raw_sha256'] in {d['document_sha256'] for d in current['materials']['documents']}:
        return True
    return bool(source_admission_receipts(conn,paper_id,round_id=identity))


def allows_evidence(conn, evidence_id, *, round_id=_ACTIVE_SCOPE):
    saved = row(conn, 'SELECT paper_id FROM evidence WHERE evidence_id=?', (evidence_id,))
    return bool(saved and allows_paper(conn, saved['paper_id'],round_id=round_id))


def allows_gap(conn, gap_id, *, round_id=_ACTIVE_SCOPE):
    """Scientific motivations must be generated within the selected round."""
    identity = active_id(conn) if round_id is _ACTIVE_SCOPE else round_id
    if identity is None:
        return True
    if not has_table(conn, 'events'):
        return False
    from ..research.service import ResearchService
    try:
        material = ResearchService(conn)._material('gap', gap_id)
    except FrameworkError:
        return False
    for event in rows(conn, "SELECT payload FROM events WHERE kind='research_motivation_proposed' AND reference=? ORDER BY rowid", (gap_id,)):
        payload = json.loads(event['payload'])
        execution_id, job_id = payload.get('execution_id'), payload.get('job_id')
        if payload.get('round_id') != identity or execution_round(conn,execution_id) != identity:
            continue
        owned = row(conn,'SELECT execution_id FROM jobs WHERE job_id=?',(job_id,))
        if owned and owned['execution_id'] == execution_id and payload.get('material_sha256') == material['content_hash']:
            return True
    return False


def require_source_scope(conn, evidence, materials=()):
    """Write/Review guard only. Raw historical source readers stay unrestricted."""
    if active_id(conn) is None:
        return
    evidence_ids = {e['evidence_id'] for e in evidence}
    for material in materials:
        payload = material.get('payload', {})
        if material.get('kind') == 'gap' and not allows_gap(conn,material['id']):
            raise FrameworkError('research_round_gap_unbound', 'Scientific motivation needs a current-round generation receipt')
        evidence_ids.update(payload.get('evidence_ids', []))
        evidence_ids.update(payload.get('required_evidence', []))
        mechanisms = set(payload.get('mechanism_ids', []))
        if material.get('kind') == 'mechanism':
            mechanisms.add(material['id'])
        for identity in mechanisms:
            evidence_ids.update(x['evidence_id'] for x in rows(conn,'SELECT evidence_id FROM p2_mechanism_links WHERE mechanism_id=?',(identity,)))
    invalid = sorted(identity for identity in evidence_ids if not allows_evidence(conn,identity))
    if invalid:
        raise FrameworkError('research_round_material_unbound', 'Scientific inputs need explicit carried sources or same-round consumed admission receipts: '+','.join(invalid))


def require_active_execution(conn, execution):
    current = active_id(conn)
    if current is not None and execution.get('config', {}).get(FIELD) != current:
        raise FrameworkError('research_round_inactive', 'Historical executions cannot dispatch or publish into the active research round')
    from .mainline_transition import latest
    adopted = latest(conn, current)
    if (adopted and execution.get('command', {}).get('kind') == 'policy'
            and execution.get('config', {}).get('evidence_search_policy') != adopted['policy']):
        raise FrameworkError('research_policy_superseded', 'This execution predates the explicit mainline policy transition')
    policy=_latest_source_policy(conn,current)
    if policy and execution.get("command",{}).get("kind")=="policy" and execution.get("config",{}).get("source_selection_policy")!=policy:
        raise FrameworkError("source_selection_policy_superseded","This execution predates the round's explicitly frozen source policy")
    return current



SOURCE_SELECTION_PROTOCOL = "topic-core-sources/v1"


def validate_source_selection_policy(value):
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"protocol", "max_sources"}
            or value.get("protocol") != SOURCE_SELECTION_PROTOCOL
            or type(value.get("max_sources")) is not int or not 1 <= value["max_sources"] <= 12):
        raise FrameworkError("source_selection_policy_invalid", "Freeze a core-source paper limit between one and twelve")
    return dict(value)


SOURCE_SELECTION_TRANSITION = "source-selection-transition/v2"
SOURCE_TRANSITION_FIELDS = {"protocol", "predecessor_execution_id", "predecessor_config_sha256",
    "predecessor_command_sha256", "expected_control_revision", "round_id", "authorization_id",
    "authorization_sha256", "reason", "topic_budget_revision", "run_budget_limit_microusd"}
SOURCE_TRANSITION_REQUEST_FIELDS = {"predecessor_execution_id", "predecessor_config_sha256",
    "expected_control_revision", "round_id", "source_selection_policy", "authorization_id",
    "authorization_sha256", "reason"}


def _latest_source_policy(conn, identity):
    if not identity or not has_table(conn,"execution_state"):
        return None
    frozen = row(conn, "SELECT e.config_json FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
        "WHERE json_extract(e.config_json,'$.round_id')=? AND json_extract(j.payload,'$.kind')='policy' "
        "AND json_type(e.config_json,'$.source_selection_policy')='object' ORDER BY e.rowid DESC LIMIT 1",(identity,))
    return validate_source_selection_policy(json.loads(frozen["config_json"])["source_selection_policy"]) if frozen else None


def _source_transition_fail(message):
    raise FrameworkError("source_selection_transition_invalid", message)


def _source_transition_command(parent_command, config):
    command=dict(parent_command)
    command["policy_run_id"]="policy-"+digest([SOURCE_SELECTION_TRANSITION,
        config["source_selection_transition"],config["source_selection_policy"]])[:16]
    return command


def validate_source_selection_transition(conn, command, config, *, source=None, budget_microusd=None):
    """Validate the existing R2 submission's exact, explicit paused-parent handoff."""
    marker = config.get("source_selection_transition")
    if not isinstance(marker,dict) or set(marker)!=SOURCE_TRANSITION_FIELDS or marker.get("protocol")!=SOURCE_SELECTION_TRANSITION:
        _source_transition_fail("Use the exact source-selection transition binding")
    if source is not None and source not in {"human","cli"}:
        _source_transition_fail("Source-policy activation requires an explicit human or CLI command")
    if not isinstance(marker["authorization_id"],str) or not marker["authorization_id"].strip():
        _source_transition_fail("The transition needs its explicit user authorization identity")
    for name in ("predecessor_config_sha256","predecessor_command_sha256","authorization_sha256","topic_budget_revision"):
        value=marker[name]
        if not isinstance(value,str) or len(value)!=64 or any(c not in "0123456789abcdef" for c in value):
            _source_transition_fail("The transition must bind exact source and authorization hashes")
    if not isinstance(marker["reason"],str) or not marker["reason"].strip():
        _source_transition_fail("The authorized policy transition needs its recorded reason")
    if type(marker["expected_control_revision"]) is not int or marker["expected_control_revision"]<0:
        _source_transition_fail("Bind the exact paused control revision")
    from ..execution.service import RuntimeService
    from ..execution.retained_liabilities import validated_operation_ids, unresolved
    runtime=RuntimeService(conn)
    parent=runtime.get_execution(marker["predecessor_execution_id"])
    if (not parent or parent["command"].get("kind")!="policy"
            or digest(parent["command"])!=marker["predecessor_command_sha256"]
            or parent["config_sha256"]!=marker["predecessor_config_sha256"]
            or digest(parent["config"])!=parent["config_sha256"]):
        _source_transition_fail("The predecessor command and frozen config must remain exact")
    identity=marker["round_id"]
    if not identity or identity!=active_id(conn) or scope_id(conn)!=identity or parent["config"].get("round_id")!=identity:
        _source_transition_fail("The transition belongs to the exact active scientific round")
    if (parent["status"]!="paused" or parent["desired_control"]!="pause"
            or parent["control_revision"]!=marker["expected_control_revision"]
            or parent["acknowledged_revision"]!=parent["control_revision"] or parent["inflight"]):
        _source_transition_fail("Pause and drain the exact predecessor before this transition")
    owner=row(conn,"SELECT * FROM execution_owner WHERE singleton=1") if has_table(conn,"execution_owner") else None
    if owner and owner.get("owner_id") and (owner.get("expires_at") or 0)>time.time():
        _source_transition_fail("Release the topic coordinator lease before source-policy activation")
    if (parent["config"].get("source_selection_policy") is not None
            or parent["config"].get("source_selection_transition") is not None
            or _latest_source_policy(conn,identity) is not None):
        _source_transition_fail("This scientific round already has a frozen source-selection policy")
    if has_table(conn,"policy_topic_core_records") and row(conn,
            "SELECT 1 FROM policy_topic_core_records WHERE round_id=? AND kind<>'paper_selection' LIMIT 1",(identity,)):
        _source_transition_fail("Existing CoreSet or source-selection work cannot be retroactively narrowed")
    expected=dict(parent["config"])
    expected.update(source_selection_policy=validate_source_selection_policy(config.get("source_selection_policy")),
        source_selection_transition=marker,engineering_predecessor_execution_id=parent["execution_id"])
    if expected["source_selection_policy"] is None or config!=expected:
        _source_transition_fail("Only source selection and its predecessor/authorization binding may change")
    if command!=_source_transition_command(parent["command"],config):
        _source_transition_fail("The successor must have its own deterministically bound Policy run identity")
    if has_table(conn,"policy_runs") and row(conn,"SELECT 1 FROM policy_runs WHERE policy_run_id=?",(command["policy_run_id"],)):
        _source_transition_fail("The successor Policy run identity is already in use")
    budget=runtime.budget()
    run_limit=parent["budget"]["limit_microusd"]
    if (type(marker["run_budget_limit_microusd"]) is not int or marker["run_budget_limit_microusd"]!=run_limit
            or budget_microusd is not None and budget_microusd!=run_limit
            or budget["budget_revision"]!=marker["topic_budget_revision"] or budget["blocked"]
            or budget["available_microusd"] is None or budget["available_microusd"]<0):
        _source_transition_fail("The transition cannot change run or Topic budget authority or liabilities")
    covered=validated_operation_ids(conn,config)
    pending=unresolved(conn,covered=covered,include_not_sent=True)
    if pending:
        _source_transition_fail("Resolve unrelated uncertain operations before transition: "+canonical(pending))
    others=rows(conn,"SELECT s.execution_id,j.status,s.desired_control FROM execution_state s JOIN jobs j "
        "ON j.job_id=s.execution_id WHERE json_extract(s.config_json,'$.round_id')=? "
        "AND json_extract(j.payload,'$.kind')='policy' AND s.execution_id<>? "
        "AND j.status IN ('queued','running','draining','paused','waiting') AND s.desired_control='run'",
        (identity,parent["execution_id"]))
    if others:
        _source_transition_fail("Another execution in this round still has dispatch authority")
    return {"protocol":SOURCE_SELECTION_TRANSITION,"predecessor_execution_id":parent["execution_id"],
        "predecessor_config_sha256":parent["config_sha256"],"predecessor_control_revision":parent["control_revision"],
        "round_id":identity,"predecessor_policy_run_id":parent["command"].get("policy_run_id"),
        "successor_policy_run_id":command["policy_run_id"],"authorization_id":marker["authorization_id"],
        "authorization_sha256":marker["authorization_sha256"],"source_selection_policy":config["source_selection_policy"],
        "topic_budget":budget,"run_budget_limit_microusd":run_limit,"holds_released":False,"budget_granted":False}


def source_selection_transition_preview(conn, request):
    """Pure preview; parsing, model operations and source admission are not triggered."""
    if not isinstance(request,dict) or set(request)!=SOURCE_TRANSITION_REQUEST_FIELDS:
        _source_transition_fail("Specify the exact predecessor, round, revision, policy and authorization")
    from ..execution.service import RuntimeService
    runtime=RuntimeService(conn)
    parent=runtime.get_execution(request["predecessor_execution_id"])
    if not parent:
        _source_transition_fail("The predecessor must already exist")
    marker={key:request[key] for key in SOURCE_TRANSITION_REQUEST_FIELDS-{"source_selection_policy"}}
    marker.update(protocol=SOURCE_SELECTION_TRANSITION,predecessor_command_sha256=digest(parent["command"]),
        topic_budget_revision=runtime.budget()["budget_revision"],
        run_budget_limit_microusd=parent["budget"]["limit_microusd"])
    config={**parent["config"],"source_selection_policy":request["source_selection_policy"],
            "source_selection_transition":marker,"engineering_predecessor_execution_id":parent["execution_id"]}
    command=_source_transition_command(parent["command"],config)
    proof=validate_source_selection_transition(conn,command,config,source="cli",
        budget_microusd=parent["budget"]["limit_microusd"])
    body={"protocol":SOURCE_SELECTION_TRANSITION,"request":request,"command":command,
          "config":config,"budget_microusd":parent["budget"]["limit_microusd"],"proof":proof,
          "model_calls_required":0,"applicable":True}
    return {**body,"preview_id":digest(body)}


def apply_source_selection_transition(conn, proposed, *, idempotency_key, actor="user"):
    """Use Runtime.submit's existing atomic command/control/event transaction."""
    if proposed.get("preview_id")!=digest({key:value for key,value in proposed.items() if key!="preview_id"}):
        _source_transition_fail("The source-policy preview hash changed")
    from ..execution.service import RuntimeService
    runtime=RuntimeService(conn)
    request={"command":proposed["command"],"source":"cli","actor":actor,
             "budget_microusd":proposed["budget_microusd"],"config":proposed["config"]}
    with transaction(conn):
        old=runtime._command(idempotency_key,request)
        if old:
            if not old.get("source_selection_transition"):
                _source_transition_fail("The command did not publish a source-policy handoff")
            return old
        if source_selection_transition_preview(conn,proposed["request"])!=proposed:
            _source_transition_fail("The source-policy preview is stale")
        runtime.submit(proposed["command"],idempotency_key=idempotency_key,source="cli",actor=actor,
            config=proposed["config"],budget_microusd=proposed["budget_microusd"])
        return runtime._command(idempotency_key,request)


def record_source_selection_transition(runtime, proof, successor_id, *, idempotency_key, reason):
    """Called inside Runtime.submit, after validation and before committing its receipt."""
    stopped=runtime.control(proof["predecessor_execution_id"],"stop",
        expected_control_revision=proof["predecessor_control_revision"],
        idempotency_key="source-selection-stop:"+idempotency_key,reason=reason)
    result={**proof,"successor_execution_id":successor_id,"successor_config_sha256":
        runtime.get_execution(successor_id)["config_sha256"],"predecessor_control":stopped}
    runtime._event("source_selection_policy_transition",proof["predecessor_execution_id"],result)
    return result


def source_selection_policy(conn, round_id=None):
    """Read a frozen source-selection rule without changing an earlier execution."""
    identity = scope_id(conn) if round_id is None else round_id
    if not identity or not has_table(conn, "execution_state"):
        return None
    from ..execution.context import current_context
    context = current_context(conn)
    if context:
        owned = row(conn, "SELECT e.config_json,j.payload FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id WHERE e.execution_id=?", (context["execution_id"],))
        if owned:
            config = json.loads(owned["config_json"])
            if config.get("round_id") == identity:
                if "source_selection_policy" in config:
                    return validate_source_selection_policy(config["source_selection_policy"])
                if json.loads(owned["payload"]).get("kind") == "policy":
                    return None
    return _latest_source_policy(conn,identity)

def validate_config(config, *, require_round=False):
    from . import research_scope
    scope = research_scope.validate(config.get("research_scope"))
    source_policy = validate_source_selection_policy(config.get("source_selection_policy"))
    if scope is not None:
        from .search_obligations import CANDIDATE_PROTOCOL
        if config.get('evidence_search_policy') != CANDIDATE_PROTOCOL and (source_policy is None or source_policy["max_sources"] != scope["max_core_sources"]):
            raise FrameworkError('research_round_scope_conflict',
                'Focused research scope must match the frozen core source limit')
        if config.get('evidence_search_policy') != CANDIDATE_PROTOCOL and config.get('max_parallel_tasks') != 3:
            raise FrameworkError('research_round_scope_conflict',
                'Focused research scope freezes three parallel tasks')
    identity = config.get(FIELD)
    if identity is not None and (not isinstance(identity, str) or not identity.startswith('round-')):
        raise FrameworkError('research_round_invalid', 'A round identity must name its exact stored start receipt')
    from .search_obligations import CANDIDATE_PROTOCOL
    if require_round and config.get('evidence_search_policy') in {POLICY, CANDIDATE_PROTOCOL} and not identity:
        raise FrameworkError('research_round_required', 'Start a research round before submitting the new Topic-core Policy')
    return identity


def validate_submission(conn, command, config):
    identity = validate_config(config, require_round=command.get('kind') == 'policy')
    current = active(conn)
    transitioning = bool(config.get('mainline_transition'))
    if transitioning:
        from .mainline_transition import validate_submission as validate_transition
        validate_transition(conn, command, config)
    if command.get('kind') != 'policy':
        if command.get('kind')=='topic_bootstrap' and identity:
            if (not current or identity!=current[FIELD] or processing_scope(conn)!=identity
                    or config.get('processing_policy')!=FRESH_PROCESSING or command.get('request',{}).get('round_id')!=identity
                    or config.get('retained_billing_liabilities')!=current.get('retained_billing_liabilities')):
                raise FrameworkError('research_round_startup_invalid','Fresh startup must retain its exact round authority and original liabilities')
        if current is not None and command.get('kind') in {'research_review', 'research_review_recovery'} and identity != current[FIELD]:
            raise FrameworkError('research_round_changed', 'Review submission must retain the draft round binding')
        return
    if current is not None and identity != current[FIELD]:
        raise FrameworkError('research_round_inactive', 'A new Policy must explicitly bind the active round')
    if identity:
        stored = get(conn, identity)
        if not stored or identity != active_id(conn):
            raise FrameworkError('research_round_invalid', 'Policy round does not match an active stored receipt')
        if stored.get('processing_policy') == FRESH_PROCESSING and not contract_binding(conn,identity):
            raise FrameworkError('research_round_startup_required','Re-run Topic planning and independent startup Audit before Policy')
        if config.get('processing_policy') != stored.get('processing_policy'):
            raise FrameworkError('research_round_processing_invalid','The execution must retain its frozen processing policy')
        if not transitioning and config.get('evidence_search_policy') != effective_policy(conn, identity):
            raise FrameworkError('research_round_policy_conflict', 'The new execution must retain its round search policy')
        from .research_scope import for_policy
        expected_scope = for_policy(stored.get('request', {}).get('research_scope'), config.get('evidence_search_policy'))
        if for_policy(config.get('research_scope'), config.get('evidence_search_policy')) != expected_scope:
            raise FrameworkError('research_round_scope_conflict', 'The execution must retain its exact focused research scope')
        from . import preparation_handoff
        if config.get(preparation_handoff.FIELD) is not None:
            preparation_handoff.parent_binding(conn, config)  # Runtime submit validates the live Gate atomically.
        elif config.get('authorization_scope') != 'research_plan' or config.get('research_tree', {}).get('completion_target') not in {'plan_reviewed','plan_delivered'}:
            raise FrameworkError('research_round_scope_conflict', 'This round authorizes Plan delivery or strict Plan review, without experiment authority')
        frozen_source_policy=_latest_source_policy(conn,identity)
        requested_source_policy=config.get('source_selection_policy')
        if frozen_source_policy is not None and requested_source_policy!=frozen_source_policy:
            _source_transition_fail("New executions must retain the round's frozen source-selection policy")
        if requested_source_policy is not None and frozen_source_policy is None and not config.get('source_selection_transition'):
            older=row(conn,"SELECT 1 FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
                "WHERE json_extract(e.config_json,'$.round_id')=? AND json_extract(j.payload,'$.kind')='policy' LIMIT 1",(identity,))
            if older:
                _source_transition_fail("Activating source selection in an existing round needs an explicit paused-parent transition")
        predecessor = config.get('engineering_predecessor_execution_id')
        if predecessor and execution_round(conn, predecessor) != identity:
            raise FrameworkError('research_round_predecessor_mismatch', 'Engineering continuation stays inside its original scientific round')
        if config.get('retained_billing_liabilities') != stored.get('retained_billing_liabilities'):
            raise FrameworkError('research_round_liability_conflict', 'Carry the exact frozen liability authorization; do not discard or widen it')


def liability_origins(conn, round_id):
    stored = get(conn, round_id)
    if not stored:
        raise FrameworkError('research_round_invalid', 'No stored round authorizes these liabilities')
    return set(stored.get('liability_origin_execution_ids', []))


def _request(value):
    value = json.loads(canonical(value))
    if set(value) - REQUEST_FIELDS:
        raise FrameworkError('research_round_request_invalid', 'Unknown research-round request fields')
    for key in ('expected_topic_contract_version', 'expected_mandate_version', 'reason'):
        if not isinstance(value.get(key), str) or len(value[key].strip()) < 3:
            raise FrameworkError('research_round_request_invalid', 'Explicit current contract, mandate and reason are required')
    value.setdefault('completion_target', 'plan_reviewed')
    if not isinstance(value['completion_target'], str) or value['completion_target'] not in {'plan_reviewed', 'plan_delivered'}:
        raise FrameworkError('research_round_goal_invalid', 'A new Plan round requires plan_reviewed or plan_delivered')
    value.setdefault('expected_round_id', None)
    value.setdefault('predecessor_execution_id', None)
    value.setdefault('expected_control_revision', None)
    from .search_obligations import CANDIDATE_PROTOCOL
    value.setdefault('evidence_search_policy', CANDIDATE_PROTOCOL)
    value.setdefault('research_scope', None)
    value.setdefault('retained_billing_liabilities', None)
    value.setdefault('material_carryover', {'paper_ids': [], 'document_sha256s': []})
    if value['evidence_search_policy'] not in {POLICY, CANDIDATE_PROTOCOL}:
        raise FrameworkError('research_round_policy_invalid', 'New rounds require a supported round-scoped search protocol')
    materials = value['material_carryover']
    if not isinstance(materials, dict) or set(materials) != {'paper_ids', 'document_sha256s'}:
        raise FrameworkError('research_round_material_invalid', 'Carry only explicitly named source papers and staged documents')
    for key, identities in materials.items():
        if not isinstance(identities, list) or any(not isinstance(x, str) or not x for x in identities) or len(set(identities)) != len(identities):
            raise FrameworkError('research_round_material_invalid', 'Material identities must be distinct strings')
        materials[key] = sorted(identities)
    policy=value.get('processing_policy')
    if policy is not None and policy != FRESH_PROCESSING:
        raise FrameworkError('research_round_processing_invalid','Unknown source processing policy')
    if policy == FRESH_PROCESSING:
        if any(materials.values()):
            raise FrameworkError('fresh_derived_carryover_forbidden','Full recomputation may retain original input files, not old derived papers or evidence')
        inputs=value.get('input_document_sha256s')
        if (not isinstance(inputs,list) or len(inputs)!=len(set(inputs)) or
                any(not isinstance(x,str) or len(x)!=64 or any(c not in '0123456789abcdef' for c in x) for x in inputs)):
            raise FrameworkError('research_round_input_invalid','Freeze distinct raw input SHA256 identities')
        value['input_document_sha256s']=sorted(inputs)
        from .atom_evidence import limits
        from . import research_scope
        scope = research_scope.validate(value.get('research_scope'))
        if scope:
            scope = research_scope.for_policy(scope, value['evidence_search_policy'])
            value['research_scope'] = scope
            expected = research_scope.atom_limits(scope)
            if value.get('fresh_search_allowance') is not None and limits(value['fresh_search_allowance']) != expected:
                raise FrameworkError('research_round_scope_conflict',
                    'Focused research scope owns the atom evidence allowance')
            value['fresh_search_allowance'] = expected
        else:
            value['fresh_search_allowance']=limits(value.get('fresh_search_allowance'))
    elif 'input_document_sha256s' in value or 'fresh_search_allowance' in value:
        raise FrameworkError('research_round_processing_invalid','Fresh input/allowance fields require explicit full recomputation')
    if value.get('research_scope') is not None and policy != FRESH_PROCESSING:
        if value['evidence_search_policy'] != CANDIDATE_PROTOCOL:
            raise FrameworkError('research_round_scope_invalid', 'Focused research scope requires fresh-derived processing')
        # Candidate-first rounds use the same frozen scope for topic and atom
        # query allowances without re-deriving a fresh source corpus.
        from . import research_scope
        value['research_scope'] = research_scope.for_policy(
            research_scope.validate(value['research_scope']), value['evidence_search_policy'])
    return value


def _materials(conn, requested):
    result = {'papers': [], 'documents': []}
    from .materials import _database_file, _sha
    database = _database_file(conn)
    for identity in requested['paper_ids']:
        paper = row(conn, 'SELECT paper_id,raw_sha256,raw_path,mode FROM papers WHERE paper_id=?', (identity,))
        if not paper:
            raise FrameworkError('research_round_material_missing', 'A carried source paper is absent')
        source = database.parent / 'blobs' / paper['raw_path'] if database else None
        if source and source.is_file():
            if _sha(source) != paper['raw_sha256']:
                raise FrameworkError('research_round_material_changed', 'A carried paper differs from its stored raw hash')
        elif paper['mode'] == 'live':
            raise FrameworkError('research_round_material_missing', 'The original carried paper bytes are unavailable')
        sections = rows(conn, 'SELECT section_id,text_sha256 FROM sections WHERE paper_id=? ORDER BY ordinal', (identity,))
        result['papers'].append({**paper, 'sections': sections})
    if requested['document_sha256s']:
        from .materials import staged_documents
        documents = {x['document_sha256']: x for x in staged_documents(conn)}
        for identity in requested['document_sha256s']:
            document = documents.get(identity)
            if not document or not document['exists']:
                raise FrameworkError('research_round_material_missing', 'A carried staged document is unavailable')
            from pathlib import Path
            if _sha(Path(document['path'])) != identity:
                raise FrameworkError('research_round_material_changed', 'A staged document differs from its authorized hash')
            result['documents'].append({key: document[key] for key in ('document_sha256', 'title', 'path')})
    return result


def preview(conn, request):
    """Pure CAS-bound proposal; does not initialize tables, grant money or send."""
    from ..execution.service import RuntimeService
    from ..research.service import ResearchService
    from .science import PolicyScienceService
    from ..execution.retained_liabilities import carryover_preview
    request = _request(request)
    service, science, runtime = ResearchService(conn), PolicyScienceService(conn), RuntimeService(conn)
    current, contract, mandate = active(conn), service.current_contract(), science.mandate()
    blockers = []
    if request['expected_round_id'] != (current or {}).get(FIELD):
        blockers.append('research_round_changed')
    if request['expected_topic_contract_version'] != (contract or {}).get('version_id'):
        blockers.append('research_round_contract_changed')
    if request['expected_mandate_version'] != (mandate or {}).get('mandate_version'):
        blockers.append('research_round_mandate_changed')
    states = runtime.executions()
    from ..execution.context import current_context
    context = current_context(conn) or {}
    own = next((x for x in states if x['execution_id'] == context.get('execution_id') and x['command'].get('kind') == 'research_round_start' and x['config'].get('mode') == 'local'), None)
    relevant = [x for x in states if not own or x['execution_id'] != own['execution_id']]
    if any(x['inflight'] or x['status'] in {'running', 'draining'} or (x.get('worker') or {}).get('lease_valid') for x in relevant):
        blockers.append('research_round_not_quiescent')
    latest = row(conn, "SELECT s.execution_id FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id WHERE json_extract(j.payload,'$.kind')='policy' ORDER BY j.rowid DESC LIMIT 1")
    predecessor = runtime.get_execution(request['predecessor_execution_id']) if request['predecessor_execution_id'] else None
    if latest:
        if not predecessor or predecessor['execution_id'] != latest['execution_id']:
            blockers.append('research_round_predecessor_mismatch')
    elif request['predecessor_execution_id']:
        blockers.append('research_round_predecessor_mismatch')
    if predecessor and (predecessor['control_revision'] != request['expected_control_revision'] or predecessor['status'] not in {'completed', 'failed', 'stopped', 'paused', 'waiting'}):
        blockers.append('research_round_predecessor_changed')
    if not latest and has_table(conn, 'research_versions') and row(conn, 'SELECT 1 FROM research_versions LIMIT 1'):
        blockers.append('research_round_unbound_history')
    bootstrap_receipt = None
    if not latest:
        from types import SimpleNamespace
        from .bootstrap import _saved_manifest
        for candidate in reversed(states):
            if candidate['command'].get('kind') != 'topic_bootstrap' or candidate['status'] != 'completed':
                continue
            startup_request = candidate['command'].get('request', {})
            try:
                manifest = _saved_manifest(SimpleNamespace(conn=conn), service, startup_request['idempotency_key'], startup_request, candidate)
                if manifest.get('status') == 'bootstrapped' and manifest.get('contract_version') == (contract or {}).get('version_id'):
                    bootstrap_receipt = {'execution_id':candidate['execution_id'],'manifest_sha256':digest(manifest),
                        'planner_job_id':manifest['planner_job_id'],'audit_job_id':manifest['audit_job_id']}
                    break
            except (FrameworkError, KeyError, ValueError, TypeError):
                continue
        if bootstrap_receipt is None:
            blockers.append('bootstrap_required')
    retention = carryover_preview(conn, request.get('retained_billing_liabilities'), predecessor['execution_id'] if predecessor else None)
    blockers.extend(x['code'] for x in retention['blocking_reasons'])
    budget = runtime.budget()
    if not budget['initialized'] or budget['blocked'] or budget['available_microusd'] is None or budget['available_microusd'] < 0:
        blockers.append('research_round_budget_unavailable')
    materials = _materials(conn, request['material_carryover'])
    heads = rows(conn, 'SELECT artifact_id,version_id FROM research_heads ORDER BY artifact_id')
    from ..research.policy import PLAN_POLICY, active_policy
    from ..research.rubrics import descriptor as rubric_descriptor
    from .author_review import ROUTING, active as author_review_active
    body = {'protocol': PROTOCOL, 'request': request, 'previous_round_id': (current or {}).get(FIELD),
        'review_policy_version':PLAN_POLICY, 'author_review_routing':ROUTING,
        'rubric_policy':rubric_descriptor(),
        'previous_review_policy_version':active_policy(conn),
        'previous_author_review_routing':ROUTING if author_review_active(conn) else None,
        'topic_contract_version': (contract or {}).get('version_id'), 'mandate_version': (mandate or {}).get('mandate_version'),
        'predecessor': {key: predecessor[key] for key in ('execution_id', 'status', 'desired_control', 'control_revision', 'config_sha256')} if predecessor else None,
        'materials': materials, 'material_manifest_sha256': digest(materials), 'head_bindings_sha256': digest(heads),
        'bootstrap_receipt': bootstrap_receipt,
        'previous_selection': service.current_selection(), 'previous_focus': science.focus(),
        'topic_budget': budget, 'liability_origin_execution_ids': retention['origin_execution_ids'],
        'retained_hold_microusd': retention['retained_hold_microusd'],
        'blocking_reasons': list(dict.fromkeys(blockers)), 'budget_granted': False, 'model_calls_required': 0,
        'science_inheritance': 'sources_only', 'execution_authorized': False}
    if request.get('processing_policy') == FRESH_PROCESSING:
        originals=_materials(conn,{'paper_ids':[],'document_sha256s':request['input_document_sha256s']})['documents']
        body.update(processing_policy=FRESH_PROCESSING,original_inputs=originals,
                    original_inputs_sha256=digest(originals),fresh_search_allowance=request['fresh_search_allowance'],
                    science_inheritance='raw_inputs_only',startup_required=True)
    body[FIELD] = 'round-' + digest({k: v for k, v in body.items() if k != 'blocking_reasons'})[:32]
    body['applicable'] = not blockers
    return {**body, 'preview_id': digest(body)}


def _initialize(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS policy_research_rounds (round_id TEXT PRIMARY KEY,idempotency_key TEXT NOT NULL UNIQUE,request_sha256 TEXT NOT NULL,data_json TEXT NOT NULL,created_at TEXT NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS policy_research_round_tree (round_id TEXT PRIMARY KEY,config_json TEXT NOT NULL,cursor_json TEXT NOT NULL)')
    for op in ('UPDATE', 'DELETE'):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_policy_research_rounds_{op.lower()} BEFORE {op} ON policy_research_rounds BEGIN SELECT RAISE(ABORT,'immutable research round'); END")


def start(conn, proposed, *, idempotency_key, execution_context):
    """Append one new scientific scope under an actual local, zero-send command."""
    from ..execution.context import current_context
    from ..execution.service import RuntimeService
    from .science import PolicyScienceService
    from .science_models import design_actions, MandatePolicy
    if not isinstance(idempotency_key, str) or not idempotency_key:
        raise FrameworkError('research_round_request_invalid', 'An idempotency key is required')
    command_hash = digest(proposed)
    if has_table(conn, 'policy_research_rounds'):
        old = row(conn, 'SELECT request_sha256,data_json FROM policy_research_rounds WHERE idempotency_key=?', (idempotency_key,))
        if old:
            if old['request_sha256'] != command_hash:
                raise FrameworkError('idempotency_conflict', 'The round command cannot change its original preview')
            return json.loads(old['data_json'])
    if scope_id(conn) != active_id(conn):
        raise FrameworkError('research_round_read_only', 'Historical read contexts cannot start a new round')
    context = current_context(conn) or {}
    if not context.get('local') or context.get('execution_id') != execution_context.get('execution_id'):
        raise FrameworkError('research_round_authority_invalid', 'Round adoption requires its actual local command scope')
    runtime = RuntimeService(conn)
    execution = runtime.assert_local_publish(context['execution_id'], context['control_revision'])
    if execution['command'].get('kind') != 'research_round_start':
        raise FrameworkError('research_round_authority_invalid', 'This command does not authorize a new research round')
    if proposed.get('preview_id') != digest({k: v for k, v in proposed.items() if k != 'preview_id'}):
        raise FrameworkError('stale_snapshot', 'Round preview hash is invalid')
    with transaction(conn):
        actual = preview(conn, proposed['request'])
        if actual != proposed:
            raise FrameworkError('stale_snapshot', 'Round inputs changed; create a new preview')
        if not actual['applicable']:
            raise FrameworkError('research_round_blocked', canonical(actual['blocking_reasons']))
        _initialize(conn)
        science = PolicyScienceService(conn)
        previous = science.mandate()
        policy = {k: previous[k] for k in MandatePolicy.model_fields if k in previous}
        policy.update(round_id=actual[FIELD], evidence_search_policy=actual['request']['evidence_search_policy'], require_supplementary_search=True,
            authorization_scope='research_plan', research_tree={'protocol':'priority-dfs/v1','completion_target':actual['request']['completion_target']},
            allowed_actions=list(design_actions(policy.get('idea_portfolio'))), allowed_artifact_kinds=['idea','method','proposal','experiment_plan'],
            target_stage='experiment_plan', active=True)
        policy.pop('plan_proposal_version_id', None)
        policy.pop('preparation_plan_version_id', None)
        adopted = ({'mandate_version':None} if actual.get('processing_policy')==FRESH_PROCESSING else
            science._save_mandate({**policy, 'topic_contract_version': actual['topic_contract_version'],
            'round_start': {'protocol':PROTOCOL,'round_id':actual[FIELD],'preview_id':actual['preview_id'],
                'execution_id':execution['execution_id'],'budget_granted':False}}, previous['mandate_version']))
        stamp_time = now()
        result = {**actual, 'created_at': stamp_time, 'mandate_version': adopted['mandate_version'],
            'previous_mandate_version': previous['mandate_version'], 'start_execution_id': execution['execution_id'],
            'evidence_search_policy': actual['request']['evidence_search_policy'], 'retained_billing_liabilities': actual['request']['retained_billing_liabilities'],
            'idempotency_key':idempotency_key}
        conn.execute('INSERT INTO policy_research_rounds VALUES(?,?,?,?,?)', (result[FIELD],idempotency_key,command_hash,canonical(result),stamp_time))
        config = {**policy['research_tree'], 'authorization_scope':'research_plan','execution_id':None,'round_id':result[FIELD]}
        cursor = {'revision':0,'active_branch_id':None,'status':'selecting','states':{},'priority':{},'final_version_id':None}
        conn.execute('INSERT INTO policy_research_round_tree VALUES(?,?,?)',(result[FIELD],canonical(config),canonical(cursor)))
        science._receipt('research-round:'+idempotency_key, {'preview_id':actual['preview_id'],'round_id':result[FIELD]}, result)
        return result


def scoped_job(conn, job_id):
    if active_id(conn) is None:
        return True
    saved = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))
    return bool(saved and execution_round(conn, saved['execution_id']) == scope_id(conn))


def scoped_step(conn, step):
    if active_id(conn) is None:
        return True
    run = step.get('policy_run_id')
    if not run and step.get('step_id'):
        saved = row(conn, 'SELECT policy_run_id FROM policy_steps WHERE step_id=?', (step['step_id'],))
        run = (saved or {}).get('policy_run_id')
    saved = row(conn, 'SELECT execution_id FROM policy_runs WHERE policy_run_id=?', (run,)) if run else None
    return bool(saved and execution_round(conn, saved['execution_id']) == scope_id(conn))


def filter_collection(conn, collection, values):
    if active_id(conn) is None:
        return values
    identity = scope_id(conn)
    if collection == 'executions':
        return [x for x in values if x.get('config', {}).get(FIELD) == identity]
    if collection == 'policy_steps':
        return [x for x in values if scoped_step(conn, x)]
    if collection in {'outcomes', 'strategy_windows'}:
        return [x for x in values if x.get(FIELD) == identity]
    if identity is None:
        first = list_rounds(conn)[0]['created_at']
        return [x for x in values if x.get('created_at', '') < first]
    if collection == 'gaps':
        return [x for x in values if allows_gap(conn,x['gap_id'],round_id=identity)]
    if collection == 'evidence':
        return [x for x in values if allows_evidence(conn, x['evidence_id'],round_id=identity)]
    if collection in {'sources', 'sections'}:
        return [x for x in values if allows_paper(conn, x['paper_id'],round_id=identity)]
    if collection == 'search_history':
        return [x for x in values if scoped_job(conn, x['job_id'])]
    if collection == 'literature_hits':
        hit_ids = {x['hit_id'] for x in rows(conn, "SELECT DISTINCT h.value AS hit_id FROM jobs j JOIN execution_state e ON e.execution_id=j.execution_id, json_each(j.result,'$.hit_ids') h WHERE j.kind='scout_query' AND json_extract(e.config_json,'$.round_id')=? AND j.result IS NOT NULL", (identity,))}
        return [x for x in values if x['hit_id'] in hit_ids or x.get('admitted_paper_id') and allows_paper(conn, x['admitted_paper_id'],round_id=identity)]
    return values


def project_observation(conn, view):
    if active_id(conn) is None:
        return view
    result = dict(view)
    identity = scope_id(conn)
    record = get(conn, identity)
    result['round_id'] = identity
    result['research_round'] = ({k: record[k] for k in ('round_id','previous_round_id','created_at','evidence_search_policy','material_manifest_sha256','science_inheritance')} if record else {'round_id':None,'historical':True})
    result['recent_steps'] = [x for x in result.get('recent_steps', []) if scoped_step(conn, x)]
    result['source_pending'] = [x for x in result.get('source_pending', []) if scoped_job(conn, x.get('job_id'))]
    result['evidence_assessments'] = [x for x in result.get('evidence_assessments', []) if scoped_job(conn, x.get('job_id'))]
    from ..research.service import ResearchService
    research = ResearchService(conn)
    result['technical_pending'] = [x for x in result.get('technical_pending', []) if version_round(research.get_version(x.get('version_id'))) == identity]
    pending = []
    for item in result.get('output_pending', []):
        operation = row(conn, 'SELECT job_id FROM execution_operations WHERE operation_id=?', (item.get('operation_id'),))
        if operation and scoped_job(conn, operation['job_id']):
            pending.append(item)
    result['output_pending'] = pending
    if result.get('runtime'):
        result['runtime'] = {**result['runtime'], 'executions': filter_collection(conn, 'executions', result['runtime'].get('executions', []))}
    if record:
        inputs = record.get('original_inputs',[]) if record.get('processing_policy')==FRESH_PROCESSING else record['materials']['documents']
        documents = {x['document_sha256'] for x in inputs}
        result['staged_documents'] = [x for x in result.get('staged_documents', []) if x['document_sha256'] in documents]
        if record.get('processing_policy')==FRESH_PROCESSING:
            result['research_round'].update(processing_policy=FRESH_PROCESSING,
                original_input_count=len(inputs),derived_material_reuse=False,
                startup_required=contract_binding(conn,identity) is None)
    return result


def bind_startup_contract(conn, *, round_id, contract_version, execution_id, planner_job_id, audit_job_id):
    """Bind a fresh contract only to its two original independently captured calls."""
    from ..execution.context import require_job
    from ..execution.service import RuntimeService
    from ..research.service import ResearchService, contract_payload
    from .bootstrap import startup_role_result, StartupAudit
    from ..topic.planner import TopicPlanner
    current=get(conn,round_id)
    if not current or round_id!=active_id(conn) or processing_scope(conn)!=round_id:
        raise FrameworkError('research_round_inactive','Only the active fresh round can publish its startup contract')
    owned=require_job(conn,audit_job_id,publish=True)
    execution=RuntimeService(conn).get_execution(execution_id)
    if (owned['execution_id']!=execution_id or execution['command'].get('kind')!='topic_bootstrap'
            or execution['config'].get('round_id')!=round_id or execution['command'].get('request',{}).get('round_id')!=round_id):
        raise FrameworkError('research_round_startup_invalid','The contract requires its actual round-owned startup command')
    planned,plan_request=startup_role_result(conn,execution,planner_job_id,'planner')
    reviewed,audit_request=startup_role_result(conn,execution,audit_job_id,'audit')
    audit=StartupAudit.model_validate(reviewed)
    if audit.verdict!='approve':
        raise FrameworkError('research_round_startup_rejected','Independent startup approval is required')
    proposed=json.loads(audit_request['user'])
    request=execution['command']['request']
    brief=TopicPlanner(None,min_papers=request['min_papers'],max_papers=request['max_papers']).parse(planned).model_copy(update={'topic':request['topic']})
    contract=ResearchService(conn)._contract(contract_version)
    if (proposed.get('brief')!=brief.model_dump(mode='json') or
            contract_payload(proposed['plan'])!=contract['payload'] or
            proposed.get('user_topic')!=execution['command']['request']['topic']):
        raise FrameworkError('research_round_startup_mismatch','The approved contract must come from the original new planner and audit')
    value={'round_id':round_id,'contract_version':contract_version,'contract_sha256':contract['content_hash'],
           'execution_id':execution_id,'planner_job_id':planner_job_id,'audit_job_id':audit_job_id,
           'planner_result_sha256':digest(planned),'audit_result_sha256':digest(reviewed),'created_at':now()}
    with transaction(conn):
        conn.execute('CREATE TABLE IF NOT EXISTS policy_research_round_contracts (round_id TEXT PRIMARY KEY,data_json TEXT NOT NULL)')
        for op in ('UPDATE','DELETE'):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_round_contract_{op.lower()} BEFORE {op} ON policy_research_round_contracts BEGIN SELECT RAISE(ABORT,'immutable round startup binding'); END")
        previous=contract_binding(conn,round_id)
        if previous:
            if {k:v for k,v in previous.items() if k!='created_at'}!={k:v for k,v in value.items() if k!='created_at'}:
                raise FrameworkError('research_round_startup_conflict','A round has one exact startup contract binding')
            return previous
        conn.execute('INSERT INTO policy_research_round_contracts VALUES(?,?)',(round_id,canonical(value)))
    return value
