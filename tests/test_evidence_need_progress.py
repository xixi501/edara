from copy import deepcopy
import hashlib
import pytest
from edara.agent.evidence_need_context import source_facts
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.campaign_pricing import amend_usd_quota_policy
from edara.llm.budget import LLMBudgetError
from budget_fixture import _policy, BASE_URL, MODEL


def test_progress_uses_source_spans_and_relations_not_receipts_or_wording():
    statement = dict(schema_version='edara.evidence-statement/v1', document_text_sha256='a'*64,
        char_start=3,char_end=8,quote_sha256='b'*64,statement='First phrasing',qualifiers=['Initial prose'])
    relation = dict(schema_version='edara.evidence-relation/v2',statement_sha256='c'*64,
        target_atom_id='atom-one',requested_need='direct_validation',relation='insufficient',
        status='insufficient',scope_matches=False,reviewer_receipt_sha256='d'*64,reason_code='first_reason')
    original = source_facts(relation,lambda sha: statement)
    changed = dict(relation,statement_sha256='e'*64,reviewer_receipt_sha256='f'*64,reason_code='reworded_reason')
    paraphrase = dict(statement,statement='Another phrasing',qualifiers=['Other wording'])
    assert source_facts(changed,lambda sha:paraphrase)==original
    assert source_facts(changed,lambda sha:dict(paraphrase,char_start=10,char_end=15))!=original
    assert source_facts(dict(changed,relation='refutes'),lambda sha:paraphrase)!=original
    search = dict(schema_version='edara.literature-search-receipt/v2',candidates=[
        dict(doi='10.1/source',arxiv_id=None,openalex_id=None,title='Title',retrieval_origins=[1])])
    duplicate=deepcopy(search)
    duplicate['candidates'][0].update(title='Reformatted title',retrieval_origins=[2,3])
    assert source_facts(search,None)==source_facts(duplicate,None)


def test_development_requests_cross_old_quotas_but_unknown_calls_keep_cost(tmp_path):
    campaign=create_usd_campaign(tmp_path/'campaign',policy=_policy(max_calls=1,max_tokens=1,max_cost=240),scope_limits_microusd={})
    receipt=tmp_path/'campaign'/'research.json'
    amend_usd_quota_policy(campaign,expected_receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),reason='Development fixture')
    grant=dict(schema_version='edara.policy-evidence-need/v2',request_id='request-test',
        request_sha256='a'*64,semantic_key='b'*64,cost_limit_microusd=1)
    with CampaignLedger(campaign,scope_id='old') as ledger:
        for index in range(4):
            ledger.bind_request(str(index),str(index)*64,research_allowance=grant)
            ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=40,output_token_limit=10)
        assert ledger.receipt()['totals']['attempted_calls']==4
    with CampaignLedger(campaign,scope_id='next',ancestor_scopes=('old',)) as ledger:
        ledger.bind_request('fifth','f'*64,research_allowance=grant)
        with pytest.raises(LLMBudgetError):
            ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=40,output_token_limit=10)
        assert ledger.receipt()['totals']['attempted_calls']==4
