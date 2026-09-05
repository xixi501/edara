import hashlib
import json
import pytest
from edara.agent.store_v2 import StateStoreError
from evaluation.native_proposal import judge_input,score_response
from test_arac_proposal_rules import _judge_payload


def test_native_judge_remains_isolated_and_reports_unverified_accessibility(tmp_path):
    proposal='Evidence one.\nUse DatasetA.\n'
    packet=dict(status='ready',state_ref={'fixture':'synthetic'},proposal=proposal,
        proposal_sha256=hashlib.sha256(proposal.encode()).hexdigest(),retrieved_titles=['Paper Alpha','paper-alpha'])
    for name,text in {'GivenTopic-Inspiration.md':'Public topic','IdeaDetails.md':'EVALUATOR_ONLY_SENTINEL',
        'principle.md':'\n'.join(f'## Principle {i}: Principle\nDefinition' for i in range(1,6))}.items():
        (tmp_path/name).write_text(text,encoding='utf-8')
    (tmp_path/'Benchmark.json').write_text('{}',encoding='utf-8')
    request=judge_input(packet,tmp_path)
    assert 'EVALUATOR_ONLY_SENTINEL' in request['prompt']
    assert 'EVALUATOR_ONLY_SENTINEL' not in json.dumps(packet)
    scored=score_response(packet,_judge_payload(proposal,'full'),
        dict(paper_filename='fixture',reference_count=2,references=['Paper Alpha','Paper Beta']))
    assert scored['related_work']['score']==2.5
    assert scored['total'] is None and scored['verified_subtotal']==32.5
    assert scored['benchmark_accessibility']['status']=='not_run'
    with pytest.raises(StateStoreError,match='differs'):
        judge_input(packet|{'proposal':'altered'},tmp_path)
