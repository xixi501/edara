"""Both native topics exercise the prospective consumer and explicit Subject schedule."""
import pytest
from test_full_input_native import test_complete_native_design as run_design


@pytest.mark.parametrize('topic,revise',[('correction',False),('concentration',True)])
def test_joint_design_to_durable_boundary(tmp_path,monkeypatch,request,topic,revise):
    run_design(tmp_path,monkeypatch,request,topic,revise,joint=True)
