from m4_native_fixture import Extension
from test_proposal_rubrics_native import run_native_rubrics


def test_all_m4_features_topic_to_first_decision_and_offline_replay(tmp_path,monkeypatch,request):
    import os
    run_native_rubrics(tmp_path,monkeypatch,request,extension=Extension(),seed=os.environ.get('EDARA_P222_M4_SEED'))
