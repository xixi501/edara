import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import ResourceScope, WorkerDraft


def test_contracts_reject_live_and_author_acceptance():
    with pytest.raises(ValidationError):
        ResourceScope(provider_mode="live")
    with pytest.raises(ValidationError):
        WorkerDraft(kind="design", condition="supported", text="draft",
                    source_ids=(), accepted=True)
