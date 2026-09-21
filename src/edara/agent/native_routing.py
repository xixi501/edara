from __future__ import annotations

from .capability_routing import CapabilityRoutingContext
from .contracts import canonical_json_bytes
from .plan_state import read_plan
from .research_workspace_v2 import ResearchArtifactReadView
from .store_v2 import ObjectRef, StateReadView, StateStoreError
from .task_state import read_task_root

class NativeRoutingState:
    __slots__ = ("__view",)

    def __init__(self, view: StateReadView):
        self.__view = view

    @property
    def view(self) -> StateReadView:
        return self.__view

    @property
    def source_manifest(self):
        return self.__view.source_manifest

    def read_object(self, reference, *, expected_kind=None, expected_schema=None):
        ref = reference if isinstance(reference, ObjectRef) else ObjectRef.parse(reference)
        if ((expected_kind is not None and ref.kind != expected_kind)
                or (expected_schema is not None and ref.object_schema != expected_schema)):
            raise StateStoreError("Routing reference kind or schema differs.")
        return self.__view.read_object(ref)

    def read_capsule_bytes(self, reference):
        ref = ObjectRef.parse(reference)
        root = read_task_root(self.__view)
        if reference not in root["initial_input_capsules"]:
            raise StateStoreError("Routing input is not a declared task input.")
        return canonical_json_bytes(self.__view.read_object(ref))

    def head_projection(self):
        records = {name: [ref.as_dict() for _, ref in self.__view.references(name)]
                   for name in ("action_attempts", "claims", "evidence", "pivot_cases")}
        records["action_attempts"].sort(key=lambda ref: (
            self.read_object(ref)["source_state_ref"]["sequence"], self.read_object(ref)["attempt_index"]))
        return {"state_ref": self.__view.state_ref.as_dict(), "records": records}

    def validate_context(self, context: CapabilityRoutingContext):
        if (context.head != self.head_projection() or context.plan != read_plan(self.__view)
                or context.task_root != read_task_root(self.__view)):
            raise StateStoreError("Native routing inputs mix different fixed states.")


def native_routing_context(view: StateReadView, *, staged_refs=()) -> CapabilityRoutingContext:
    plan = read_plan(view)
    if plan is None:
        raise StateStoreError("Native research routing lacks its plan.")
    reader = NativeRoutingState(view)
    return CapabilityRoutingContext(plan=plan, head=reader.head_projection(), task_root=read_task_root(view),
                                    store=reader, workspace=ResearchArtifactReadView(view, staged_refs=staged_refs))
