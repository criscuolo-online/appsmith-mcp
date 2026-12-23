"""Read-only execution policy for Appsmith workflows.

Running a workflow runs its queries, so a run is allowed only when every query of the workflow
passes the same read-only policy as `execute_queries`. The workflow's JS cannot reach a datasource
without a query, so JS collections and JS actions are not assessed."""

from dataclasses import dataclass, field
from typing import Any, Mapping

from appsmith_mcp.defaults import WORKFLOW_QUERY_REQUEST_TYPES
from appsmith_mcp.execution_policy import assess_query_action

# Plugin package of the workflow queries (docs/workflows-probe-findings.md (e)).
WORKFLOW_PLUGIN_PACKAGES = frozenset({"workflow-plugin"})
# Request types (docs/workflows-probe-findings.md (i)). The *_APPROVAL_REQUESTS names are the ones the
# editor bundle used before; they are kept so an older query is still recognised.
WORKFLOW_READ_REQUEST_TYPES = frozenset({WORKFLOW_QUERY_REQUEST_TYPES["get_requests"], "GET_APPROVAL_REQUESTS"})
WORKFLOW_RESOLVE_REQUEST_TYPES = frozenset({WORKFLOW_QUERY_REQUEST_TYPES["resolve_requests"],
                                            "RESOLVE_APPROVAL_REQUESTS"})
# Workflow queries that run no other workflow: the approval request a workflow makes (every new
# workflow has one; ASSIGN_REQUEST is the editor bundle's name for it) and reading requests.
WORKFLOW_SAFE_REQUEST_TYPES = frozenset({"APPROVAL_REQUEST", "ASSIGN_REQUEST"}) | WORKFLOW_READ_REQUEST_TYPES
# Workflow queries that run a workflow (start it, or resume a waiting run): that workflow is checked too.
WORKFLOW_RUN_REQUEST_TYPES = frozenset({WORKFLOW_QUERY_REQUEST_TYPES["trigger"]}) | WORKFLOW_RESOLVE_REQUEST_TYPES


@dataclass(frozen=True)
class WorkflowDecision:
    allowed: bool
    blocking: list[dict] = field(default_factory=list)
    message: str = ""


def _is_js(action: Mapping[str, Any]) -> bool:
    return str(action.get("pluginType") or "").upper() == "JS"


def _form_value(action: Mapping[str, Any], key: str) -> Any:
    entry = ((action.get("actionConfiguration") or {}).get("formData") or {}).get(key)
    return entry.get("data") if isinstance(entry, dict) else None


def _is_workflow_query(action: Mapping[str, Any]) -> bool:
    return str(action.get("pluginPackageName") or "").strip().lower() in WORKFLOW_PLUGIN_PACKAGES


def _literal_id(value: Any) -> str | None:
    return value if isinstance(value, str) and value and "{{" not in value else None


def nested_workflow_ids(actions: list[Mapping[str, Any]]) -> list[str]:
    """Ids of the workflows that the workflow's queries start or resume (literal ids only)."""
    out = []
    for action in actions:
        target = _literal_id(_form_value(action, "workflowId"))
        if (_is_workflow_query(action) and _form_value(action, "requestType") in WORKFLOW_RUN_REQUEST_TYPES
                and target and target not in out):
            out.append(target)
    return out


def _workflow_query_reason(action: Mapping[str, Any], checked: Mapping[str, str | None]) -> str | None:
    kind = _form_value(action, "requestType")
    if kind in WORKFLOW_SAFE_REQUEST_TYPES:
        return None
    if kind not in WORKFLOW_RUN_REQUEST_TYPES:
        return f"it is a workflow query of an unknown kind ({kind}), which may run another workflow"
    target = _literal_id(_form_value(action, "workflowId"))
    if not target:
        return "it runs a workflow that is only known when it runs"
    if target not in checked:
        return f"it runs workflow {target}, whose queries are not checked"
    return checked[target] and f"it runs workflow {target}, which is blocked: {checked[target]}"


def assess_workflow_actions(actions: list[Mapping[str, Any]],
                            checked: Mapping[str, str | None] | None = None) -> WorkflowDecision:
    """Allow the run only when each non-JS action of the workflow is read-only. A query that runs
    another workflow passes only when `checked` maps that workflow's id to None (it was assessed
    and allowed); a reason there blocks it."""
    blocking = []
    for action in actions:
        if _is_js(action):
            continue
        if _is_workflow_query(action):
            reason = _workflow_query_reason(action, checked or {})
            if reason is None:
                continue
        else:
            decision = assess_query_action(action)
            if decision.allowed:
                continue
            reason = decision.reason
        blocking.append({"id": action.get("id"), "name": action.get("name"), "reason": reason})
    if not blocking:
        return WorkflowDecision(True)
    names = ", ".join(str(b["name"]) for b in blocking)
    noun = "query" if len(blocking) == 1 else "queries"
    verb = "is" if len(blocking) == 1 else "are"
    reasons = "; ".join(str(b["reason"]) for b in blocking)
    return WorkflowDecision(
        False,
        blocking,
        f"Workflow not run: {noun} {names} {verb} not read-only ({reasons}). Only workflows whose "
        "queries all pass the read-only policy can be run by the MCP.",
    )
