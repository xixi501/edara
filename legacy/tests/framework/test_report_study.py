"""Negative and result-informed studies remain faithfully visible in real PDFs."""
import asyncio
import json
import os
from pathlib import Path
import pytest
from edara.framework.experiments.study_service import StudyJobService
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.report_delivery import export_delivery
from edara.framework.reporting.export import verify_bundle
from test_study_integration import make_study, finish


@pytest.mark.parametrize('profile,disclosure', [('report_negative','negative'),('report_exploratory','exploratory')])
def test_study_report_real_calculation_compile_and_zero_send_restore(tmp_path,profile,disclosure):
    environment=os.environ.get('EDARA_REPORT_COMPILER_ENV')
    if not environment: pytest.skip('Real report compilation requires explicit prepared Tectonic resources')
    repo=make_study(tmp_path,profile)
    calls,jobs=AsyncCalls(repo),StudyJobService(repo)
    try:
        output=finish(repo,calls,jobs)
        assert not output.get('failures'),output.get('failures')
        assert output['observation']['stopped']
        snapshot=repo.inspect('report_snapshot')[-1]
        assert any(d['kind']==disclosure for d in snapshot['disclosures'])
        assert any(b['kind']=='quantity' for b in snapshot['basis'])
        detailed=[b for b in snapshot['basis'] if b['kind']=='quantity' and b['data']['unit_id'] is not None]
        assert detailed
        for basis in detailed:
            analysis=next(a for a in repo.inspect('analysis') if a['artifact_id']==basis['data']['analysis_id'])
            unit=next(u for u in analysis['data']['units'] if u['unit_id']==basis['data']['unit_id'])
            assert unit[basis['data']['key']]==basis['data']['value']
        assert repo.inspect('report_review')[-1]['draft']['review']['verdict']=='accepted'
        before=[(r['operation_id'],r['send_count'],r['cost_microusd']) for r in calls.rows()]
        delivered=export_delivery(repo,tmp_path/'delivery',json.loads(Path(environment).read_bytes()))
        assert delivered['manifest']['delivery_status']=='complete'
        directory=Path(delivered['directory'])
        assert verify_bundle(directory)
        assert list(directory.rglob('report.pdf'))
        restrictions=[v for p in (directory/'restricted-dependencies').glob('*.json') for v in json.loads(p.read_bytes())]
        assert restrictions
        for resource in restrictions:
            assert not (directory/'blobs'/(resource['content']['sha256']+'.json')).exists()
        again=export_delivery(repo,tmp_path/'delivery',json.loads(Path(environment).read_bytes()))
        assert again==delivered
        asyncio.run(run(repo,calls,jobs,resume=True))
        assert before==[(r['operation_id'],r['send_count'],r['cost_microusd']) for r in calls.rows()]
    finally:
        if jobs.backend is not None: jobs.backend.close()
