import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import ResourceScope, WorkerDraft


def test_contracts_require_explicit_modes_and_reject_author_acceptance():
    assert ResourceScope().provider_mode == "fake"
    assert ResourceScope(provider_mode="live").provider_mode == "live"
    with pytest.raises(ValidationError):
        ResourceScope(provider_mode="unknown")
    with pytest.raises(ValidationError):
        WorkerDraft(kind="design", condition="supported", text="draft",
                    source_ids=(), accepted=True)
