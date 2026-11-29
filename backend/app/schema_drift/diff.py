"""Schema baseline comparison.

Schema JSON format (stored in datasets.schema and schema_baselines.schema)::

    {"columns": [{"name": "age", "type": "integer", "nullable": true, "position": 4}, ...]}

Renames are never applied automatically. A removed/added pair is reported as a *candidate* only
with the evidence that supports it (same position, same type, similar name).
"""

from __future__ import annotations

import difflib
from typing import Any

WIDENING = {
    ("integer", "float"),
    ("categorical", "string"),
    ("date", "string"),
    ("boolean", "string"),
    ("integer", "string"),
    ("float", "string"),
}


def _index(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in schema.get("columns", [])}


def compare_schemas(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    base, cur = _index(baseline), _index(current)
    added = [n for n in cur if n not in base]
    removed = [n for n in base if n not in cur]
    type_changes, null_changes, unchanged = [], [], []
    for name in (n for n in cur if n in base):
        b, c = base[name], cur[name]
        changed = False
        bt, ct = b.get("type"), c.get("type")
        if bt != ct and "empty" not in (bt, ct):
            type_changes.append({"column": name, "from": bt, "to": ct, "compatible": (bt, ct) in WIDENING})
            changed = True
        bn, cn = b.get("nullable"), c.get("nullable")
        if bn is not None and cn is not None and bn != cn:
            null_changes.append(
                {
                    "column": name,
                    "from": "nullable" if bn else "required",
                    "to": "nullable" if cn else "required",
                    "direction": "nullable_to_required" if bn else "required_to_nullable",
                }
            )
            changed = True
        if not changed:
            unchanged.append(name)

    rename_candidates = []
    for r in removed:
        for a in added:
            evidence = []
            if base[r].get("type") == cur[a].get("type"):
                evidence.append("same_type")
            if base[r].get("position") is not None and base[r].get("position") == cur[a].get("position"):
                evidence.append("same_position")
            similarity = difflib.SequenceMatcher(None, r.lower(), a.lower()).ratio()
            if similarity >= 0.6:
                evidence.append("similar_name")
            if len(evidence) >= 2:
                rename_candidates.append(
                    {
                        "from": r,
                        "to": a,
                        "evidence": evidence,
                        "name_similarity": round(similarity, 3),
                        "confidence": "medium" if len(evidence) == 2 else "high",
                    }
                )
    return {
        "added_columns": added,
        "removed_columns": removed,
        "unexpected_fields": added,
        "rename_candidates": rename_candidates,
        "type_changes": type_changes,
        "nullability_changes": null_changes,
        "unchanged_columns": unchanged,
        "has_drift": bool(added or removed or type_changes or null_changes),
        "summary": {
            "added": len(added),
            "removed": len(removed),
            "type_changes": len(type_changes),
            "nullability_changes": len(null_changes),
            "unchanged": len(unchanged),
        },
    }


def schema_from_profile(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "columns": [
            {"name": c["name"], "type": c["inferred_type"], "nullable": c["null_count"] > 0, "position": c["position"]}
            for c in profile["columns"]
        ]
    }
