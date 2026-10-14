"""A complete frozen report directory contains locations, never evidence bodies."""
from ..domain.reporting import ReportSnapshot


def report_directory(snapshot: ReportSnapshot | dict) -> dict:
    snapshot = ReportSnapshot.model_validate(snapshot)
    directory = snapshot.model_dump(mode="json")
    directory["basis"] = []
    for basis in snapshot.basis:
        entry = basis.model_dump(mode="json", exclude={"data"})
        if basis.kind == "quantity":
            entry["quantity"] = {name: basis.data.get(name) for name in ("key", "unit_id", "analysis_id")}
        directory["basis"].append(entry)
    return directory
