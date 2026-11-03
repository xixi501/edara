"""An appended assessment never refreshes a saved author task or its sources."""
from copy import deepcopy
import pytest

from edara.framework.execution.store import now
from edara.framework.policy.authoring import author_payload
from edara.framework.policy.technical_recovery import _author_assessment_progress
from tests.framework.test_output_correction import env
from tests.framework.test_plan_resource_references import packet, value


@pytest.mark.parametrize('change', [None, 'source', 'mandate', 'old_assessment', 'missing_job', 'unfinished', 'unsent', 'other_action'])
def test_only_additive_assessment_progress_preserves_exact_sent_author_material(env, change):
    db,client,responses,sent,_=env
    responses.append(value());author_payload(db,client,packet(),job_id='origin',kind='experiment_plan')
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        ('assessment','fixture','policy_assess_evidence','research','running' if change=='unfinished' else 'done','{}',now()))
    db.conn.commit()
    before={'research':{'snapshot_token':'unchanged'},'mandate':{'mandate_version':'same'},
            'evidence_bindings':{'e1':'exact'},'evidence_assessments':[{'job_id':'old','assessments':['retained negative']} ]}
    after=deepcopy(before);after['evidence_assessments'].append({'job_id':'absent' if change=='missing_job' else 'assessment','assessments':['new negative']})
    if change=='source':after['evidence_bindings']['e1']='different'
    elif change=='mandate':after['mandate']['mandate_version']='different'
    elif change=='old_assessment':after['evidence_assessments'][0]['assessments']=[]
    decision={'action':'review_version' if change=='other_action' else 'author_artifact','artifact_kind':'experiment_plan'}
    original=list(db.conn.iterdump())
    assert _author_assessment_progress(db.conn,'unsent' if change=='unsent' else 'origin',decision,before,after) is (change is None)
    assert list(db.conn.iterdump())==original and len(sent)==1
