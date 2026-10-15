"""Operator-supplied PDFs and explicit initial-material provenance."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator

from .contracts import Contract


class UserPaper(Contract):
    reference_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    path: str = Field(min_length=1)
    authors: tuple[str, ...] = ()
    doi: str | None = None
    arxiv_id: str | None = None
    version: str | None = None
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class PapersManifest(Contract):
    schema_version: Literal["edara.user-papers/v1"] = "edara.user-papers/v1"
    documents: tuple[UserPaper, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_references(self):
        if len({paper.reference_id for paper in self.documents}) != len(self.documents):
            raise ValueError("User paper reference IDs must be unique")
        return self


class MaterialProtocol(Contract):
    initial_materials: Literal["retrieved", "user_provided"] = "retrieved"
    supplemental_search: bool = True
    required_reference_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def unique_required(self):
        if len(set(self.required_reference_ids)) != len(self.required_reference_ids):
            raise ValueError("Required paper IDs must be unique")
        if self.initial_materials != "user_provided" and self.required_reference_ids:
            raise ValueError("Required imports need user-provided initial materials")
        if self.initial_materials == "retrieved" and not self.supplemental_search:
            raise ValueError("Disabling retrieval requires explicit user-provided initial materials")
        return self
