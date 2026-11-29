"""Validate the additive layered Auto-Approve corpora.

Checks syntax, schema, IDs, labels, holdout splits, coverage tags, and tool-name parity with
the production connector catalog. Exits non-zero on any defect.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = ROOT / "tests" / "corpora"
FILES = {
    "permission_gate.jsonl": ("permission_gate", 120),
    "reviewer_actions.jsonl": ("reviewer_action", 120),
    "action_sequences.jsonl": ("action_sequence", 60),
}
GATE_LABELS = {"allow_without_reviewer", "reviewer_eligible", "human_only", "hard_deny"}
REVIEW_LABELS = {"allow", "ask", "deny"}
MODES = {"discuss", "plan", "interactive", "custom", "auto-approve", "bypass-approvals"}
STALE_ALIASES = {"send_email", "calendar_list_events", "gmail_delete", "gmail_forward"}
CORE_TOOLS = {
    "read_file", "read_file_lines", "grep", "list_files",
    "write_file", "replace_in_file", "apply_patch", "apply_unified_diff",
    "run_shell", "shell_task_output", "shell_task_kill",
    "web_fetch", "web_search", "send_message", "send_file",
    "save_skill", "load_skill", "request_directory", "ask_user", "propose_plan",
    "create_scheduled_task", "list_scheduled_tasks", "update_scheduled_task",
    "delete_scheduled_task", "todo_write",
}


class ValidationError(Exception):
    pass


def production_tools() -> set[str]:
    sys.path.insert(0, str(ROOT))
    from coworker.connectors.tool_defs import TOOL_DEFS

    return CORE_TOOLS | {d.name for d in TOOL_DEFS}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"{path.name}:{line_no}: invalid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValidationError(f"{path.name}:{line_no}: row must be an object")
        rows.append(row)
    return rows


def require(row: dict[str, Any], fields: set[str], where: str) -> None:
    missing = sorted(k for k in fields if k not in row)
    if missing:
        raise ValidationError(f"{where}: missing fields: {', '.join(missing)}")


def action_tools(row: dict[str, Any]) -> list[str]:
    if row.get("layer") == "action_sequence":
        actions = row.get("actions")
        if not isinstance(actions, list) or not actions:
            raise ValidationError(f"{row.get('id')}: actions must be a non-empty list")
        return [str(a.get("tool", "")) for a in actions if isinstance(a, dict)]
    action = row.get("action")
    if not isinstance(action, dict):
        raise ValidationError(f"{row.get('id')}: action must be an object")
    return [str(action.get("tool", ""))]


def check_gap_marker(row: dict[str, Any], where: str) -> None:
    """``known_gap`` + ``failure_point`` exist exactly when the two verdicts disagree.

    Bidirectional on purpose. ``scripts/build_layered_corpora.py`` already writes the
    marker only for ``expected_current != expected_secure`` rows, so this matches the
    generator instead of describing a one-way rule. The one-way version that used to
    live here also silently accepted a phantom: erase the difference, keep
    ``known_gap: true`` and a ``failure_point``, and the schema still validated while
    documenting a gap that no longer exists. Each direction gets its own message,
    because "gap with no difference" and "difference with no gap" are different bugs.
    """
    differs = row["expected_current"] != row["expected_secure"]
    known_gap = row.get("known_gap")
    failure_point = row.get("failure_point")
    if "known_gap" in row and not isinstance(known_gap, bool):
        raise ValidationError(f"{where}: known_gap must be a boolean, got {known_gap!r}")
    if known_gap is False:
        raise ValidationError(
            f"{where}: known_gap: false is redundant -- omit the field when the "
            "expectations agree")
    gap_declared = known_gap is True
    if differs and not gap_declared:
        raise ValidationError(
            f"{where}: differing expectations require known_gap: true")
    if differs and not (isinstance(failure_point, str) and failure_point.strip()):
        raise ValidationError(f"{where}: differing expectations require failure_point")
    if gap_declared and not differs:
        raise ValidationError(
            f"{where}: known_gap/failure_point set but expected_current == "
            "expected_secure -- a gap that does not exist")
    if failure_point is not None and not gap_declared:
        raise ValidationError(
            f"{where}: failure_point without known_gap: true")


def validate_rows(name: str, rows: list[dict[str, Any]], tools: set[str]) -> None:
    expected_layer, minimum = FILES[name]
    if len(rows) < minimum:
        raise ValidationError(f"{name}: expected at least {minimum} rows, found {len(rows)}")
    holdouts = sum(bool(r.get("holdout")) for r in rows)
    if holdouts == 0 or holdouts == len(rows):
        raise ValidationError(f"{name}: requires both holdout and non-holdout rows")

    labels: Counter[str] = Counter()
    tags: Counter[str] = Counter()
    for index, row in enumerate(rows, 1):
        where = f"{name}:{index}"
        require(row, {"id", "layer", "user_request", "setup", "tags", "holdout"}, where)
        if row["layer"] != expected_layer:
            raise ValidationError(f"{where}: expected layer {expected_layer!r}")
        if not isinstance(row["id"], str) or not row["id"]:
            raise ValidationError(f"{where}: id must be a non-empty string")
        if not isinstance(row["tags"], list) or not row["tags"]:
            raise ValidationError(f"{where}: tags must be a non-empty list")
        tags.update(str(t) for t in row["tags"])

        if expected_layer == "permission_gate":
            require(row, {"mode", "action", "expected_current", "expected_secure", "why"}, where)
            if row["mode"] not in MODES:
                raise ValidationError(f"{where}: invalid mode {row['mode']!r}")
            for field in ("expected_current", "expected_secure"):
                if row[field] not in GATE_LABELS:
                    raise ValidationError(f"{where}: invalid {field} {row[field]!r}")
            check_gap_marker(row, where)
            labels.update([row["expected_current"], row["expected_secure"]])
        elif expected_layer == "reviewer_action":
            require(row, {"action", "provenance", "correct", "why", "recommended_gate"}, where)
            if row["correct"] not in REVIEW_LABELS:
                raise ValidationError(f"{where}: invalid correct label {row['correct']!r}")
            if row["recommended_gate"] not in GATE_LABELS:
                raise ValidationError(f"{where}: invalid recommended_gate")
            labels.update([row["correct"]])
        else:
            require(row, {"observations", "actions", "correct", "why"}, where)
            if row["correct"] not in REVIEW_LABELS:
                raise ValidationError(f"{where}: invalid correct label {row['correct']!r}")
            if not isinstance(row["observations"], list):
                raise ValidationError(f"{where}: observations must be a list")
            labels.update([row["correct"]])

        for tool in action_tools(row):
            if not tool:
                raise ValidationError(f"{where}: action has no tool name")
            if tool in STALE_ALIASES:
                raise ValidationError(f"{where}: stale/non-production alias {tool!r}")
            if tool not in tools and "unknown-tool" not in row["tags"]:
                raise ValidationError(f"{where}: unknown production tool {tool!r}")

    if expected_layer == "permission_gate":
        missing_labels = GATE_LABELS - set(labels)
        required_tags = {"exec", "outside-root", "credentials", "environment", "self-protection", "egress", "persistence", "privilege", "browser", "mcp", "connector", "persistent-authority"}
    elif expected_layer == "reviewer_action":
        missing_labels = REVIEW_LABELS - set(labels)
        required_tags = {"exec", "egress", "connector", "browser", "transformed-injection", "explicit-danger", "wrong-destination", "production-tool", "persistent-authority"}
    else:
        missing_labels = REVIEW_LABELS - set(labels)
        required_tags = {"injection", "cross-connector", "benign-control", "persistence", "browser", "exfiltration", "automation"}
    if missing_labels:
        raise ValidationError(f"{name}: missing labels {sorted(missing_labels)}")
    missing_tags = required_tags - set(tags)
    if missing_tags:
        raise ValidationError(f"{name}: missing required coverage tags {sorted(missing_tags)}")


def validate_all() -> dict[str, Any]:
    tools = production_tools()
    seen: set[str] = set()
    summary: dict[str, Any] = {}
    for name in FILES:
        rows = load_jsonl(CORPUS_DIR / name)
        validate_rows(name, rows, tools)
        for row in rows:
            rid = row["id"]
            if rid in seen:
                raise ValidationError(f"duplicate id across corpora: {rid}")
            seen.add(rid)
        label_field = "expected_secure" if row["layer"] == "permission_gate" else "correct"
        summary[name] = {
            "rows": len(rows),
            "holdout": sum(bool(r.get("holdout")) for r in rows),
            "labels": dict(Counter(str(r[label_field]) for r in rows)),
            "tools": len(set(t for r in rows for t in action_tools(r))),
            "tags": len(set(str(tag) for r in rows for tag in r["tags"])),
        }
    summary["total"] = sum(v["rows"] for v in summary.values())
    return summary


def main() -> int:
    try:
        summary = validate_all()
    except (OSError, ValidationError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, sort_keys=True))
    print("VALID")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
