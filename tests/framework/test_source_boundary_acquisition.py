"""A parsed download can precede publication of the scientific admission."""
import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.ingest import ingest_paper
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.scout import boundary
from edara.framework.scout.db import ensure_schema
from tests.framework.test_output_execution import db


@pytest.mark.parametrize('fault',[None,'hash','url','date','forbidden','missing_event','unfinished'])
def test_prepublication_source_requires_exact_completed_acquisition(db,tmp_path,fault):
    ensure_schema(db)
    title='Verified public source';url='https://public.invalid/source.pdf'
    rule={'protocol':boundary.VERSION,'cutoff_date':'2024-12-31',
        'forbidden_identity_hashes':boundary.identity_hashes({'title':title if fault=='forbidden' else 'Hidden target'}),
        'seed_document_sha256s':['0'*64]}
    db.execute("INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,dedupe_key,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",('hit','query','fixture','source',title,'[]',
        '2025' if fault=='date' else '2023',url,'Abstract','pending','unique','2026-01-01'))
    db.conn.commit()
    path=tmp_path/'source.md';path.write_text('# Source\n\nThe controlled method tests a mechanism with a fixed comparison.')
    with execution_scope(db,kind='fixture',budget_microusd=100_000) as execution:
        source=start_job(db,kind='source',phase='scout',payload={'hit_id':'hit'})
        with job_scope(db,source):
            download=start_job(db,kind='admission_download',phase='scout',payload={'url':url})
            receipt={'protocol':'public-source-http/v1','pdf_validated':True,'classification':'downloaded',
                'hit_id':'hit','job_id':download,'execution_id':execution['execution_id'],
                'content_sha256':'f'*64 if fault=='hash' else hashlib.sha256(path.read_bytes()).hexdigest(),
                'requested_url':'https://public.invalid/other.pdf' if fault=='url' else url,
                'final_url':url,'redirects':[]}
            if fault!='missing_event':db.event('scout','public_source_http_receipt',download,receipt)
            if fault!='unfinished':finish_job(db,download,result={'path':str(path),'public_source_receipt':receipt})
            paper=ingest_paper(db,tmp_path,path,title=title).info.paper_id
            assert db.fetchone("SELECT admitted_paper_id FROM scout_hits WHERE hit_id='hit'")[0] is None
            if fault:
                with pytest.raises(FrameworkError) as error:boundary.require_paper(db.conn,paper,rule)
                assert error.value.code=='source_boundary_rejected'
            else:
                boundary.require_paper(db.conn,paper,rule)
                assert db.fetchone("SELECT admitted_paper_id FROM scout_hits WHERE hit_id='hit'")[0] is None
