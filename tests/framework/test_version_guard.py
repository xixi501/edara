from __future__ import annotations

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p3.guard import require_allow_new_version
from edara.framework.p3.cli import main as p3_main
from edara.framework.flow.cli import main as flow_main


def test_version_guard_requires_explicit_flag():
    with pytest.raises(FrameworkError) as error:
        require_allow_new_version(False)
    assert error.value.code == "new_version_blocked"
    require_allow_new_version(True)


def test_p3_new_proposal_is_blocked_without_flag(tmp_path):
    code = p3_main(["run", "--workspace", str(tmp_path), "--mode", "fake", "--new-proposal"])
    assert code == 2


def test_flow_new_p3_is_blocked_without_flag(tmp_path):
    code = flow_main(["run", "--workspace", str(tmp_path), "--mode", "fake", "--new-p3"])
    assert code == 2
