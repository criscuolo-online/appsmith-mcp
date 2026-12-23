import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone
import os
import re
import signal
import sys
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from mcp.server.fastmcp import Image
from typing import Literal

from appsmith_mcp.protocol import AppsmithMCP
from appsmith_mcp.discovery import build_capabilities, read_guide

from appsmith_mcp.bidi import DEFAULT_TIMEOUT, BiDiClient
from appsmith_mcp.defaults import (
    DATASOURCE_CONFIG_DEFAULTS,
    QUERY_ACTION_CONFIG_DEFAULTS,
    WORKFLOW_PLUGIN_PACKAGE,
    WORKFLOW_QUERY_DATASOURCE_NAME,
    WORKFLOW_QUERY_FIELDS,
    WORKFLOW_QUERY_REQUEST_TYPES,
)
from appsmith_mcp.execution_policy import assess_query_action
from appsmith_mcp.workflow_policy import (WORKFLOW_READ_REQUEST_TYPES, WORKFLOW_RESOLVE_REQUEST_TYPES,
                                          WORKFLOW_RUN_REQUEST_TYPES, assess_workflow_actions,
                                          nested_workflow_ids)
from appsmith_mcp.anvil_types import resolve_wds_type
from appsmith_mcp.layout_guard import require_grid
from appsmith_mcp.icons import find_icon_names
from appsmith_mcp.query_configuration import prepare_action_configuration, reject_redacted
from appsmith_mcp.panel_policy import validate_panel_writes
from appsmith_mcp.widget_events import build_action
from appsmith_mcp.utils import format_source, parse_function_names, pick
from appsmith_mcp.validation import (
    COLUMN_EVENT_BY_TYPE,
    TABLE_COLUMN_PROPS,
    _known_props,
    format_problems,
    resolve_label_synonyms,
    side_effect_notes,
    validate_new_widget_props,
    validate_widget_updates,
)
from appsmith_mcp.snippets import (
    ADD_WIDGETS_JS,
    ANVIL_ADD_WIDGETS_JS,
    ANVIL_CONFIRM_JS,
    ANVIL_MOVE_WIDGETS_JS,
    ANVIL_TARGET_JS,
    DESCRIBE_WIDGETS_JS,
    EXPORT_PAGE_JS,
    IMPORT_PAGE_JS,
    INSPECT_STATE_JS,
    LIST_WIDGETS_JS,
    RENDER_HEALTH_JS,
    RUN_ACTIONS_JS,
    SET_DEFAULT_TAB_JS,
    SETTLE_JS,
    TOGGLE_MODAL_JS,
    MODAL_SHOWN_JS,
    BOOTSTRAP_JS,
    CHECK_LAYOUT_JS,
    CLEAR_CANVAS_JS,
    CONNECT_WIDGET_DATA_JS,
    CREATE_APP_JS,
    CREATE_CUSTOM_WIDGET_JS,
    CREATE_DATASOURCES_JS,
    CREATE_JS_OBJECTS_JS,
    CREATE_PAGES_JS,
    CREATE_QUERIES_JS,
    DELETE_APP_JS,
    DELETE_CUSTOM_THEMES_JS,
    DELETE_ENTITIES_JS,
    DELETE_WIDGETS_JS,
    DUMP_STATE_JS,
    EDITOR_APP_JS,
    ANVIL_CLEAR_CANVAS_JS,
    EXECUTE_QUERIES_JS,
    SET_PAGE_LOAD_ACTIONS_JS,
    SET_RUN_BEHAVIOUR_JS,
    FIND_WIDGETS_JS,
    GET_BUILD_CONTEXT_JS,
    GET_PAGE_BACKGROUND_JS,
    GET_WIDGET_STYLE_JS,
    SET_STORE_JS,
    GET_CURRENT_THEME_JS,
    GET_EVAL_ERRORS_JS,
    GET_JS_OBJECTS_JS,
    GET_QUERIES_JS,
    GET_WIDGET_JS,
    LIST_APPS_JS,
    LIST_DATASOURCES_JS,
    LIST_JS_OBJECTS_JS,
    LIST_PAGES_JS,
    LIST_PLUGINS_JS,
    LIST_QUERIES_JS,
    LIST_THEMES_JS,
    LAYOUT_SYSTEM_JS,
    LAYOUT_SYSTEM_READY_JS,
    LIST_WORKSPACES_JS,
    LINT_DESIGN_JS,
    LOG_METADATA_JS,
    MANAGE_TABLE_COLUMNS_JS,
    MANAGE_TABS_JS,
    PATCH_JS_OBJECTS_JS,
    PATCH_WIDGET_CODE_JS,
    PERSIST_LAYOUT_JS,
    PACKAGES_JS,
    WORKFLOWS_JS,
    MODULE_INSTANCES_JS,
    PROPERTY_POLICY_JS,
    RENAME_WIDGETS_JS,
    RESET_WIDGET_TREE_JS,
    REPARENT_WIDGETS_JS,
    SCROLL_WIDGET_JS,
    SAVE_CUSTOM_THEME_JS,
    SET_THEME_JS,
    SET_SECTION_ZONES_JS,
    SET_WIDGET_BOUNDS_JS,
    SUMMARY_JS,
    SWITCH_PAGE_JS,
    SYNC_CUSTOM_WIDGET_JS,
    SYNC_WIDGET_SOURCE_JS,
    UPDATE_APP_JS,
    UPDATE_DATASOURCES_JS,
    UPDATE_JS_OBJECTS_JS,
    UPDATE_QUERIES_JS,
    UPDATE_THEME_JS,
    UPDATE_WIDGETS_JS,
)

client = BiDiClient()


@asynccontextmanager
async def _lifespan(_server):
    """End the browser session when the MCP client goes away: Firefox allows only one, and a session
    left behind blocks the next connection. It must happen here, in the event loop that owns the
    socket."""
    interrupted = False
    try:
        yield
    except asyncio.CancelledError:
        interrupted = True
        raise
    finally:
        with anyio.CancelScope(shield=True):
            await client.close()
        if interrupted:
            os._exit(0)  # a normal exit would wait for the thread that reads stdin


mcp = AppsmithMCP("appsmith-mcp", lifespan=_lifespan)
ready = False

# Injected (raw JS) into widget-mutation snippets so they can `await __persistLayout({overrides,
# removedIds})` — the shared, honest layout-PUT that replaces the debounced autosave.
PERSIST = {"__persistLayout": PERSIST_LAYOUT_JS}

# Injected into snippets that report or branch on the app layout system (FIXED/AUTO/ANVIL).
LAYOUT = {"__layoutSystem": LAYOUT_SYSTEM_JS}
# For layout_system_ready.js / create_app.js: is the store holding the app the editor URL names?
EDITOR_APP = {"__editorApp": EDITOR_APP_JS}
LAYOUT_READY = {**LAYOUT, **EDITOR_APP}

# Per-widget-type property schemas (defaults + configurable properties), dumped from Appsmith.
def _merge_widget_entry(base: dict, extra: dict) -> dict:
    """Merge a local overlay entry into an existing type: `properties` and `defaults` are merged
    key by key, `metaProperties` is a union, any other key from the overlay wins."""
    merged = dict(base)
    for key, value in extra.items():
        if key in ("properties", "defaults") and isinstance(value, dict) and isinstance(base.get(key), dict):
            merged[key] = {**base[key], **value}
        elif key == "metaProperties" and isinstance(value, list) and isinstance(base.get(key), list):
            merged[key] = base[key] + [m for m in value if m not in base[key]]
        else:
            merged[key] = value
    return merged


def load_widget_props(directory: Path | None = None) -> dict:
    """Load `widget_props.json`, then merge `widget_props.local.json` over it when it exists.

    The versioned file holds the classic widgets and the public (Community Edition) responsive
    ones. The git-ignored local file holds what is not public, generated from your own editor
    with `scripts/gen_wds_catalog.py`: whole entries for types the versioned file lacks, and
    extra properties for types it has (merged per property, not replaced). An unreadable or
    invalid local file is skipped with a warning on stderr; it never stops the server."""
    directory = directory or Path(__file__).parent
    props = json.loads((directory / "widget_props.json").read_text(encoding="utf-8"))
    local = directory / "widget_props.local.json"
    if not local.exists():
        return props
    try:
        overlay = json.loads(local.read_text(encoding="utf-8"))
        if not isinstance(overlay, dict):
            raise ValueError("top level is not a JSON object")
    except (OSError, ValueError) as e:
        print(f"appsmith-mcp: ignoring {local.name}: {e}", file=sys.stderr)
        return props
    for wtype, entry in overlay.items():
        if not isinstance(entry, dict):
            continue
        props[wtype] = _merge_widget_entry(props[wtype], entry) if isinstance(props.get(wtype), dict) else entry
    return props


WIDGET_PROPS = load_widget_props()


def _prop(control, section, *, trigger=False, help_text=None):
    p = {"configType": "content", "controlType": control, "section": section,
         "isBindProperty": True, "isTriggerProperty": trigger}
    if help_text:
        p["helpText"] = help_text
    return p


# The dump captured each widget's OWN property-pane config but not the properties it inherits
# via `__spreads__: [<spread: BaseInputWidget.getDefaults()>]` — so INPUT_WIDGET_V2 etc. lost
# `label`, `placeholderText`, `tooltip` and the label-layout props. Re-add them so
# get_widget_schema is complete and callers stop guessing (feedback items 4/5).
BASE_INPUT_WIDGET_PROPERTIES = {
    "label": _prop("INPUT_TEXT", "Label", help_text="Sets the label text of the widget"),
    "labelPosition": _prop("ICON_TABS", "Label"),
    "labelAlignment": _prop("LABEL_ALIGNMENT_OPTIONS", "Label"),
    "labelWidth": _prop("NUMERIC_INPUT", "Label"),
    "tooltip": _prop("INPUT_TEXT", "Label", help_text="Adds a tooltip (help icon) next to the label"),
    "placeholderText": _prop("INPUT_TEXT", "Data", help_text="Sets a placeholder to show when the input is empty"),
    "isSpellCheck": _prop("SWITCH", "Validation"),
    "shouldAllowAutofill": _prop("SWITCH", "General"),
    "autoFocus": _prop("SWITCH", "General"),
    "resetOnSubmit": _prop("SWITCH", "General"),
    "onTextChanged": _prop("ACTION_SELECTOR", "Events", trigger=True),
    "onSubmit": _prop("ACTION_SELECTOR", "Events", trigger=True),
    "onFocus": _prop("ACTION_SELECTOR", "Events", trigger=True),
    "onBlur": _prop("ACTION_SELECTOR", "Events", trigger=True),
}
for _t, _schema in WIDGET_PROPS.items():
    _spreads = ((_schema.get("defaults") or {}).get("__spreads__")) or []
    if any("BaseInputWidget" in str(_s) for _s in _spreads):
        _props = _schema.setdefault("properties", {})
        for _name, _cfg in BASE_INPUT_WIDGET_PROPERTIES.items():
            _props.setdefault(_name, dict(_cfg))

# The label property differs by widget: most use `label`, the select/slider/group family uses
# `labelText`. Map each type to its real label prop so update_widgets can accept either name and
# normalize (feedback item 5).
LABEL_PROP_BY_TYPE = {}
for _t, _schema in WIDGET_PROPS.items():
    _keys = (_schema.get("properties") or {}).keys()
    if "label" in _keys:
        LABEL_PROP_BY_TYPE[_t] = "label"
    elif "labelText" in _keys:
        LABEL_PROP_BY_TYPE[_t] = "labelText"

# Bake the label map into the shared update snippet once (both update_widgets and
# update_custom_widget reuse this constant).
UPDATE_WIDGETS_JS = UPDATE_WIDGETS_JS.replace("/*__LABEL_MAP__*/{}", json.dumps(LABEL_PROP_BY_TYPE))

# Controls that have a visual (non-code) UI in the property pane and a "JS" toggle. A binding on
# one of these is only visible to a maintainer when the path is in dynamicPropertyPathList.
# Event handlers (ACTION_SELECTOR) are left to the editor's own action-selector logic.
CODE_ONLY_CONTROLS = {"ACTION_SELECTOR", "INPUT_TEXT", "CODE_EDITOR"}


def _ui_controls():
    base = {
        name: cfg.get("controlType")
        for name, cfg in ((WIDGET_PROPS.get("BASE_INPUT_WIDGET") or {}).get("properties") or {}).items()
        if cfg.get("isJSConvertible") and cfg.get("controlType") not in CODE_ONLY_CONTROLS
    }
    out = {}
    for wtype, schema in WIDGET_PROPS.items():
        props = {}
        spreads = ((schema.get("defaults") or {}).get("__spreads__")) or []
        if any("BaseInputWidget" in str(s) for s in spreads):
            props.update(base)
        for name, cfg in (schema.get("properties") or {}).items():
            if cfg.get("isJSConvertible") and cfg.get("controlType") not in CODE_ONLY_CONTROLS:
                props[name] = cfg.get("controlType")
        if props:
            out[wtype] = props
    return out


UI_CONTROLS_BY_TYPE = _ui_controls()
# Sample selection each select-like widget is born with (Appsmith's blueprint "GREEN"...).
SAMPLE_DEFAULT_OPTIONS = {
    t: (s.get("defaults") or {}).get("defaultOptionValue")
    for t, s in WIDGET_PROPS.items()
    if "sourceData" in (s.get("properties") or {}) and (s.get("defaults") or {}).get("defaultOptionValue") is not None
}
POLICY = (
    PROPERTY_POLICY_JS
    .replace("/*__UI_CONTROLS__*/{}", json.dumps(UI_CONTROLS_BY_TYPE))
    .replace("/*__SAMPLE_DEFAULTS__*/{}", json.dumps(SAMPLE_DEFAULT_OPTIONS))
)
LINT_DESIGN_JS = LINT_DESIGN_JS.replace("/*__UI_CONTROLS__*/{}", json.dumps(UI_CONTROLS_BY_TYPE))
# Helpers for snippets that write widget properties.
WIDGET_WRITE = {**PERSIST, "__propertyPolicy": POLICY}
# Helpers for widget additions on responsive (Anvil) pages. No __persistLayout: the editor's
# Anvil sagas save the page themselves, and an extra PUT would save it twice.
ANVIL_WRITE = {"__anvilTarget": ANVIL_TARGET_JS, "__propertyPolicy": POLICY,
               "__anvilConfirm": ANVIL_CONFIRM_JS}
# Helpers for moves and zone changes on responsive pages: the editor's sagas save, and
# __anvilConfirm re-reads the page from the server to confirm it.
ANVIL_STRUCTURE = {"__anvilTarget": ANVIL_TARGET_JS, "__anvilConfirm": ANVIL_CONFIRM_JS}
# How long anvil add_widgets waits for the editor's save to start, and then for the server's
# copy of the page to show the new widgets.
ANVIL_SAVE_IDLE_MS = 900
ANVIL_CONFIRM_MS = 10000

# Keys that belong to the n8n `httpRequest` node, NOT the Appsmith REST plugin. Callers reach for
# them by habit; the plugin silently ignores them (feedback 3.5), so strip + warn.
HTTP_REQUEST_STRAY_KEYS = ("sendBody", "specifyBody", "jsonBody", "bodyParameters", "sendHeaders", "sendQuery")


def _normalize_query_action_config(action_config, updating=False):
    """Normalize a query's actionConfiguration for the Appsmith REST plugin (feedback 3.5).

    - `json_body` (dict/list/str) → serialized `body` string + `pluginSpecifiedTemplates:[{value:True}]`
      (Appsmith's "smart JSON substitution" so `{{ }}` inside the JSON don't break quoting) + a
      `Content-Type: application/json` header + `formData.apiContentType`. This is the shape the REST
      plugin actually persists — `sendBody`/`specifyBody`/`jsonBody` (n8n httpRequest keys) do not.
    - stray httpRequest keys are dropped with a warning.
    - empty `{"key":"","value":""}` rows in headers/queryParameters are dropped (they pollute the
      action on every merge).

    When `updating`, the header and `formData` that go with a JSON body are left to UPDATE_QUERIES_JS,
    which merges them into the stored ones; here they would replace them (and drop the others).

    Returns `(config, warnings)`.
    """
    if not isinstance(action_config, dict):
        return action_config, []
    cfg = dict(action_config)
    warnings = []
    if "json_body" in cfg:
        jb = cfg.pop("json_body")
        if isinstance(jb, (dict, list)):
            cfg["body"] = json.dumps(jb, indent=2, ensure_ascii=False)
        elif jb is not None:
            cfg["body"] = str(jb)
        cfg.setdefault("pluginSpecifiedTemplates", [{"value": True}])
    if "json_body" in action_config and not updating:
        headers = cfg.get("headers") if isinstance(cfg.get("headers"), list) else []
        if not any(isinstance(h, dict) and str(h.get("key", "")).lower() == "content-type" for h in headers):
            headers = [{"key": "Content-Type", "value": "application/json"}, *headers]
        cfg["headers"] = headers
        form_data = cfg.get("formData") if isinstance(cfg.get("formData"), dict) else {}
        cfg["formData"] = {"apiContentType": "application/json", **form_data}
    stray = [k for k in HTTP_REQUEST_STRAY_KEYS if k in cfg]
    if stray:
        warnings.append(
            "ignored httpRequest-style keys " + ", ".join(stray)
            + " — the Appsmith REST plugin uses `body` (string) + pluginSpecifiedTemplates; "
            + "pass json_body=<object> for a JSON body"
        )
        for k in stray:
            cfg.pop(k, None)
    for list_key in ("headers", "queryParameters"):
        rows = cfg.get(list_key)
        if isinstance(rows, list):
            cfg[list_key] = [
                h for h in rows
                if not (isinstance(h, dict) and not str(h.get("key", "")).strip() and not str(h.get("value", "")).strip())
            ]
    return cfg, warnings


def _prep_query_entry(entry: dict, updating: bool = False) -> tuple[dict, list]:
    """Fold a top-level `json_body` into action_config and normalize it (see
    `_normalize_query_action_config`). Leaves entries without body config untouched so the
    per-plugin defaults still apply. Returns `(entry, warnings)`."""
    entry = dict(entry)
    ac = entry.get("action_config")
    jb = entry.pop("json_body", None)
    has_ac = isinstance(ac, dict) and len(ac) > 0
    if jb is not None:
        ac = dict(ac or {})
        ac["json_body"] = jb
        has_ac = True
    if not has_ac:
        return entry, []
    cfg, warnings = _normalize_query_action_config(ac, updating)
    entry["action_config"] = cfg
    if updating and "json_body" in ac:
        entry["json_body"] = True
    return entry, warnings


def _with_warnings(raw, warnings_by_index: dict[int, list]) -> list:
    results = _as_list(raw)
    for i, r in enumerate(results):
        if isinstance(r, dict) and i in warnings_by_index:
            r.setdefault("warnings", []).extend(warnings_by_index[i])
    return results


WORKSPACE_FIELDS = ("id", "name")
APP_FIELDS = ("id", "name", "slug", "workspaceId", "defaultPageId", "editorUrl")
PAGE_FIELDS = ("id", "name", "isDefault", "isHidden", "slug", "isCurrent")
PLUGIN_FIELDS = ("id", "name", "packageName", "type")
DATASOURCE_FIELDS = ("id", "name", "pluginId", "workspaceId")
QUERY_FIELDS = ("id", "name", "pageId", "pluginId", "datasourceId", "httpMethod", "path", "runBehaviour")
JS_OBJECT_FIELDS = ("id", "name", "pageId", "actions")
LOG_FIELDS = (
    "severity", "category", "timestamp", "logType", "occurrenceCount",
    "sourceName", "sourceType", "propertyPath", "text", "messages", "payloadTruncated",
)
CUSTOM_WIDGET_FIELDS = (
    "widgetId", "widgetName", "type", "srcDoc", "defaultModel", "events",
    "isVisible", "leftColumn", "topRow", "rightColumn", "bottomRow", "parentId",
)


# How long a snippet waits for an editor saga to land (rename, create, delete) and for a JS
# object's code to reach the server.
SAGA_WAIT_MS = 8000
MAX_PAGE_NAME = 30
JS_SAVE_WAIT_MS = 10000
# How long to wait for the editor to receive a query just saved, so that running it runs the new one.
REFETCH_WAIT_MS = 5000


def _batch_timeout(entries, wait_ms: int) -> float:
    """Seconds for a snippet that handles `entries` one at a time, each waiting up to `wait_ms`."""
    return DEFAULT_TIMEOUT + len(entries or []) * wait_ms / 1000


def _as_dict(raw) -> dict:
    return raw if isinstance(raw, dict) else {"raw": raw}


def _as_list(raw) -> list:
    """A snippet's per-entry results. A snippet that could not start answers one `{error}` instead
    of a list: keep it, an empty list would read as "nothing to do"."""
    if isinstance(raw, dict):
        return [raw]
    return raw if isinstance(raw, list) else []


def _first(raw):
    """The result of a snippet called with a single entry."""
    return raw[0] if isinstance(raw, list) and raw else raw


async def _delete_entities(kind: str, ids: list[str]) -> list:
    await ensure_ready()
    raw = await client.run_snippet(
        DELETE_ENTITIES_JS,
        json_constants={"KIND": kind, "IDS": ids or [], "WAIT_MS": SAGA_WAIT_MS},
        timeout=_batch_timeout(ids, SAGA_WAIT_MS),
    )
    return _as_list(raw)


async def ensure_ready():
    global ready
    if client.ws is None or client.session_id is None:
        # New connection means a new page (e.g. Firefox relaunched): bootstrap again.
        ready = False
    try:
        if await client.connect():
            ready = False
    except RuntimeError as e:
        # A leaked orphan session can't be ended from a fresh connection (BiDi allows only one,
        # and session.end targets THIS connection, which has none) — so retrying just hits the
        # same wall. Surface the actionable "relaunch Firefox" guidance immediately instead of
        # looping into a confusing secondary error.
        if "active BiDi session" in str(e):
            raise
        await client.reset()
        await client.connect()
    except Exception:
        await client.reset()
        await client.connect()
    if ready:
        return
    for _ in range(30):
        try:
            ok = await client.run_snippet(BOOTSTRAP_JS)
        except Exception:
            await client.reset()
            await client.connect()
            ok = await client.run_snippet(BOOTSTRAP_JS)
        if ok:
            ready = True
            return
        await asyncio.sleep(1)
    raise RuntimeError("Could not find Redux store after 30s. Are you logged in and on an editor page?")


# How long _layout_system waits for the app editor to finish loading the app.
LAYOUT_LOAD_WAIT_MS = 15000


def _not_loaded_message(raw: dict) -> str:
    held = raw.get("editorAppSlug") or raw.get("editorAppId")
    return (f"the editor has not loaded the app in the URL yet (the URL names {raw.get('urlApp')!r}, "
            f"the editor holds {repr(held) if held else 'no app'}); call refresh_page and retry")


async def _layout_system(tool: str = "This tool") -> str:
    """The current app's layout system: "FIXED" (default), "AUTO" or "ANVIL".

    On an app editor URL it is only read from the app that URL names: it waits (bounded by
    LAYOUT_LOAD_WAIT_MS) until the store holds that app, because right after create_app, or
    after deleting the open app, the store can hold another app or none, which would read as
    FIXED. If it still does not, it raises `RuntimeError` instead of guessing. Off an editor
    URL (dashboard, viewer, package editor) it answers at once. In the workflow editor there is
    no page, so `tool` is refused with a `ValueError`."""
    raw = await client.run_snippet(LAYOUT_SYSTEM_READY_JS,
                                   json_constants={"WAIT_MS": LAYOUT_LOAD_WAIT_MS, "APP_ID": None},
                                   js_helpers=LAYOUT_READY)
    if isinstance(raw, dict) and raw.get("workflowEditor"):
        raise ValueError(f"{tool} needs a page; this editor has a workflow open. "
                         "Use navigate to go back to the app.")
    if isinstance(raw, dict) and raw.get("notLoaded"):
        raise RuntimeError(_not_loaded_message(raw))
    return raw if raw in ("FIXED", "AUTO", "ANVIL") else "FIXED"


async def _persist_layout() -> dict:
    """Persist the current page's widget tree with the shared layout PUT (`__persistLayout`)
    from Python, for flows that change the tree outside a mutation snippet."""
    raw = await client.run_snippet("__persistLayout({})", js_helpers=PERSIST)
    return raw if isinstance(raw, dict) else {"persisted": False, "error": "no result from persist"}


def _eval_error_key(e: dict) -> tuple:
    return (e.get("entity"), e.get("property"), e.get("message"))


async def _read_eval_errors() -> list[dict]:
    raw = await client.run_snippet(GET_EVAL_ERRORS_JS)
    errs = (raw or {}).get("errors") if isinstance(raw, dict) else None
    return [e for e in (errs or []) if isinstance(e, dict)]


def _truncate_bodies(entries: list, limit: int) -> None:
    """Replace any `body` whose serialized size exceeds `limit` with a head preview."""
    for entry in entries:
        if isinstance(entry, dict) and entry.get("body") is not None:
            body = entry["body"]
            s = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
            if len(s) > limit:
                entry["body"] = {"__truncated__": True, "totalBytes": len(s), "returnedBytes": limit, "preview": s[:limit]}
                entry["truncated"] = True


def _blocked_query(query_id: str, reason: str, name: str | None = None) -> dict:
    out = {"id": query_id}
    if name is not None:
        out["name"] = name
    out.update(ok=False, blocked=True, error=reason)
    return out


async def _assess_queries(query_ids: list[str]) -> tuple[list[tuple[str, dict | None]], list[str]]:
    """Apply the fail-closed read-only execution policy to page/module queries. Returns the
    per-id decision (None = allowed, dict = blocked result) and the allowed ids in order."""
    actions = await client.run_snippet(GET_QUERIES_JS, json_constants={"IDS": query_ids})
    by_id = {a.get("id"): a for a in (actions or []) if isinstance(a, dict) and a.get("id")}
    decisions: list[tuple[str, dict | None]] = []
    allowed: list[str] = []
    for query_id in query_ids:
        action = by_id.get(query_id)
        if action is None:
            decisions.append((query_id, _blocked_query(
                query_id,
                "Execution blocked by the read-only policy: query metadata not found.",
            )))
            continue
        if str(action.get("pluginPackageName") or "").lower() == WORKFLOW_PLUGIN_PACKAGE:
            blocked = await _assess_workflow_query(action)
            if blocked:
                decisions.append((query_id, blocked))
                continue
        else:
            decision = assess_query_action(action)
            if not decision.allowed:
                decisions.append((query_id, _blocked_query(query_id, decision.reason, action.get("name"))))
                continue
        allowed.append(query_id)
        decisions.append((query_id, None))
    return decisions, allowed


async def _workspace_workflow_ids(queries: list[dict] | None) -> set[str]:
    """Ids of the open workspace's workflows, read only when a query entry names a workflow."""
    if not any(isinstance(q, dict) and q.get("workflow") is not None for q in queries or []):
        return set()
    listed = await _workflows("list", {})
    rows = listed if isinstance(listed, list) else [listed]
    errors = [r for r in rows if isinstance(r, dict) and r.get("error")]
    if errors:
        raise ValueError(f"create_queries: cannot list workflows: {errors[0]['error']}")
    return {r["id"] for r in rows if isinstance(r, dict) and r.get("id")}


def _workflow_query_entry(q: dict, known_workflows: set[str]) -> dict:
    """A create_queries entry for the workflow plugin, with the formData the editor gives it."""
    spec = q["workflow"] if isinstance(q.get("workflow"), dict) else {}
    kind = spec.get("request_type")
    if kind not in WORKFLOW_QUERY_REQUEST_TYPES:
        raise ValueError(f"create_queries: workflow request_type must be one of "
                         f"{', '.join(WORKFLOW_QUERY_REQUEST_TYPES)}")
    if kind != "get_requests" and str(q.get("run_behaviour") or "MANUAL").upper() != "MANUAL":
        raise ValueError(f"create_queries: {q.get('name')} runs a workflow, so its run_behaviour must stay "
                         "MANUAL: each run goes through execute_queries and its read-only check.")
    workflow_id = spec.get("workflow_id")
    if workflow_id not in known_workflows:
        raise ValueError(f"create_queries: workflow {workflow_id} is not in this app's workspace "
                         "(list_workflows).")
    form = {"workflowId": {"data": workflow_id},
            "requestType": {"data": WORKFLOW_QUERY_REQUEST_TYPES[kind]}}
    for field, (key, default) in WORKFLOW_QUERY_FIELDS[kind].items():
        value = spec.get(field, default)
        if value is None:
            continue
        form[key] = {"data": value if isinstance(value, str) else json.dumps(value)}
    config, binding_paths = prepare_action_configuration({"timeoutInMillisecond": 10000, "formData": form})
    entry = {k: v for k, v in q.items() if k not in ("workflow", "datasource_id", "action_config")}
    return {**entry, "plugin_package": WORKFLOW_PLUGIN_PACKAGE,
            "datasource_name": WORKFLOW_QUERY_DATASOURCE_NAME, "action_config": config,
            "dynamic_binding_paths": binding_paths}


async def _assess_workflow_query(action: dict) -> dict | None:
    """A workflow-plugin query: reading approval requests runs nothing; triggering or resolving
    runs the workflow, so that workflow must pass the read-only policy (`_assess_workflow`)."""
    form = (action.get("actionConfiguration") or {}).get("formData") or {}
    value = lambda key: (form.get(key) or {}).get("data") if isinstance(form.get(key), dict) else None
    kind, workflow_id = value("requestType"), value("workflowId")
    if kind in WORKFLOW_READ_REQUEST_TYPES:
        return None
    if kind in WORKFLOW_RUN_REQUEST_TYPES and isinstance(workflow_id, str) and workflow_id and "{{" not in workflow_id:
        info = await get_workflow(workflow_id)
        blocked = await _assess_workflow(workflow_id, info, deployed=True)
        if not blocked and kind in WORKFLOW_RESOLVE_REQUEST_TYPES:
            # The request it resolves is only known when it runs: every waiting run must be current.
            reason = await _waiting_runs_reason(workflow_id, info)
            blocked = {"error": f"Workflow not run: {reason}."} if reason else None
        return _blocked_query(action.get("id"), blocked["error"], action.get("name")) if blocked else None
    return _blocked_query(action.get("id"), "Execution blocked by the read-only policy: could not "
                          "read which workflow this query runs.", action.get("name"))


async def _assess_instances(instances: list[str]) -> tuple[list[tuple[str, dict | None]], list[str]]:
    """Same read-only policy for package query-module instances: the instance's public query is
    read and assessed; an instance whose query can't be read is blocked."""
    rows = await _instances("queries", {"instances": instances})
    rows = rows if isinstance(rows, list) else []
    by_ref = {r.get("ref"): r for r in (rows or []) if isinstance(r, dict)}
    decisions: list[tuple[str, dict | None]] = []
    allowed: list[str] = []
    for ref in instances:
        row = by_ref.get(ref) or {}
        if not row.get("found"):
            # Unknown instance: let the run op report "not found" (nothing is executed).
            allowed.append(ref)
            decisions.append((ref, None))
            continue
        if row.get("type") != "QUERY_MODULE":
            allowed.append(ref)  # the run op refuses non-query instances itself
            decisions.append((ref, None))
            continue
        action = row.get("action")
        if not action:
            decisions.append((ref, _blocked_query(
                row.get("id") or ref,
                "Execution blocked by the read-only policy: the instance's query was not found.",
                row.get("name"),
            )))
            continue
        decision = assess_query_action(action)
        if not decision.allowed:
            decisions.append((ref, _blocked_query(row.get("id") or ref, decision.reason, row.get("name"))))
            continue
        allowed.append(ref)
        decisions.append((ref, None))
    return decisions, allowed


@mcp.tool()
async def get_capabilities() -> dict:
    """Describe registered tools, MCP version and execution restrictions without connecting
    to Firefox. Runtime/module availability is unverified; use get_build_context to inspect
    the editor. Use get_guide() to list bundled recipes, then get_guide(slug) to read one."""
    return build_capabilities([tool.name for tool in await mcp.list_tools()])


@mcp.tool()
async def get_guide(slug: str | None = None) -> dict:
    """List bundled recipe titles when slug is omitted, or read one recipe by its listed
    slug. Works offline, without Firefox. Unknown slugs return the available choices;
    filesystem paths are never accepted. Start with reading-state or diagnostics."""
    return read_guide(slug)


@mcp.tool()
async def get_state_summary() -> dict:
    """Return counts of widgets, datasources, and queries in the current Appsmith app."""
    await ensure_ready()
    raw = await client.run_snippet(SUMMARY_JS, js_helpers=LAYOUT)
    widgets = raw.get("widgets", {}) if isinstance(raw, dict) else {}
    types = widgets.get("types") or []
    return {
        "widgets": {
            "count": int(widgets.get("count") or 0),
            "types": [t for t in types if isinstance(t, str)],
        },
        "datasources": int(raw.get("datasources") or 0) if isinstance(raw, dict) else 0,
        "queries": int(raw.get("queries") or 0) if isinstance(raw, dict) else 0,
        "layoutSystem": raw.get("layoutSystem", "FIXED") if isinstance(raw, dict) else "FIXED",
    }


@mcp.tool()
async def list_workspaces() -> list:
    """List workspaces (id and name only)."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_WORKSPACES_JS)
    return [pick(w, WORKSPACE_FIELDS) for w in (raw or []) if isinstance(w, dict)]


@mcp.tool()
async def list_apps() -> list:
    """List all applications across all workspaces with their editor URLs.
    Fetches via Appsmith's HTTP API, so it works from any page (dashboard or editor)."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_APPS_JS)
    return [pick(a, APP_FIELDS) for a in (raw or []) if isinstance(a, dict)]


# How long create_app waits for the editor to open the new app and report its layout system.
CREATE_APP_CONFIRM_MS = 30000
# Then, how much longer it waits for the editor to hold the new app before opening its URL.
CREATE_APP_EDITOR_MS = 10000

# create_app `layout` -> CREATE_APPLICATION_INIT `layoutSystemType` (None = saga default, FIXED).
APP_LAYOUTS = {"fixed": None, "responsive": "ANVIL"}


@mcp.tool()
async def create_app(
    name: str,
    workspace_id: str | None = None,
    icon: str = "bag",
    color: str = "#FFDEDE",
    layout: str = "fixed",
) -> dict:
    """Create a new Appsmith application. Uses the first workspace if workspace_id is omitted.
    On success Appsmith navigates to the new app's editor, so the Redux binding is reset.

    `layout` picks the layout system, which is fixed for the app's whole life: `"fixed"`
    (default, the classic grid) or `"responsive"` (Appsmith "Responsive applications", the
    Anvil layout: sections, zones and WDS widgets). With `"fixed"` the call dispatches and
    returns at once. With `"responsive"` it refuses a name already taken in the workspace,
    waits for the created app, and returns its `appId` and `layoutSystem`. It only succeeds once
    the editor holds the new app (`editorLoaded: true`): when the editor does not switch to it
    (seen after deleting the app that was open), it opens the new app's editor URL itself
    (`editorReopened: true`), and
    if that fails too it returns a "could not confirm" `error` with the `editorUrl`. When the
    server created a non-Anvil app, it returns `{"error": "this instance does not offer
    responsive applications", ...}` (the app was still created; delete it with `delete_app`)."""
    global ready
    if layout not in APP_LAYOUTS:
        raise ValueError(f"layout must be 'fixed' or 'responsive', got {layout!r}")
    await ensure_ready()
    if not workspace_id:
        workspaces = await client.run_snippet(LIST_WORKSPACES_JS)
        if not workspaces:
            raise RuntimeError(
                "No workspaces in the Redux store — the editor does not load the workspace "
                "list. Either pass workspace_id (list_apps reports one per app), or call "
                "navigate('<instance>/applications') first."
            )
        workspace_id = workspaces[0]["id"]
    raw = await client.run_snippet(
        CREATE_APP_JS,
        json_constants={
            "APP_NAME": name,
            "WORKSPACE_ID": workspace_id,
            "ICON": icon,
            "COLOR": color,
            "LAYOUT_SYSTEM_TYPE": APP_LAYOUTS[layout],
            "CONFIRM_TIMEOUT_MS": int(CREATE_APP_CONFIRM_MS),
            "EDITOR_WAIT_MS": int(CREATE_APP_EDITOR_MS),
        },
        js_helpers=EDITOR_APP,
    )
    if layout == "fixed":
        # Unchanged behaviour: dispatch and return at once.
        ready = False
        return pick(raw, ("dispatched", "workspaceId", "name"))
    if not isinstance(raw, dict):
        return {"dispatched": False, "error": "create_app snippet returned no result", "raw": raw}
    if raw.get("nameTaken"):
        return {"dispatched": False, "workspaceId": workspace_id, "name": name,
                "error": f"an application named {name!r} already exists in this workspace; "
                         "pick another name"}
    ready = False
    out = pick(raw, ("dispatched", "workspaceId", "name", "confirmed", "appId", "layoutSystem"))
    if raw.get("createError"):
        out["error"] = f"Appsmith could not create the application: {raw['createError']}"
    elif not out.get("confirmed"):
        out["error"] = ("could not confirm the new app's layout system in time. Check list_apps "
                        "before retrying: the app may still have been created.")
    elif out.get("layoutSystem") != "ANVIL":
        out["error"] = "this instance does not offer responsive applications"
        out["hint"] = ("The server created a non-Anvil app; delete it with delete_app. "
                       "Responsive applications need an Appsmith version and plan that offer them.")
    else:
        loaded = bool(raw.get("editorLoaded"))
        if not loaded and raw.get("editorUrl"):
            out["editorReopened"] = True
            try:
                loaded = await _open_app_editor(out["appId"], raw["editorUrl"])
            except Exception as exc:  # the app exists: report, never lose its id by raising
                out["editorReopenError"] = f"{type(exc).__name__}: {exc}"
        out["editorLoaded"] = loaded
        if not loaded:
            out["editorUrl"] = raw.get("editorUrl")
            out["error"] = ("could not confirm that the editor opened the new app; the app was "
                            "created. Open it with navigate(editorUrl) (list_apps has the URL), then "
                            "refresh_page, before building on it.")
    return out


async def _describe_widgets(refs: list) -> list:
    """DESCRIBE_WIDGETS_JS for widget ids or names: one entry per ref, None where the
    snippet returned nothing."""
    raw = await client.run_snippet(DESCRIBE_WIDGETS_JS, json_constants={"IDS": list(refs)})
    raw = raw if isinstance(raw, list) else []
    return raw[:len(refs)] + [None] * (len(refs) - len(raw))


async def _reload_editor(url: str | None = None) -> None:
    """Load `url` (or reload the current page), then bootstrap the new page's store again."""
    global ready
    if url:
        await client.navigate(url)
    else:
        await client.reload()
    ready = False
    await ensure_ready()


async def _wait_for_editor(timeout: int, is_open) -> tuple[bool, dict | None]:
    """Wait until the editor finished opening what `is_open` recognises in its build context. The
    Redux store exists before that, and a write made then would target nothing."""
    ctx = None
    for _ in range(max(1, int(timeout * 2))):
        ctx = await client.run_snippet(GET_BUILD_CONTEXT_JS, js_helpers=LAYOUT)
        if isinstance(ctx, dict) and ctx.get("ready") and is_open(ctx):
            return True, ctx
        await asyncio.sleep(0.5)
    return False, ctx


async def _open_app_editor(app_id: str, editor_url: str) -> bool:
    """Load `editor_url` and wait until the editor holds app `app_id`."""
    await _reload_editor(editor_url)
    raw = await client.run_snippet(LAYOUT_SYSTEM_READY_JS,
                                   json_constants={"WAIT_MS": LAYOUT_LOAD_WAIT_MS, "APP_ID": app_id},
                                   js_helpers=LAYOUT_READY)
    return isinstance(raw, str)


# The responsive (WDS) theme of an Anvil app: `ThemeSetting` and `defaultThemeSetting` in
# constants/AppConstants.ts, APP_MAX_WIDTH in the WDS theming package (Appsmith `release`).
WDS_THEME_DEFAULTS = {
    "fontFamily": "System Default",
    "accentColor": "#0080ff",
    "colorMode": "LIGHT",
    "borderRadius": "8px",
    "density": 1,
    "sizing": 1,
    "appMaxWidth": "LARGE",
}
# Business/Enterprise keys of the same theme (the theme pane writes them; CE ignores them):
# `themeSource` "INSTANCE" follows the instance's brand theme and IGNORES the app's own keys,
# "CUSTOM" uses them; `appBackground` is the page background color.
WDS_THEME_EE_KEYS = ("themeSource", "appBackground")
WDS_THEME_VISUAL_KEYS = ("accentColor", "colorMode", "borderRadius", "density", "sizing",
                         "fontFamily", "appBackground")
_CSS_COLOR = re.compile(
    r"^(#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})"
    r"|(rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\([^()]*\)"
    r"|[a-zA-Z]+)$"
)


def _validate_wds_theme(settings: dict) -> tuple[dict, list[str]]:
    """Check `theme_settings` for a responsive app against ThemeSetting. Returns the cleaned keys
    and warnings (unknown keys are dropped); raises ValueError on a bad value."""
    valid = ", ".join([*WDS_THEME_DEFAULTS, *WDS_THEME_EE_KEYS])
    clean, unknown = {}, []

    def number(key, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"theme_settings.{key} must be a positive number (the editor offers "
                             f"0.8, 1 and 1.2), got {value!r}")
        return value

    for key, value in settings.items():
        if key in ("accentColor", "appBackground"):
            if not isinstance(value, str) or not _CSS_COLOR.match(value.strip()):
                raise ValueError(f"theme_settings.{key} must be a CSS color (e.g. '#0080ff'), got {value!r}")
            clean[key] = value.strip()
        elif key == "themeSource":
            source = value.upper() if isinstance(value, str) else value
            if source not in ("INSTANCE", "CUSTOM"):
                raise ValueError(f"theme_settings.themeSource must be 'INSTANCE' or 'CUSTOM', got {value!r}")
            clean[key] = source
        elif key == "colorMode":
            mode = value.upper() if isinstance(value, str) else value
            if mode not in ("LIGHT", "DARK"):
                raise ValueError(f"theme_settings.colorMode must be 'LIGHT' or 'DARK', got {value!r}")
            clean[key] = mode
        elif key == "appMaxWidth":
            width = value.upper() if isinstance(value, str) else value
            if width not in ("UNLIMITED", "LARGE", "MEDIUM"):
                raise ValueError("theme_settings.appMaxWidth must be 'UNLIMITED', 'LARGE' or 'MEDIUM', "
                                 f"got {value!r}")
            clean[key] = width
        elif key == "borderRadius":
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                clean[key] = f"{value:g}px"
            elif isinstance(value, str) and re.fullmatch(r"\d+(\.\d+)?px", value.strip()):
                clean[key] = value.strip()
            else:
                raise ValueError("theme_settings.borderRadius must be a px length (the editor offers "
                                 f"'0px', '8px' and '20px'), got {value!r}")
        elif key in ("density", "sizing"):
            clean[key] = number(key, value)
        elif key == "fontFamily":
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"theme_settings.fontFamily must be a font name, got {value!r}")
            clean[key] = value.strip()
        else:
            unknown.append(key)
    if not clean:
        raise ValueError(f"theme_settings has no responsive-theme key (got {', '.join(unknown)}); "
                         f"valid keys: {valid}")
    warnings = []
    if unknown:
        warnings.append(f"ignored theme_settings keys {', '.join(unknown)}: a responsive app's theme "
                        f"takes only {valid}")
    return clean, warnings


@mcp.tool()
async def update_app(
    name: str | None = None,
    icon: str | None = None,
    color: str | None = None,
    navigation: dict | None = None,
    theme_settings: dict | None = None,
    positioning: dict | None = None,
    app_id: str | None = None,
) -> dict:
    """Update the current application's surface metadata and settings. `name`/`icon`/`color`
    rename or restyle. `navigation` patches `applicationDetail.navigationSetting` (e.g.
    `{"showNavbar": true, "orientation": "side", "navStyle": "sidebar", "colorStyle":
    "light", "showSignIn": true}`). `theme_settings` patches the app-wide sizing/density
    overrides (e.g. `{"sizing": 1.0, "density": 1.0, "appMaxWidth": "LARGE"}`).
    `positioning` is `applicationDetail.appPositioning`; it cannot change the layout system: a
    `type` other than the app's current one (compared ignoring case) is refused, so create a
    new app for another layout. `app_id` defaults to the currently open application.

    On a responsive (Anvil) app `theme_settings` is the WDS theme, and only these keys count:
    `accentColor` (CSS color, the seed of every WDS color), `colorMode` ("LIGHT" | "DARK"),
    `borderRadius` (px length; the editor offers "0px", "8px", "20px"; a number means px),
    `density` and `sizing` (numbers; the editor offers 0.8, 1, 1.2), `fontFamily`, and
    `appMaxWidth` ("UNLIMITED" | "LARGE" | "MEDIUM"); on Business/Enterprise also `themeSource`
    ("INSTANCE" follows the instance's brand theme and ignores the app's own keys, "CUSTOM" uses
    them) and `appBackground` (CSS color). Changing a visual key while the app follows the
    instance theme switches it to "CUSTOM", with a warning. A bad value is refused; unknown keys
    are dropped with a `warnings` entry. The given keys are merged into the app's current theme
    (as the editor's theme pane does), the open editor updates in place, and the result's
    `applied.applicationDetail.themeSetting` is the whole theme sent. It applies to the open
    app only (`app_id` of another app is refused).

    Renaming regenerates the app's URL slug, which breaks existing `/app/<slug>/...` URLs
    (email links, Supabase Site/Redirect URLs, bookmarks). When `name` is set, the result
    reports `oldSlug`/`newSlug`/`slugChanged` and a `warning` so you can fix those URLs."""
    await ensure_ready()
    requested = (positioning or {}).get("type")
    if isinstance(requested, str):
        requested = requested.strip().upper()
        positioning = {**positioning, "type": requested}
    if requested:
        current = await _layout_system("update_app")
        if requested != current:
            raise ValueError(
                f"update_app cannot change the layout system (current: {current}, requested: "
                f"{requested}). Appsmith rejects mixing layouts on one app (#42525), so create "
                "a new app for a responsive (Anvil) layout instead."
            )
    warnings: list[str] = []
    wds_theme = False
    if theme_settings and await _layout_system("update_app") == "ANVIL":
        theme_settings, warnings = _validate_wds_theme(theme_settings)
        wds_theme = True
    raw = await client.run_snippet(
        UPDATE_APP_JS,
        json_constants={
            "APP_ID": app_id,
            "NAME": name, "ICON": icon, "COLOR": color,
            "NAVIGATION": navigation or {},
            "THEME_SETTINGS": theme_settings or {},
            "POSITIONING": positioning or {},
            "WDS_THEME": wds_theme,
            "WDS_THEME_DEFAULTS": WDS_THEME_DEFAULTS,
            "WDS_THEME_VISUAL_KEYS": list(WDS_THEME_VISUAL_KEYS),
        },
    )
    if not isinstance(raw, dict):
        return {"raw": raw}
    if raw.pop("themeSourceSwitched", False):
        warnings.append("the app followed the instance theme (themeSource INSTANCE), which ignores "
                        "the app's own theme keys; switched it to CUSTOM so they apply. Pass "
                        "themeSource: \"INSTANCE\" to go back to the instance theme.")
    if warnings:
        raw["warnings"] = warnings
    return raw


@mcp.tool()
async def delete_app(app_id: str) -> dict:
    """Delete an application by id. The user is then redirected away from the editor."""
    await ensure_ready()
    raw = await client.run_snippet(
        DELETE_APP_JS,
        json_constants={"APP_ID": app_id},
    )
    return _as_dict(raw)


@mcp.tool()
async def get_logs(limit: int = 50, include_messages: bool = False) -> dict:
    """Return Appsmith's debugger logs and errors.

    By default only metadata — severity, category, timestamp, source name/type, and the
    `propertyPath` that failed. Pass `include_messages=true` to get the error text as
    well; without it there is no way to tell *why* a widget is blank. Message text on
    entries sourced from a query is capped at 300 characters so a response payload is not
    dumped wholesale, but the failure reason is preserved.

    An empty `errors` list does not mean the page is healthy — a widget can render blank
    with nothing logged. Use `get_render_health` / `get_eval_errors` for that."""
    await ensure_ready()
    raw = await client.run_snippet(
        LOG_METADATA_JS,
        json_constants={
            "LIMIT": int(limit),
            "INCLUDE_MESSAGES": bool(include_messages),
        },
    )
    logs = (raw or {}).get("logs") or []
    raw_errors = (raw or {}).get("errors") or []
    info_entries = [e for e in logs if isinstance(e, dict) and e.get("severity") != "error"]
    error_entries = [e for e in logs if isinstance(e, dict) and e.get("severity") == "error"]
    error_entries.extend(e for e in raw_errors if isinstance(e, dict))
    return {
        "logs": [pick(e, LOG_FIELDS) for e in info_entries],
        "errors": [pick(e, LOG_FIELDS) for e in error_entries],
    }


ANVIL_GRID_ARGS = ("left", "top", "columns", "rows", "fixed_height")


def _normalize_label_prop(widget_type: str, props: dict) -> dict:
    """Rename `label`/`labelText` to the one this widget type renders, when the caller used
    the other one."""
    props = dict(props or {})
    label_prop = LABEL_PROP_BY_TYPE.get(widget_type)
    if label_prop:
        other = "labelText" if label_prop == "label" else "label"
        if other in props and label_prop not in props:
            props[label_prop] = props.pop(other)
    return props


async def _anvil_add_widgets(widgets: list[dict], allow_bindings: list[str] | None,
                             raw_props: list[dict] | None = None) -> list:
    """add_widgets on a responsive (Anvil) page: see the add_widgets docstring.

    `raw_props` (internal callers only, one dict per entry) are written as they are, outside
    the property policy, and confirmed on the server with the other props."""
    problems: list[str] = []
    translated: list[dict] = []
    type_warnings: list[str | None] = []
    for i, spec in enumerate(widgets):
        label = spec.get("name") or spec.get("new_id") or f"widgets[{i}]"
        grid = [k for k in ANVIL_GRID_ARGS if spec.get(k) is not None]
        if grid:
            problems.append(f"{label}: {', '.join(grid)} — responsive pages have no grid position; "
                            "pass parent_id/after/before")
        try:
            wds_type, warning = resolve_wds_type(spec.get("widget_type") or "")
        except ValueError as e:
            problems.append(f"{label}: {e}")
            wds_type, warning = spec.get("widget_type") or "", None
        translated.append({**spec, "widget_type": wds_type})
        type_warnings.append(warning)
    if problems:
        lines = "\n".join(f"  - {p}" for p in problems)
        raise ValueError(f"add_widgets: refused {len(problems)} entr{'y' if len(problems) == 1 else 'ies'} "
                         f"on this responsive page; nothing was added.\n{lines}")
    prop_problems, prop_warnings = validate_new_widget_props(translated, WIDGET_PROPS)
    if prop_problems:
        raise ValueError(format_problems(prop_problems, "add_widgets"))
    panel_problems, _ = validate_panel_writes(
        [
            {
                "label": spec.get("name") or spec.get("new_id") or f"widgets[{i}]",
                "type": spec["widget_type"],
                "props": spec.get("props") or {},
            }
            for i, spec in enumerate(translated)
        ],
        UI_CONTROLS_BY_TYPE,
        allow_bindings=allow_bindings,
    )
    if panel_problems:
        raise ValueError(format_problems(panel_problems, "add_widgets"))
    resolved = []
    for i, spec in enumerate(translated):
        wt = spec["widget_type"]
        defaults = WIDGET_PROPS.get(wt, {}).get("defaults", {})
        resolved.append({
            "raw_props": (raw_props or [None] * len(translated))[i] or {},
            "widget_type": wt,
            "parent_id": spec.get("parent_id"),
            "after": spec.get("after"),
            "before": spec.get("before"),
            "detach": bool(defaults.get("detachFromLayout")),
            "props": _normalize_label_prop(wt, spec.get("props")),
            "name": spec.get("name"),
            "new_id": spec.get("new_id"),
        })
    raw = await client.run_snippet(
        ANVIL_ADD_WIDGETS_JS,
        json_constants={"WIDGETS": resolved, "CONFIRM_MS": ANVIL_CONFIRM_MS,
                        "SAVE_IDLE_MS": ANVIL_SAVE_IDLE_MS},
        js_helpers=ANVIL_WRITE,
    )
    results = _as_list(raw)
    for i, (entry, spec) in enumerate(zip(results, translated)):
        if not isinstance(entry, dict):
            continue
        notes = [type_warnings[i]] if type_warnings[i] else []
        label = spec.get("name") or ""
        notes += [w["warning"] for w in prop_warnings if w["widget"] == label]
        if spec["widget_type"] not in WIDGET_PROPS:
            notes.append(f"{spec['widget_type']} is not in the widget catalog, so its props were not checked")
        if notes:
            entry["warnings"] = notes
    return results


@mcp.tool()
async def add_widgets(widgets: list[dict], allow_bindings: list[str] | None = None) -> list:
    """Add multiple widgets in one tool call. Each entry is the same shape as `add_widget`'s
    args: `{widget_type, parent_id?, left?, top?, columns?, rows?, props?, name?, new_id?}`.
    `columns` and `rows` default to each widget type's own getDefaults() values.

    `parent_id` may be a wrapper widget (MODAL/CONTAINER/TABS/FORM/LIST/STATBOX) — it is
    auto-redirected to that widget's inner CANVAS_WIDGET so the child actually renders (passing a
    modal/container id used to parent the child on the invisible wrapper, producing an empty
    card/modal with no error). When redirected, the result reports `effectiveParentId` and
    `redirectedToInnerCanvas`. For a TABS_WIDGET this targets the first tab's canvas — pass a
    specific tab's canvas id to target another tab.

    `props` follow the same property policy as update_widgets (bindings, triggers, JS toggle,
    `{{query.data}}` normalization, sample select default cleared) and REPLACE the blueprint
    defaults instead of merging into them (so a chart's sample series never survives).

    Geometry goes in `left`/`top`/`columns`/`rows`, never in `props` — layout properties passed
    through `props` are refused.

    TEXT_WIDGET is always created AUTO_HEIGHT (`rows` is only its starting height; reported as
    `autoHeight: "forced"` when the editor's default was FIXED). Pass `fixed_height: true` in
    the entry for a text that must keep an exact height.

    A binding on a property whose pane control is visual (switch, dropdown, colour, Data
    selector) is also refused, because that control cannot display code and the field would
    look empty to whoever maintains the page. Authorise a genuinely needed condition by the
    name you are giving the widget: `allow_bindings=["sel_novo.isVisible"]`.

    Returns a list of `{widgetId, widgetName, type, parent, box, applied?}` per widget, in the same
    order, plus `overlaps` (siblings the new widget landed on top of) and `notes` for defaults that
    silently change behaviour (e.g. a DATE_PICKER_WIDGET2 starts at today, not empty, which quietly
    filters out every row). A MODAL_WIDGET's skeleton close/cancel buttons are rewired to the
    modal's real name, and any widget's own props that the blueprint wired to its auto-name
    (e.g. LIST_WIDGET_V2 `primaryKeys` → `List1.listData...`) are rewritten to the new name
    (`rewroteSelfRefs`). AUTO_HEIGHT parents (CARD_WIDGET, CONTAINER_WIDGET...) are re-measured
    before saving, so the SAVED height fits the new child; the open editor still draws the old
    height until a reload, so when a parent grew the result carries `autoHeightResized` — call
    `refresh_page` before taking a screenshot.

    Children added to a LIST_WIDGET_V2 item template (the `isListItemContainer` container's
    canvas): the item container is grown to the lowest child + 2 rows (+3 while it has a border)
    so the last child's bottom border and shadow are not cut off or flush with the item edge, and when the child is a CARD_WIDGET
    the item container is made transparent (no fill/border/shadow) and the List's own frame is
    dropped (`boxShadow: "none"`, transparent fill), so the cards are the only surface. Both are reported as `listItemContainer`. For a list of cards, put ONE CARD_WIDGET
    in the template and bind it to `{{currentItem.<field>}}`; a Card on its own shows a single
    record (`cardData` is an object, not an array). The List's default `primaryKeys` keys on an
    `id` field — give each `listData` row a unique `id`, or the items do not render.

    **Responsive (Anvil) pages** have no grid: each entry is `{widget_type, parent_id?, after?,
    before?, props?, name?, new_id?}` and `left`/`top`/`columns`/`rows`/`fixed_height` are
    refused. `parent_id`, `after` and `before` take a widget id or name.
      - no target: a new last row on the page (the editor wraps the widget in a new Section and
        Zone, reported in `alsoCreated`);
      - `parent_id` = a Section: a new zone at its end (at most 4 zones per section); a Zone:
        a new last row in it; a modal/sheet: a new last row inside it; a Card: the Zone inside
        it (the Card's `innerZoneId`);
      - `after`/`before` = a widget: a new row right below/above that widget's row (or, for a
        zone, the next/previous zone slot of its section).
    A modal/sheet always goes on the page. Classic types are translated to their responsive
    equivalent when one exists (`TABLE_WIDGET_V2` → `WDS_TABLE_WIDGET`, with a warning); classic
    types without one are refused with a suggestion. Each widget is added with the editor's own
    drop action, which saves the page; the result per widget is `{widgetId, widgetName, type,
    effectiveParentId, layoutId, applied?, warnings?, persisted}`, where `persisted` is only true
    once the page re-read from the server shows the widget with its name and props. Duplicate
    widget names the editor creates in one drop (a Card's inner Zone) are renamed and reported in
    `renamedDuplicates`."""
    await ensure_ready()
    widgets = widgets or []
    if await _layout_system("add_widgets") == "ANVIL":
        return await _anvil_add_widgets(widgets, allow_bindings)
    problems, warnings = validate_new_widget_props(widgets, WIDGET_PROPS)
    if problems:
        raise ValueError(format_problems(problems, "add_widgets"))
    # The widget has no name yet, so authorisation uses the name being given to it.
    panel_problems, _ = validate_panel_writes(
        [
            {
                "label": spec.get("name") or spec.get("new_id") or f"widgets[{i}]",
                "type": spec.get("widget_type") or "",
                "props": spec.get("props") or {},
            }
            for i, spec in enumerate(widgets)
        ],
        UI_CONTROLS_BY_TYPE,
        allow_bindings=allow_bindings,
    )
    if panel_problems:
        raise ValueError(format_problems(panel_problems, "add_widgets"))
    resolved = []
    for spec in widgets:
        wt = spec.get("widget_type")
        defaults = WIDGET_PROPS.get(wt, {}).get("defaults", {})
        # Normalize label/labelText to whichever this widget type actually renders (INPUT_WIDGET_V2
        # renders `label`, the select/slider family renders `labelText`) so a caller passing the
        # wrong name doesn't leave the widget showing the default "Label" (feedback 3.5).
        props = _normalize_label_prop(wt, spec.get("props"))
        resolved.append({
            "widget_type": wt,
            "parent_id": spec.get("parent_id", "0"),
            "left": int(spec.get("left", 1)),
            "top": int(spec.get("top", 1)),
            "columns": int(spec.get("columns") if spec.get("columns") is not None else (defaults.get("columns") or 16)),
            "rows": int(spec.get("rows") if spec.get("rows") is not None else (defaults.get("rows") or 4)),
            "props": props,
            "name": spec.get("name"),
            "new_id": spec.get("new_id"),
            "fixed_height": bool(spec.get("fixed_height")),
        })
    raw = await client.run_snippet(
        ADD_WIDGETS_JS,
        json_constants={"WIDGETS": resolved},
        js_helpers=WIDGET_WRITE,
    )
    results = _as_list(raw)
    for entry, spec in zip(results, widgets):
        if not isinstance(entry, dict):
            continue
        notes = side_effect_notes(spec.get("widget_type"), spec.get("props"))
        notes += [w["warning"] for w in warnings if w["widget"] == (spec.get("name") or "")]
        if entry.get("overlaps"):
            notes.append(
                "lands on top of existing widget(s): "
                + ", ".join(str(o) for o in entry["overlaps"])
                + " — reposition with set_widget_bounds"
            )
        if notes:
            entry["notes"] = notes
    return results


@mcp.tool()
async def update_widgets(
    updates: list[dict],
    force: bool = False,
    allow_unknown_props: bool = False,
    check_eval: bool = False,
    allow_bindings: list[str] | None = None,
) -> list:
    """Apply **configuration** property updates to one or more widgets. Each entry is
    `{"widget_id": <id>, "props": {<prop>: <value>, ...}}`.

    Geometry, structure and composite properties are owned by other tools and are refused here,
    because writing them produces a state the editor cannot create (a blank widget or an
    unloadable page on the *next* load, with nothing in the debugger):
      - position/size/height mode → `set_widget_bounds`
      - `primaryColumns`/`columnOrder` → `manage_table_columns` (dotted
        `primaryColumns.<col>.<prop>` string values are accepted and validated against the
        column sub-schema)
      - `tabsObj` → `manage_tabs`
      - `widgetName` → `rename_widgets`
      - `parentId` → `reparent_widgets`
    Escape hatches: `allow_unknown_props=true` downgrades "not in the schema" to warnings (the
    dumped schema lags the running Appsmith) but still refuses owned properties; `force=true`
    overrides everything and can corrupt the page. A `label`/`labelText` mix-up is normalized to
    the property the widget actually has (reported in `warnings`). `check_eval=true` re-reads the
    evaluation errors after the write and reports the newly introduced ones as `newEvalErrors`.

    Dict values are deep-merged with existing state — so to change just one sub-key you
    can pass `{"srcDoc": {"css": "..."}}` without resending html/js. Non-dict values are
    replaced.

    Properties are stored the way the property pane stores them:
      - properties whose name starts with `on` (e.g. `onClick`) are registered as triggers.
      - string values containing `{{...}}` are registered as dynamic bindings.
      - any other value is a literal and is removed from the dynamic path lists.
      - a binding on a property with a visual control (switch, dropdown, colour, Data selector)
        turns its "JS" toggle on (dynamicPropertyPathList) so the code is visible in the pane;
        a literal turns it off. Theme bindings (`{{appsmith.theme...}}`) keep the visual control.
      - table `tableData` / select `sourceData` given as `{{ query.data }}` is normalized to
        `{{query.data}}` so the Data dropdown shows the query — for connecting data prefer
        `connect_widget_data`, and keep transformations in the query instead of the binding.
      - supplying select `sourceData` without `defaultOptionValue` clears the sample "GREEN".

    Every property must stay readable in the pane, so a binding on a property whose pane
    control is visual (switch, dropdown, colour, Data selector) is REFUSED: that control
    cannot display code, and the field would look empty to whoever maintains the page. Write a
    literal value; for data use `connect_widget_data` and keep transformations in the query.
    When a condition genuinely needs code, check the Appsmith docs for a native way first, then
    authorise the exact path with `allow_bindings=["Widget1.isVisible"]` — it is written with
    the pane's "JS" toggle on, so the code is visible and editable there. `{{query.data}}`,
    `{{appsmith.theme...}}` and a table column's `currentRow` props are native and never need
    authorising. Authorised paths come back as `panel.authorizedBindings`.

    Composite widgets (Statbox) and Modal show/hide are delegated automatically.
    Returns a list of per-widget results, each with any `warnings` raised for it."""
    await ensure_ready()
    updates = updates or []
    described = await _describe_widgets([u.get("widget_id") for u in updates])
    # A widget name resolves to its id: everything below works on real ids.
    updates = [
        {**u, "widget_id": d["widgetId"]} if isinstance(d, dict) and not d.get("missing") else u
        for u, d in zip(updates, described)
    ]
    by_id = {d.get("widgetId"): d for d in described if isinstance(d, dict)}

    # Normalize label/labelText before validating, so the right name isn't refused.
    remap_notes: dict[str, list[str]] = {}
    for u in updates:
        info = by_id.get(u.get("widget_id"))
        props = u.get("props") or {}
        if not info or info.get("missing") or not props:
            continue
        known, _ = _known_props(info.get("type") or "", info.get("keys"), WIDGET_PROPS)
        remaps = resolve_label_synonyms(props, known)
        if remaps:
            u["props"] = {remaps.get(k, k): v for k, v in props.items()}
            for wrong, right in remaps.items():
                remap_notes.setdefault(u.get("widget_id"), []).append(
                    f"normalized '{wrong}' -> '{right}' (this widget's label property)"
                )

    problems, warnings = validate_widget_updates(
        updates, described, WIDGET_PROPS,
        allow_unknown=force or allow_unknown_props,
    )
    if problems and not force:
        raise ValueError(format_problems(problems, "update_widgets"))

    # Refuse writes the property pane could not show, so no configuration becomes invisible.
    panel_problems, authorized = validate_panel_writes(
        [
            {
                "label": (by_id.get(u.get("widget_id")) or {}).get("name") or u.get("widget_id"),
                "type": (by_id.get(u.get("widget_id")) or {}).get("type") or "",
                "props": u.get("props") or {},
            }
            for u in updates
            if (by_id.get(u.get("widget_id")) or {}).get("type")
        ],
        UI_CONTROLS_BY_TYPE,
        allow_bindings=allow_bindings,
    )
    if panel_problems and not force:
        raise ValueError(format_problems(panel_problems, "update_widgets"))

    before = {_eval_error_key(e) for e in await _read_eval_errors()} if check_eval else set()

    raw = await client.run_snippet(
        UPDATE_WIDGETS_JS,
        json_constants={"UPDATES": updates},
        js_helpers=WIDGET_WRITE,
    )
    results = _as_list(raw)
    for entry in results:
        if isinstance(entry, dict):
            notes = [w["warning"] for w in warnings if w["widgetId"] == entry.get("widgetId")]
            notes += remap_notes.get(entry.get("widgetId"), [])
            if notes:
                entry.setdefault("warnings", []).extend(notes)

    if authorized and results and isinstance(results[0], dict):
        results[0].setdefault("panel", {})["authorizedBindings"] = authorized

    if check_eval:
        new_errs = [e for e in await _read_eval_errors() if _eval_error_key(e) not in before]
        if new_errs:
            by_name = {e.get("name") or e.get("widgetName"): e for e in results if isinstance(e, dict)}
            unmatched = []
            for err in new_errs:
                target = by_name.get(err.get("entity"))
                if target is not None:
                    target.setdefault("newEvalErrors", []).append(err)
                else:
                    unmatched.append(err)
            # Errors under an entity we didn't touch still matter — surface them once.
            if unmatched and results and isinstance(results[0], dict):
                results[0].setdefault("newEvalErrors", []).extend(unmatched)
    return results


# Friendly option name -> the TABLE_WIDGET_V2 property the pane writes.
_TABLE_OPTIONS = {
    "server_side_pagination": "serverSidePaginationEnabled",
    "total_record_count": "totalRecordsCount",
    "search": "isVisibleSearch",
    "client_side_search": "enableClientSideSearch",
    "default_search_text": "defaultSearchText",
    "filters": "isVisibleFilters",
    "download": "isVisibleDownload",
    "pagination": "isVisiblePagination",
    "multi_row_selection": "multiRowSelection",
    "default_selected_row": "defaultSelectedRow",
    "inline_save": "inlineEditingSaveOption",
    "allow_add_new_row": "allowAddNewRow",
}

_VALIDATION_RULES = {
    "required": "isRequired",
    "regex": "regex",
    "error_message": "errorMessage",
    "max_chars": "maxChars",
    "min": "minNum",
    "max": "maxNum",
    "min_date": "minDate",
    "max_date": "maxDate",
}


@mcp.tool()
async def configure_table(
    widget_id: str,
    server_side_pagination: bool | None = None,
    total_record_count: int | None = None,
    search: bool | None = None,
    client_side_search: bool | None = None,
    default_search_text: str | None = None,
    filters: bool | None = None,
    download: bool | None = None,
    pagination: bool | None = None,
    multi_row_selection: bool | None = None,
    default_selected_row: int | str | None = None,
    inline_save: Literal["ROW_LEVEL", "CUSTOM"] | None = None,
    allow_add_new_row: bool | None = None,
) -> dict:
    """Configure a TABLE_WIDGET_V2 through the property pane's own controls.

    Options, all literal and all visible in the pane: `server_side_pagination`,
    `total_record_count`, `search`, `client_side_search`, `default_search_text`, `filters`,
    `download`, `pagination`, `multi_row_selection`, `default_selected_row`,
    `inline_save` ("ROW_LEVEL"|"CUSTOM"), `allow_add_new_row`.

    Also reports combinations Appsmith stores but never runs: server-side pagination with no
    `onPageChange`, server-side search (`client_side_search=false`) with no
    `onSearchTextChanged`, and add-new-row with no editable column — each shows up only as
    "the table doesn't work", far from the call that caused it.

    Omitted/None options are unchanged; false, zero and empty strings are written.
    Returns `{ok, persisted, applied, warnings}`; an unconfirmed save raises an error.
    Columns are `manage_table_columns`, data is
    `connect_widget_data`, handlers are `set_widget_events`."""
    values = locals()
    options = {key: values[key] for key in _TABLE_OPTIONS if values[key] is not None}
    if not options:
        return {"ok": True, "persisted": False, "noOp": True, "applied": {}, "warnings": []}
    await ensure_ready()
    info = (await _describe_widgets([widget_id]))[0] or {}
    if info.get("type") == "WDS_TABLE_WIDGET":
        raise ValueError(
            f"configure_table: {widget_id} is a responsive WDS_TABLE_WIDGET, whose options differ "
            "from TABLE_WIDGET_V2; nothing was written. Set them with update_widgets "
            "(isVisibleSearch, isVisiblePagination, pageSize, isSortable, multiRowSelection)."
        )
    if info.get("type") != "TABLE_WIDGET_V2":
        raise ValueError(
            f"configure_table: {widget_id} is a {info.get('type') or 'missing widget'}, "
            f"not a TABLE_WIDGET_V2"
        )
    widget_id = info["widgetId"]  # a name resolves to the id

    handlers = set(info.get("handlers") or [])
    warnings = []
    if options.get("server_side_pagination") and "onPageChange" not in handlers:
        warnings.append(
            "server_side_pagination is on but the table has no onPageChange — it will never "
            "fetch the next page; wire it with set_widget_events"
        )
    if options.get("client_side_search") is False and "onSearchTextChanged" not in handlers:
        warnings.append(
            "client_side_search is off (server-side search) but there is no "
            "onSearchTextChanged — the search box will not filter anything"
        )
    if options.get("allow_add_new_row") and not (info.get("editableColumns") or []):
        warnings.append(
            "allow_add_new_row is on but no column is editable — the new row cannot be "
            "filled; set editable=true on a column with manage_table_columns"
        )

    props = {_TABLE_OPTIONS[k]: v for k, v in options.items()}
    updates = [{"widget_id": widget_id, "props": props}]
    outcome = _persistence_outcomes(updates, await update_widgets(updates))[0]
    _raise_if_all_failed("configure_table", [outcome])
    return {"ok": True, "persisted": True, "applied": props,
            "warnings": warnings + outcome.get("warnings", [])}


@mcp.tool()
async def set_validation(
    widget_id: str,
    required: bool | None = None,
    regex: str | None = None,
    error_message: str | None = None,
    max_chars: int | None = None,
    min: int | float | None = None,
    max: int | float | None = None,
    min_date: str | None = None,
    max_date: str | None = None,
) -> dict:
    """Set an input widget's validation through the pane's Validation section.

    Rules: `required`, `regex`, `error_message`, `max_chars`, `min`, `max`, `min_date`,
    `max_date`. All literal, all visible in the pane. `error_message` is what the user sees
    when `regex` fails, so set the two together. Omitted/None rules are unchanged.
    Returns `{ok, persisted, applied, warnings}`; an unconfirmed save raises an error."""
    values = locals()
    rules = {key: values[key] for key in _VALIDATION_RULES if values[key] is not None}
    if not rules:
        return {"ok": True, "persisted": False, "noOp": True, "applied": {}, "warnings": []}
    await ensure_ready()
    props = {_VALIDATION_RULES[k]: v for k, v in rules.items()}
    updates = [{"widget_id": widget_id, "props": props}]
    outcome = _persistence_outcomes(updates, await update_widgets(updates))[0]
    _raise_if_all_failed("set_validation", [outcome])
    return {"ok": True, "persisted": True, "applied": props,
            "warnings": outcome.get("warnings", [])}


def _persistence_outcomes(updates: list[dict], results) -> list[dict]:
    """Keep ordered per-target results; missing or mismatched save evidence fails closed."""
    outcomes = []
    for index, update in enumerate(updates):
        target = update["widget_id"]
        result = results[index] if isinstance(results, list) and index < len(results) else None
        outcome = {"widget": target, "ok": False, "persisted": False}
        if not isinstance(result, dict) or result.get("widgetId") != target:
            outcome["error"] = f"save not confirmed for {target}: missing or mismatched result"
        elif result.get("error"):
            outcome["error"] = str(result["error"])
        elif result.get("persisted") is not True:
            outcome["error"] = f"save not confirmed for {target}"
        else:
            outcome.update(ok=True, persisted=True)
        if isinstance(result, dict) and isinstance(result.get("warnings"), list):
            outcome["warnings"] = result["warnings"]
        outcomes.append(outcome)
    return outcomes


def _raise_if_all_failed(tool_name: str, outcomes: list[dict]) -> None:
    if outcomes and not any(outcome["ok"] for outcome in outcomes):
        detail = "; ".join(f"{outcome['widget']}: {outcome['error']}" for outcome in outcomes)
        raise ValueError(f"{tool_name}: {detail}")


@mcp.tool()
async def set_widget_events(events: list[dict]) -> list:
    """Wire widget events the way the property pane's action selector does.

    Each entry `{"widget": <name|id>, "events": {"onClick": {"action": "run_query",
    "query": "q_salvar"}}}`. Supported actions: `run_query` (query), `run_js` (object,
    function), `show_alert` (message, style?), `show_modal`/`close_modal` (modal),
    `navigate_to` (page|url, params?, target?), `store_value` (key, value), `clear_store`,
    `download` (data, name), `copy_to_clipboard` (text), `reset_widget` (widget),
    `set_interval` (callback, ms?, id?), `clear_interval` (id), `post_message` (message).

    Add `on_success`/`on_failure` to chain, or pass `{"code": "{{ ... }}"}` for anything the
    list does not cover. Both are written, but the pane then shows raw code instead of the
    dropdown — the result says which, per event, in `native`.

    Returns `[{widget, event, code, native, ok, persisted, error?}]`, preserving partial
    failures per event. Repeated widget/event pairs are coalesced before saving: the last
    code wins and only that final value is reported. If every target failed, raises an error.
    For a table column's handler use
    `manage_table_columns`, which knows which event each column type fires."""
    by_widget, by_event = {}, {}
    for entry in events or []:
        target = entry.get("widget")
        if not isinstance(target, str) or not target:
            raise ValueError("set_widget_events: widget must be a non-empty id or name")
        for event, spec in (entry.get("events") or {}).items():
            code, native = build_action(spec if isinstance(spec, dict) else {"code": spec})
            by_widget.setdefault(target, {"widget_id": target, "props": {}})["props"][event] = code
            by_event[target, event] = {"widget": target, "event": event, "code": code, "native": native}
    updates, report = list(by_widget.values()), list(by_event.values())
    if updates:
        await ensure_ready()
        # A target given by name resolves to its id, so the saved result can be matched to it;
        # the report keeps the caller's ref.
        refs = [u["widget_id"] for u in updates]
        described = await _describe_widgets(refs)
        for u, d in zip(updates, described):
            if isinstance(d, dict) and not d.get("missing"):
                u["widget_id"] = d["widgetId"]
        outcomes = _persistence_outcomes(updates, await update_widgets(updates))
        for ref, outcome in zip(refs, outcomes):
            outcome["widget"] = ref
        by_target = {outcome["widget"]: outcome for outcome in outcomes}
        for event_result in report:
            event_result.update(by_target[event_result["widget"]])
        _raise_if_all_failed("set_widget_events", outcomes)
    return report


@mcp.tool()
async def delete_widgets(widget_ids: list[str]) -> list:
    """Delete multiple widgets in one tool call. Cascades children, disallowUndo is set."""
    await ensure_ready()
    raw = await client.run_snippet(
        DELETE_WIDGETS_JS,
        json_constants={"WIDGET_IDS": widget_ids or []},
        js_helpers=PERSIST,
    )
    return _as_list(raw)


@mcp.tool()
async def set_widget_bounds(updates: list[dict]) -> list:
    """Move and/or resize multiple widgets in one tool call. Each entry is
    `{"widget_id": <id>, "left": <int>, "top": <int>, "columns": <int>,
    "rows": <int>}` — `left`/`top` set the top-left, `columns`/`rows` set the
    size; any omitted field is preserved per widget. When `rows` is given,
    auto-height widgets are switched to FIXED so the resize sticks (reported as
    `heightModeOverridden`) — EXCEPT TEXT_WIDGET, which always stays AUTO_HEIGHT (its height
    follows the text; `rows` is ignored and a FIXED text is restored to AUTO_HEIGHT, reported
    as `textAutoHeight`). Pass `"fixed_height": true` in the entry to pin a text's height.

    Returns the *effective* box after the layout engine's collision/reflow pass — not an echo of
    the request. When a sibling pushed the widget off the requested position, `moved` is true and
    `requested` carries what you asked for. Persisted with the layout PUT (`persisted: true`)."""
    await ensure_ready()
    await require_grid("set_widget_bounds")
    raw = await client.run_snippet(
        SET_WIDGET_BOUNDS_JS,
        json_constants={"UPDATES": updates or []},
        js_helpers=PERSIST,
    )
    return _as_list(raw)


async def _rename_widgets(updates: list[dict]) -> list:
    raw = await client.run_snippet(
        RENAME_WIDGETS_JS,
        json_constants={"UPDATES": updates, "WAIT_MS": SAGA_WAIT_MS},
        js_helpers=PERSIST,
        timeout=_batch_timeout(updates, SAGA_WAIT_MS),
    )
    return _as_list(raw)


@mcp.tool()
async def rename_widgets(updates: list[dict]) -> list:
    """Rename multiple widgets in one tool call. Each entry is `{"widget_id": <id>,
    "new_name": <str>}`. New names must be valid Appsmith identifiers (alphanumeric,
    can't start with a digit, no spaces). A name already used by a widget, query or JS object is
    refused. References to the old name are rewritten, except when another widget has the same
    name (the entry then carries a `warning`): only the widget asked for is renamed."""
    await ensure_ready()
    return await _rename_widgets(updates or [])


@mcp.tool()
async def list_pages() -> list:
    """List all pages in the current application with id, name, default/hidden flags, and
    which is currently active."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_PAGES_JS)
    return [pick(p, PAGE_FIELDS) for p in (raw or []) if isinstance(p, dict)]


def _anvil_move_entries(updates: list[dict]) -> list[dict]:
    """Check and normalise reparent_widgets entries for a responsive page: `new_parent_id` is
    an alias of `parent_id`, and grid fields are refused. Raises ValueError, moving nothing."""
    problems: list[str] = []
    entries: list[dict] = []
    for i, u in enumerate(updates):
        u = u if isinstance(u, dict) else {}
        label = u.get("widget_id") or f"updates[{i}]"
        if not u.get("widget_id"):
            problems.append(f"{label}: widget_id is required")
        grid = [k for k in ANVIL_GRID_ARGS if u.get(k) is not None]
        if grid:
            problems.append(f"{label}: {', '.join(grid)} — responsive pages have no grid position; "
                            "pass parent_id/after/before")
        parent, alias = u.get("parent_id"), u.get("new_parent_id")
        if parent and alias and parent != alias:
            problems.append(f"{label}: parent_id and new_parent_id differ; new_parent_id is an alias of "
                            "parent_id, pass one")
        entries.append({"widget_id": u.get("widget_id"), "parent_id": parent or alias,
                        "after": u.get("after"), "before": u.get("before")})
    if problems:
        lines = "\n".join(f"  - {p}" for p in problems)
        raise ValueError(f"reparent_widgets: refused {len(problems)} entr{'y' if len(problems) == 1 else 'ies'} "
                         f"on this responsive page; nothing was moved.\n{lines}")
    return entries


@mcp.tool()
async def reparent_widgets(updates: list[dict]) -> list:
    """Reparent multiple widgets in one tool call. Each entry is `{"widget_id": <id>,
    "new_parent_id": <id>}`. If `new_parent_id` is a container/tabs/form (not itself a
    CANVAS_WIDGET), it is auto-redirected to that widget's inner CANVAS_WIDGET (for TABS,
    the first tab's canvas — pass a specific tab's canvas id to target another tab);
    the result reports `redirectedToInnerCanvas`. Position is preserved verbatim — call
    set_widget_bounds afterwards if the new parent's snap dimensions differ.

    **Responsive (Anvil) pages** have no grid: each entry is `{widget_id, parent_id?, after?,
    before?}` (ids or names; `new_parent_id` is accepted as an alias of `parent_id`), and
    `left`/`top`/`columns`/`rows`/`fixed_height` are refused. The targets mean what they mean
    in add_widgets: a Zone → its last row; a Section → a new zone at its end (at most 4); a
    Card → the Zone inside it; `after`/`before` = a widget → a new row right below/above that
    widget's row (or, for a zone, the next/previous slot of its section). A modal/sheet cannot
    be moved. Each move is the editor's own drag-and-drop action, which saves the page. When the
    widget was the only one in a section's only zone, the editor deletes that emptied zone and
    section, reported in `removed`. Result per entry: `{widgetId, widgetName, type, from,
    effectiveParentId, layoutId, removed?, persisted}`, where `persisted` is only true once the
    page re-read from the server shows the widget in its new place (or `error`)."""
    await ensure_ready()
    if await _layout_system("reparent_widgets") == "ANVIL":
        entries = _anvil_move_entries(updates or [])
        if not entries:
            return []
        raw = await client.run_snippet(
            ANVIL_MOVE_WIDGETS_JS,
            json_constants={"UPDATES": entries, "CONFIRM_MS": ANVIL_CONFIRM_MS,
                            "SAVE_IDLE_MS": ANVIL_SAVE_IDLE_MS},
            js_helpers=ANVIL_STRUCTURE,
        )
        return _as_list(raw)
    raw = await client.run_snippet(
        REPARENT_WIDGETS_JS,
        json_constants={"UPDATES": updates or []},
        js_helpers=PERSIST,
    )
    return _as_list(raw)


# A section's zones share 12 columns; the editor holds at most 4 zones per section and never
# drags a zone below 2 columns (ZoneMinColumnWidth in sectionSpaceDistributor/constants.ts).
SECTION_COLUMNS = 12
MAX_SECTION_ZONES = 4
ZONE_MIN_COLUMNS = 2


def _check_zone_widths(widths) -> list[str]:
    """Validate set_section_zones widths. Raises ValueError; returns warnings."""
    if not isinstance(widths, list) or not 1 <= len(widths) <= MAX_SECTION_ZONES:
        n = len(widths) if isinstance(widths, list) else "no"
        raise ValueError(f"set_section_zones: widths must list 1 to {MAX_SECTION_ZONES} zone widths "
                         f"(a section holds at most {MAX_SECTION_ZONES} zones); got {n} item(s)")
    if not all(isinstance(w, int) and not isinstance(w, bool) and w >= 1 for w in widths):
        raise ValueError(f"set_section_zones: every width must be a whole number of columns, at least 1; got {widths}")
    if sum(widths) != SECTION_COLUMNS:
        raise ValueError(f"set_section_zones: widths must sum to {SECTION_COLUMNS} columns; "
                         f"{widths} sums to {sum(widths)}")
    narrow = [i + 1 for i, w in enumerate(widths) if w < ZONE_MIN_COLUMNS]
    if narrow:
        return [f"zone(s) {narrow} are narrower than {ZONE_MIN_COLUMNS} columns, the editor's smallest zone "
                "(its resize handles never go below it); the zone may render too narrow for its content"]
    return []


@mcp.tool()
async def set_section_zones(section_id: str, widths: list[int]) -> dict:
    """Set the zones of a Section on a responsive (Anvil) page: how many there are and how
    wide each one is. `widths` lists the zones left to right in columns of 12: 1 to 4 whole
    numbers, each at least 1, that sum to 12 (e.g. `[8, 4]`, `[4, 4, 4]`, `[12]`).
    `section_id` is the section's id or name (add_widgets reports it in `alsoCreated`).

    Uses the editor's own actions, as the section's property pane does: the zone count first
    (only when it changes), then the widths. Both save the page. More zones are appended empty
    at the end (`addedZones`). Fewer zones are never deleted with their widgets: the editor
    merges the last zones into the last one kept, moving their widgets there (`mergedZones`:
    `{zoneId, zoneName, into, movedWidgets}`). On narrow screens the zones stack.

    Returns `{sectionId, sectionName, zones: [{zoneId, zoneName, width}], addedZones?,
    mergedZones?, renamedDuplicates?, warnings?, persisted}`, read back from the store; `persisted`
    is only true once the page re-read from the server shows the same zones and widths."""
    warnings = _check_zone_widths(widths)
    await ensure_ready()
    if await _layout_system("set_section_zones") != "ANVIL":
        raise ValueError("set_section_zones works on responsive (Anvil) pages only; this app uses a "
                         "fixed layout. Use set_widget_bounds for widths there.")
    raw = await client.run_snippet(
        SET_SECTION_ZONES_JS,
        json_constants={"SECTION_ID": section_id, "WIDTHS": widths, "CONFIRM_MS": ANVIL_CONFIRM_MS,
                        "SAVE_IDLE_MS": ANVIL_SAVE_IDLE_MS},
        js_helpers=ANVIL_STRUCTURE,
    )
    if not isinstance(raw, dict):
        raise RuntimeError("set_section_zones: no result from the editor")
    if raw.get("error") and "zones" not in raw and "persisted" not in raw:
        raise ValueError(f"set_section_zones: {raw['error']}")
    if warnings:
        raw["warnings"] = warnings + list(raw.get("warnings") or [])
    return raw


# How long anvil clear_canvas waits for the editor's delete saga to remove one widget.
ANVIL_DELETE_STEP_MS = 5000


@mcp.tool()
async def clear_canvas() -> dict:
    """Delete every widget directly under MainContainer. Cascades to nested children.

    On responsive (Anvil) pages that is every section (with its zones and widgets) plus any
    modal or sheet, each deleted with the editor's own delete action, which updates the
    layout and saves the page; `persisted` is only true once the server's copy of the page
    shows none of them. Returns `{deleted, persisted, error?}`."""
    await ensure_ready()
    if await _layout_system("clear_canvas") == "ANVIL":
        raw = await client.run_snippet(
            ANVIL_CLEAR_CANVAS_JS,
            json_constants={"CONFIRM_MS": ANVIL_CONFIRM_MS, "SAVE_IDLE_MS": ANVIL_SAVE_IDLE_MS,
                            "STEP_MS": ANVIL_DELETE_STEP_MS},
            js_helpers={"__anvilConfirm": ANVIL_CONFIRM_JS},
        )
    else:
        raw = await client.run_snippet(CLEAR_CANVAS_JS, js_helpers=PERSIST)
    return _as_dict(raw)


@mcp.tool()
async def get_widget(widget_id: str, include_source: bool = False, fields: list[str] | None = None) -> dict:
    """Return the Redux record for a widget — every property currently set, including
    position, type-specific config, and dynamic binding paths. `widget_id` accepts a hex id OR
    a widget name.

    For CUSTOM_WIDGET the `srcDoc`/`uncompiledSrcDoc` source (tens of KB, duplicated) is
    stripped by default and replaced with a `sourceOmitted` byte summary — pass
    `include_source=True` to keep it, or use `get_custom_widget` for the source. Pass
    `fields=[...]` to project down to just those keys (e.g.
    `["dynamicTriggerPathList", "dynamicHeight", "topRow", "leftColumn"]`)."""
    await ensure_ready()
    raw = await client.run_snippet(
        GET_WIDGET_JS,
        json_constants={
            "WIDGET_ID": widget_id,
            "INCLUDE_SOURCE": bool(include_source),
            "FIELDS": fields or [],
        },
    )
    return _as_dict(raw)


@mcp.tool()
async def list_widgets() -> list:
    """Return a light flat map of every widget on the current page — `{id, name, type,
    parentId, leftColumn, topRow, rightColumn, bottomRow, isVisible}` each, sorted top-left
    to bottom-right. The cheap "where is everything / what is this widget called" read;
    `find_widgets` filters by type/props/parent, `export_page` is the whole DSL."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_WIDGETS_JS)
    return _as_list(raw)


@mcp.tool()
async def list_children(parent_id: str) -> list | dict:
    """List only the direct children of a widget or canvas, by id or widget name.

    Returns lightweight id/name/type/position metadata, including Appsmith's default modal
    children. This is a fixed read-only store inspection; it never evaluates caller-provided
    JavaScript."""
    await ensure_ready()
    raw = await client.run_snippet(
        INSPECT_STATE_JS,
        json_constants={"MODE": "list_children", "ARG": {"parent_id": parent_id}},
    )
    return raw if isinstance(raw, (list, dict)) else {"raw": raw}


@mcp.tool()
async def check_layout() -> dict:
    """Diagnose layout/render issues across the current page. First waits (bounded) for
    in-flight queries to settle so loading skeletons aren't mistaken for defects. Returns:

    - `settled` / `pendingQueries`: whether queries were still loading when measured (if
      `settled` is false, re-run before trusting `problems`).
    - `problems`: the widgets that actually look wrong — grid overlaps, content overflow, or
      missing from the DOM for no legitimate reason.
    - `widgets`: every widget with `status` (`ok` | `expected` | `problem`), grid box,
      `overlaps`, rendered pixel box, overflow, and iframe inner scrollHeight (Custom/Iframe).
      A widget missing from the DOM because it's inside a closed modal, an inactive tab, or a
      hidden container is `expected` with an `expectedReason` — not a problem.
    - `layoutByParent`: per container, `rows` (which widgets share a top) and `gaps` (empty
      vertical bands ≥4 rows) — use to catch a widget pushed off its intended row or an
      unintended gap between blocks, which `set_widget_bounds` can't reveal (it echoes the
      requested top, not the effective one).

    Then call set_widget_bounds / update_widgets to fix what's under `problems`."""
    await ensure_ready()
    await require_grid("check_layout")
    raw = await client.run_snippet(CHECK_LAYOUT_JS)
    return _as_dict(raw)


@mcp.tool()
async def lint_design() -> dict:
    """Design lint for the current page — answers "does it look good?" the way check_layout
    answers "is it broken?". Read-only. Flags exactly the things a human reviewer sends back,
    each detectable by rule:

    - `input_without_label`: a labelled input/select with an empty label.
    - `interactive_without_tooltip`: an interactive widget with no tooltip hint.
    - `button_without_icon`: a button with no `iconName`.
    - `hardcoded_color`: a style color set to a raw hex where a theme token exists.
    - `table_raw_column_label`: a visible table column still showing its raw query column name.
    - `table_bad_fallback`: a column `computedValue` whose empty-table fallback is a bare
      identifier (throws `ReferenceError` when empty) instead of `[]`.
    - `modal_binds_query_data`: a widget inside a modal bound to `<query>.data` — make sure the
      open handler re-runs the query before `showModal` (no need to copy data into the store).
    - `binding_hidden_in_ui`: a `{{ }}` on a property whose pane shows a visual control (switch,
      dropdown, colour, Data selector) without JS mode — the maintainer can't see the code.
    - `data_transformed_in_binding`: table/select data shaped inline instead of in the query.
    - `default_widget_name`: widget still named Button1/Table2/... .
    - `automatic_run_behaviour`: a query or JS function left on AUTOMATIC (see set_run_behaviour).
    - `table_visible_id_column`: an id-like table column left visible.
    - `row_misaligned`: side-by-side widgets meant to share a row that start on different rows.
    - `vertical_gap`: an empty band of ≥6 rows above a block in its container.

    Returns `{count, warnCount, findings:[{rule, severity, widget, id, type, detail, ...}]}`."""
    await ensure_ready()
    await require_grid("lint_design")
    raw = await client.run_snippet(LINT_DESIGN_JS)
    return _as_dict(raw)


@mcp.tool()
async def reset_widget_tree(container_id: str) -> dict:
    """Generate the `resetWidget(...)` calls for every stateful descendant of a container/modal,
    so a close/cancel/search handler can clear the whole subtree without hand-listing widgets
    (and silently forgetting one). Read-only — it returns code, it doesn't run it. Paste the
    returned `js` into the handler. `container_id` accepts a hex id or a widget name; for a modal
    the `js` also ends with its `closeModal(...)`.
    Returns `{container, containerType, isModal, widgets:[names], count, js}`."""
    await ensure_ready()
    await require_grid("reset_widget_tree")
    raw = await client.run_snippet(
        RESET_WIDGET_TREE_JS,
        json_constants={"CONTAINER_ID": container_id},
    )
    return _as_dict(raw)


@mcp.tool()
async def create_pages(names: list[str]) -> list:
    """Create multiple blank pages in the current application in one tool call (names of up to 30
    characters, the most Appsmith accepts). Waits for each create to land and returns its real
    `pageId` (or null plus an `error` if it didn't appear), so you can immediately switch_page /
    target it. The editor is left on the last page created."""
    too_long = [n for n in names or [] if len(str(n)) > MAX_PAGE_NAME]
    if too_long:
        raise ValueError(f"create_pages: page names have at most {MAX_PAGE_NAME} characters; nothing was "
                         f"created. Too long: {', '.join(repr(n) for n in too_long)}")
    await ensure_ready()
    raw = await client.run_snippet(
        CREATE_PAGES_JS,
        json_constants={"NAMES": names or [], "WAIT_MS": SAGA_WAIT_MS},
        timeout=_batch_timeout(names, SAGA_WAIT_MS),
    )
    return _as_list(raw)


@mcp.tool()
async def delete_pages(page_ids: list[str]) -> list:
    """Delete multiple pages in one tool call. Returns per entry
    `{id, name, deleted: true}`, confirmed in the editor, or `{id, error}`."""
    return await _delete_entities("page", page_ids)


@mcp.tool()
async def switch_page(page_id: str) -> dict:
    """Switch the editor to a different page — and actually load it. Dispatching the page
    change alone only flips the *selected* page id while the canvas keeps rendering the old
    page, so widget mutations would land on (and corrupt) the wrong page. This fetches and
    renders the target, then waits until the selected and rendered page ids both settle on it.
    It also updates the browser URL to the target page, so a later refresh_page reloads THIS
    page instead of the one the URL still pointed at. Returns `{pageId, switched,
    selectedPageId, renderedPageId, consistent, urlUpdated, url}` (or `error` if it didn't finish
    loading). Prefer this over `navigate` for changing pages mid-build."""
    await ensure_ready()
    raw = await client.run_snippet(
        SWITCH_PAGE_JS,
        json_constants={"PAGE_ID": page_id},
    )
    return _as_dict(raw)


@mcp.tool()
async def get_build_context() -> dict:
    """Report where widget mutations will land, so you can catch a page mismatch before
    writing. Returns `{selectedPageId, renderedPageId, selectedPageName, renderedPageName,
    url, urlPageId, consistent, rootChildren, layoutSystem, applicationId}` (`context: "page"`), or the module
    fields when a package module is open (`context: "module"`). `consistent` is false when the canvas is
    still rendering a different page than the one selected — call switch_page before mutating,
    or the persist layer will refuse the write to avoid corrupting the other page."""
    await ensure_ready()
    raw = await client.run_snippet(GET_BUILD_CONTEXT_JS, js_helpers=LAYOUT)
    return _as_dict(raw)


@mcp.tool()
async def get_eval_errors() -> dict:
    """Return the editor's current evaluation errors — the red binding/query/JS errors on the
    eval dataTree — so you can close the debug loop after wiring bindings. Each entry is
    `{entity, entityType, id, property, message, errorType, binding}` (e.g. a widget property
    whose `{{...}}` references something undefined, a broken query, or a JS parse error).
    Returns `{count, errors}`; an empty list means nothing is currently erroring."""
    await ensure_ready()
    raw = await client.run_snippet(GET_EVAL_ERRORS_JS)
    return _as_dict(raw)


@mcp.tool()
async def find_widgets(where: dict | None = None, widget_type: str | None = None, parent_id: str | None = None) -> dict:
    """Grep the current page's widgets by type, property value, and/or parent — instead of
    hand-writing a canvasWidgets scan in run_command. `widget_type` filters by type (e.g.
    "TABLE_WIDGET_V2"). `where` matches top-level props: a value of `"*"` means "set to a
    non-empty value", anything else is an exact match (e.g. `{"label": "Label"}` finds every input
    still showing the default label). `parent_id` lists just the children of a container/tabs/
    form/modal (pass the container id — it resolves to the inner canvas automatically), e.g. to
    find a fresh modal's default skeleton widgets to delete. Returns
    `{count, widgets:[{id, name, type, matched?}]}`. With no args, lists every widget on the
    page."""
    await ensure_ready()
    raw = await client.run_snippet(
        FIND_WIDGETS_JS,
        json_constants={"WHERE": where or {}, "TYPE": widget_type, "PARENT_ID": parent_id},
    )
    return _as_dict(raw)


@mcp.tool()
async def get_widget_style(widget_id: str) -> dict:
    """Return a widget's resolved style block — color/border/shadow/radius/typography props in one
    read, instead of pulling them one at a time via run_command. Returns
    `{id, name, type, style:{...}}` (only style props actually set on the widget)."""
    await ensure_ready()
    raw = await client.run_snippet(GET_WIDGET_STYLE_JS, json_constants={"WIDGET_ID": widget_id})
    return _as_dict(raw)


@mcp.tool()
async def get_page_background() -> dict:
    """Return the page/artboard background color. `MainContainer.backgroundColor` is often
    "none"/unset (the app then shows the theme background), so this also returns the theme
    background and the `effective` color to use when matching a widget to the page background.
    Returns `{mainContainerBackground, themeBackground, effective}`."""
    await ensure_ready()
    raw = await client.run_snippet(GET_PAGE_BACKGROUND_JS)
    return _as_dict(raw)


@mcp.tool()
async def eval_value(paths: list[str] | str) -> dict:
    """Read the EVALUATED (runtime) value of any binding/property off the eval dataTree — what
    Appsmith actually computed, which the write tools' `applied` summary can't confirm. Each path
    is `"<entityName>.<dotted.path>"` and may include array indices, e.g.
    `["tb_itens.primaryColumns.id_local.selectOptions", "q_users.data[0].name",
    "securityJS.currentUser"]`. Pair with get_eval_errors to close the binding-debug loop.

    Only property names and numeric indexes are accepted — nothing is evaluated as code — and
    token/password/secret-like values are replaced with `[REDACTED]` inside the browser.
    With a list, returns a map of path -> value (null if it doesn't resolve). With a single path
    string, returns `{path, found, value}`."""
    await ensure_ready()
    wanted = [paths] if isinstance(paths, str) else list(paths or [])
    raw = await client.run_snippet(
        INSPECT_STATE_JS,
        json_constants={"MODE": "eval_value", "ARG": {"paths": wanted}},
    )
    if isinstance(paths, str):
        return _as_dict(_first(raw))
    return {p: r.get("value") if r.get("found") else None for p, r in zip(wanted, _as_list(raw))}


@mcp.tool()
async def get_store(keys: list[str] | None = None) -> dict:
    """Return the current `appsmith.store` (the in-memory key/value store that `storeValue` writes
    and `{{appsmith.store.*}}` reads), optionally limited to `keys`. Token/password/secret-like
    keys are replaced with `[REDACTED]` before leaving the browser. Returns `{store:{...}}`."""
    await ensure_ready()
    raw = await client.run_snippet(
        INSPECT_STATE_JS,
        json_constants={"MODE": "get_store", "ARG": {"keys": keys or []}},
    )
    return _as_dict(raw)


@mcp.tool()
async def set_store(entries: list[dict]) -> dict:
    """Write `appsmith.store` values the real way — so you can test a stateful/session-gated app
    without hacking localStorage + reload. Each entry is `{"key", "value", "persist"?}`. The value
    lands in Redux and the eval tree immediately (bindings re-evaluate), mirroring
    `storeValue(key, value, persist)`. `persist: true` also writes the app's persistent store so it
    survives a reload. (JS-object code runs in a worker that can't reach the page, which is why
    storeValue can't be driven directly — this dispatches the same update from the main thread.)
    Returns `{applied:[{key, persist}], keys}` (`keys`: every key now in the store; read values
    with get_store)."""
    await ensure_ready()
    raw = await client.run_snippet(SET_STORE_JS, json_constants={"ENTRIES": entries or []})
    return _as_dict(raw)


@mcp.tool()
async def list_plugins() -> list:
    """List Appsmith plugins available to the current workspace (id, name, packageName, type).
    Use to find a pluginId for create_datasource — common ones: "REST API" (type: API),
    "PostgreSQL", "MongoDB", "MySQL" (type: DB)."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_PLUGINS_JS)
    return [pick(p, PLUGIN_FIELDS) for p in (raw or []) if isinstance(p, dict)]


@mcp.tool()
async def list_datasources() -> list:
    """List datasources in the current workspace (id, name, pluginId, workspaceId).
    Use the id with create_query."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_DATASOURCES_JS)
    return [pick(d, DATASOURCE_FIELDS) for d in (raw or []) if isinstance(d, dict)]


@mcp.tool()
async def get_datasource(datasource_id: str) -> dict:
    """Return a datasource's effective per-environment configuration with secrets masked.

    `datasource_id` accepts an id or name. Passwords, tokens, secrets, API keys, private
    keys, and sensitive header values are replaced with `[REDACTED]` inside the browser
    before the result crosses the MCP boundary."""
    await ensure_ready()
    raw = await client.run_snippet(
        INSPECT_STATE_JS,
        json_constants={
            "MODE": "get_datasource",
            "ARG": {"datasource_id": datasource_id},
        },
    )
    return _as_dict(raw)


@mcp.tool()
async def list_queries() -> list:
    """List queries (a.k.a. actions) for the currently open application."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_QUERIES_JS)
    return [pick(q, QUERY_FIELDS) for q in (raw or []) if isinstance(q, dict)]


@mcp.tool()
async def get_queries(query_ids: list[str] | None = None) -> list:
    """Return the full configuration of queries — each query's `actionConfiguration`
    (httpMethod, path, headers, body, pluginSpecifiedTemplates, formData, ...) plus
    id/name/pageId/pluginId/datasourceId/runBehaviour. Pass a list of ids to filter;
    omit it (or pass an empty list) to return them all. Symmetric to get_js_objects —
    use it to read an existing query's config so you can replicate or edit it. Literal values
    in Authorization/API-key headers are replaced with `[REDACTED]`; binding expressions are
    preserved."""
    await ensure_ready()
    raw = await client.run_snippet(
        GET_QUERIES_JS,
        json_constants={"IDS": query_ids or []},
    )
    return _as_list(raw)


@mcp.tool()
async def create_datasources(datasources: list[dict]) -> list:
    """Create multiple datasources in one tool call via Appsmith's REST API. Each entry is
    `{"name", "plugin_id", "url"?, "datasource_config"?, "workspace_id"?}`. If
    `datasource_config` is omitted, a per-plugin template is filled in (REST/GraphQL,
    Postgres/MySQL/Mongo) per entry's pluginPackageName. For REST you can pass just `url`.
    DB templates have empty host/port/credentials — populate them via `datasource_config`
    for a working connection. `workspace_id` defaults to the currently selected workspace.
    The Redux list is refetched once at the end."""
    reject_redacted(datasources or [])
    await ensure_ready()
    raw = await client.run_snippet(
        CREATE_DATASOURCES_JS,
        json_constants={
            "DATASOURCES": datasources or [],
            "DEFAULTS": DATASOURCE_CONFIG_DEFAULTS,
        },
    )
    return _as_list(raw)


@mcp.tool()
async def create_queries(queries: list[dict]) -> list:
    """Create multiple queries bound to datasources in one tool call via Appsmith's REST
    API. Each entry is `{"name", "datasource_id", "action_config"?, "page_id"?,
    "dynamic_binding_paths"?}`. If `action_config` is omitted, a per-plugin default is used:
    REST → GET / with empty headers/params; SQL DBs → `SELECT 1;`; Mongo → FIND with `{}`
    and limit 10. `page_id` defaults to the currently open page.

    For a REST POST/PUT with a JSON body, pass `json_body` (an object) — either as a top-level
    entry key or inside `action_config` — and it's serialized into the plugin's `body` string with
    smart `{{ }}` substitution enabled and a `Content-Type: application/json` header added (the
    plugin ignores the n8n-style `sendBody`/`specifyBody`/`jsonBody` keys; passing those warns).

    Bindings are registered automatically: any `{{...}}` in `action_config` (path, body,
    headers[].value, queryParameters[].value, ...) is detected and added to the query's
    `dynamicBindingPathList` so it actually evaluates — no more literal `{{ }}` going to the
    request ("Illegal character in path..."). Pass `dynamic_binding_paths` (a list of dotted
    keys relative to actionConfiguration) only to force extra paths. Literal values in
    Authorization/API-key headers are refused before reaching the browser; use a binding.
    `run_behaviour` (`MANUAL` default, `ON_PAGE_LOAD`, `AUTOMATIC`) is applied at creation.
    The Redux action list is refetched once at the end.

    A workflow query (runs or reads a workflow from the app) takes `workflow` instead of
    `datasource_id`: `{"name", "workflow": {"workflow_id", "request_type": "trigger" |
    "get_requests" | "resolve_requests", "trigger_data"? (object or "{{...}}"), "request_status"?,
    "limit"?, "skip"?, "request_id"?, "resolution"?, "metadata"?}}`. The workflow must be in the
    app's workspace (list_workflows)."""
    known_workflows = await _workspace_workflow_ids(queries)
    prepped, warnings_by_index = [], {}
    for i, q in enumerate(queries or []):
        if isinstance(q, dict) and q.get("workflow") is not None:
            prepped.append(_workflow_query_entry(q, known_workflows))
            continue
        entry, warns = _prep_query_entry(q)
        config = entry.get("action_config")
        if config is not None:
            if not isinstance(config, dict):
                raise ValueError("action_config must be an object")
            prepared, binding_paths = prepare_action_configuration(config)
            entry["action_config"] = prepared
            entry["dynamic_binding_paths"] = binding_paths + [
                p for p in (q.get("dynamic_binding_paths") or []) if p not in binding_paths
            ]
        else:
            entry.setdefault("dynamic_binding_paths", [])
        prepped.append(entry)
        if warns:
            warnings_by_index[i] = warns
    await ensure_ready()
    raw = await client.run_snippet(
        CREATE_QUERIES_JS,
        json_constants={
            "QUERIES": prepped,
            "DEFAULTS": QUERY_ACTION_CONFIG_DEFAULTS,
            "REFETCH_WAIT_MS": REFETCH_WAIT_MS,
        },
    )
    return _with_warnings(raw, warnings_by_index)


@mcp.tool()
async def update_queries(updates: list[dict]) -> list:
    """Update multiple queries in one tool call. Each entry is `{"query_id",
    "action_config"?, "name"?, "run_behaviour"?, "dynamic_binding_paths"?, "datasource_id"?}`.
    `datasource_id` repoints the query at a saved datasource of the same plugin (e.g. move a
    REST query off an embedded/inline URL onto a shared datasource; its `path` stays relative
    to the datasource URL). (to change when a
    query runs prefer `set_run_behaviour`, which also refreshes the on-load set). `action_config`
    is shallow-merged into the existing actionConfiguration per entry, so you can change just
    `httpMethod` or `body` without re-sending the rest.

    For a REST POST/PUT JSON body, pass `json_body` (an object) — top-level or inside
    `action_config` — and it's serialized into the plugin's `body` string with smart `{{ }}`
    substitution and a `Content-Type: application/json` header (the plugin ignores n8n-style
    `sendBody`/`specifyBody`/`jsonBody`; passing those warns). Empty `{"key":"","value":""}` rows in
    headers/queryParameters are dropped so repeated updates don't accumulate blank rows.

    The query's `dynamicBindingPathList` is recomputed from the final actionConfiguration on
    every update, so `{{...}}` in path/body/headers/queryParameters is registered and actually
    evaluated (this also repairs queries that were saved without binding paths). Pass
    `dynamic_binding_paths` only to force extra dotted keys. Literal values in
    Authorization/API-key headers are refused before the update reaches the browser, and so is the
    `[REDACTED]` that get_queries shows for a stored secret: leave that key out and it is kept. The
    editor has the new version when this returns (or the entry carries a warning)."""
    prepped, warnings_by_index = [], {}
    for i, u in enumerate(updates or []):
        # Only the patch goes to the browser, which merges it into the stored configuration (the
        # copy the tools read has its secrets replaced) and recomputes the binding paths.
        entry, warns = _prep_query_entry(u, updating=True)
        config = entry.get("action_config")
        if config is not None:
            if not isinstance(config, dict):
                raise ValueError("action_config must be an object")
            entry["action_config"], _ = prepare_action_configuration(config)
        prepped.append(entry)
        if warns:
            warnings_by_index[i] = warns
    await ensure_ready()
    raw = await client.run_snippet(
        UPDATE_QUERIES_JS,
        json_constants={"UPDATES": prepped, "REFETCH_WAIT_MS": REFETCH_WAIT_MS},
    )
    return _with_warnings(raw, warnings_by_index)


@mcp.tool()
async def execute_queries(
    query_ids: list[str],
    resolve_bindings: bool = True,
    max_rows: int = 50,
    timeout_seconds: int = 30,
    max_bytes: int = 40000,
    preview: bool = False,
    await_eval: bool = True,
) -> list:
    """Run only READ-ONLY queries by id and return their responses.

    Before dispatch, every action is checked by a fail-closed policy. SQL accepts only one
    `SELECT` or `WITH ... SELECT`; REST accepts GET/HEAD; GraphQL accepts queries; MongoDB
    accepts FIND/COUNT/DISTINCT and AGGREGATE without `$out`/`$merge`. Mutations, stored
    procedures, multiple SQL statements, unknown plugins, and ambiguous configurations are
    returned with `blocked=true` and are never dispatched.

    With `resolve_bindings=true` (default) the query runs through Appsmith's own Run action, so
    `{{...}}` bindings are evaluated against the current page state exactly like clicking Run;
    array bodies are capped at `max_rows` (`-1` for all; `rowCount` keeps the real size) and
    `timeout_seconds` bounds the wait. With `resolve_bindings=false` the saved action is executed
    through the REST API (`{ok, statusCode, isExecutionSuccess, body}` plus
    `messages`/`pluginErrorDetails`/`error`).

    With `await_eval` (default true, REST path), it first waits (bounded ~4s) for the eval worker to sync
    `appsmith.store` before running — so a query whose header/body binds `{{appsmith.store.*}}`
    doesn't resolve against a stale value right after `set_store` or a session-token refresh
    (feedback 3.2). If the worker doesn't confirm the sync in time, the result carries an
    `evalSyncWarning`. When you've just refreshed an auth/session token, run the query once more (or
    `refresh_page` first) if the first call still reports the old auth state.

    Large responses (e.g. a 150KB RSS feed) blow the tool-result token budget, so a `body`
    whose serialized size exceeds `max_bytes` (default 40000) is replaced with
    `{__truncated__: true, totalBytes, returnedBytes, preview}` — the head of the payload plus
    the real size, enough to inspect the shape without dumping the whole thing. Raise `max_bytes`
    to get more, or set `preview=True` to force a small sample (2KB) regardless.

    Note: `body` is the plugin's single returned result set. A stored procedure that emits
    several result sets (e.g. an intermediate `SELECT` before a final one) only exposes the
    last through this API — use `SET NOCOUNT ON` and return one result set to get what you
    expect."""
    await ensure_ready()
    decisions, allowed_ids = await _assess_queries(list(query_ids or []))

    raw = []
    if allowed_ids and resolve_bindings:
        raw = await client.run_snippet(
            RUN_ACTIONS_JS,
            json_constants={
                "ACTION_IDS": allowed_ids,
                "MAX_ROWS": int(max_rows),
                "TIMEOUT_MS": int(timeout_seconds) * 1000,
            },
        )
    elif allowed_ids:
        raw = await client.run_snippet(
            EXECUTE_QUERIES_JS,
            json_constants={"ACTION_IDS": allowed_ids, "AWAIT_EVAL": bool(await_eval)},
        )
    executed = [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []
    _truncate_bodies(executed, 2000 if preview else int(max_bytes))

    executed_by_id: dict[str, deque] = defaultdict(deque)
    for item in executed:
        if item.get("id"):
            executed_by_id[item["id"]].append(item)

    result: list[dict] = []
    for query_id, blocked in decisions:
        if blocked is not None:
            result.append(blocked)
        elif executed_by_id[query_id]:
            result.append(executed_by_id[query_id].popleft())
        else:
            result.append({
                "id": query_id,
                "ok": False,
                "blocked": False,
                "error": "The query was allowed but returned no result.",
            })
    return result


@mcp.tool()
async def set_page_load_actions(query_ids: list[str], enable: bool = True) -> dict:
    """Make queries run when the page loads (or stop them from doing so) — `set_run_behaviour`
    covers this and JS functions too. The
    capability that was missing (feedback §5: a query set to ON_PAGE_LOAD never fired because the
    page's `layoutOnLoadActions` was never regenerated, so panels/tables came up empty on open).

    For each id it sets the action's `runBehaviour` to `ON_PAGE_LOAD` (or `MANUAL` when
    `enable=False`), then re-saves the CURRENT page's layout so the Appsmith server recomputes
    `layoutOnLoadActions` — the actual on-load schedule the runtime executes. This replaces the
    custom-widget `onLoad`-event workaround.

    Targets must belong to the currently loaded page (the layout recompute is per-page) — switch_page
    to the page that owns the queries first. Returns `{results:[{id, name, runBehaviour}|{id,
    error}], layoutRecomputed, layoutOnLoadActions:[{id, name}]}` — `layoutOnLoadActions` is read
    back from the server so you can confirm the query is now scheduled. Takes effect on the next page
    load (refresh_page to see it run now)."""
    await ensure_ready()
    raw = await client.run_snippet(
        SET_PAGE_LOAD_ACTIONS_JS,
        json_constants={"ACTION_IDS": query_ids or [], "ENABLE": bool(enable)},
        js_helpers=PERSIST,
        wait_for_save=True,
    )
    return _as_dict(raw)


@mcp.tool()
async def set_run_behaviour(items: list[dict]) -> dict:
    """Set the "Run behaviour" of queries and JS functions — the editor's Manual / Automatic /
    On page load dropdown — on the current page (or package module).

    Each item is `{"query": <name|id>, "behaviour"}` or `{"js_object": <name|id>, "function":
    <name>, "behaviour"}`, with behaviour one of `MANUAL`, `ON_PAGE_LOAD`, `AUTOMATIC`,
    `ON_PAGE_UNLOAD`.

    Rule: MANUAL is the default — call the query/function from the event that needs it. Use
    ON_PAGE_LOAD only for what the screen must show when it opens. AUTOMATIC re-runs on EVERY
    change of anything it references (and on load), so it is refused unless the item carries a
    `reason` explaining why it must react automatically. `lint_design` flags every AUTOMATIC entity.

    The server recomputes the on-load set immediately (no layout save needed). Returns
    `{results:[{target, id, runBehaviour, reason?}|{error}], onLoad:[{id, name}]}`."""
    await ensure_ready()
    raw = await client.run_snippet(SET_RUN_BEHAVIOUR_JS, json_constants={"ITEMS": items or []})
    return _as_dict(raw)


@mcp.tool()
async def delete_queries(query_ids: list[str]) -> list:
    """Delete multiple queries in one tool call. Returns per entry
    `{id, name, deleted: true}`, confirmed in the editor, or `{id, error}`."""
    return await _delete_entities("query", query_ids)


@mcp.tool()
async def update_datasources(updates: list[dict]) -> list:
    """Update multiple datasources in one tool call. Each entry is `{"datasource_id",
    "name"?, "datasource_config"?}`. `datasource_config` is shallow-merged into the
    current datasourceConfiguration across every environment storage per entry, so you
    can change just `url` or `authentication.password` without re-sending the whole
    config. The Redux datasource list is refetched once at the end."""
    reject_redacted(updates or [])
    await ensure_ready()
    raw = await client.run_snippet(
        UPDATE_DATASOURCES_JS,
        json_constants={"UPDATES": updates or []},
    )
    return _as_list(raw)


@mcp.tool()
async def delete_datasources(datasource_ids: list[str]) -> list:
    """Delete multiple datasources in one tool call. Returns per entry
    `{id, name, deleted: true}`, confirmed in the editor, or `{id, error}`."""
    return await _delete_entities("datasource", datasource_ids)


@mcp.tool()
async def dump_state(verbose: bool = False, sections: list[str] | None = None) -> dict:
    """Return the state of the currently open Appsmith application.

    Always returns `url`, `application`, `pages`, and `widgets` (the canvas as a
    nested tree of id/name/type/parent/position/children starting at MainContainer).
    With `verbose=False` (default) that lightweight shape is all you get.

    Pass `verbose=True` to also carry every property set on each widget node, plus
    top-level `datasources` (with connection storage), `queries` (with their
    actionConfiguration), `jsObjects` (with their bodies), and a derived
    `connections` list mapping widget property/trigger paths to the queries/JS
    objects/datasources they bind to by name.

    A full verbose dump can be large enough to blow the token budget. Narrow it with
    `sections` — any subset of `["widgets", "queries", "jsObjects", "datasources",
    "connections"]`; only those verbose sections are included (widget per-node
    `properties` are gated behind `"widgets"`). Omit `sections` (or pass an empty
    list) for the full verbose dump. A non-empty `sections` takes precedence over `verbose`
    (it enables just those sections even with `verbose=False`)."""
    await ensure_ready()
    raw = await client.run_snippet(
        DUMP_STATE_JS,
        json_constants={"VERBOSE": verbose, "SECTIONS": sections or []},
    )
    return _as_dict(raw)


@mcp.tool()
async def list_themes() -> list:
    """List the themes available to the current application — built-in plus any saved
    custom themes. Each entry has id, name, displayName, and isSystemTheme."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_THEMES_JS)
    return _as_list(raw)


@mcp.tool()
async def get_current_theme() -> dict:
    """Return the currently selected theme for the open application, including its
    `properties.{colors, fontFamily, borderRadius, boxShadow}` — the values widgets
    bind to via {{appsmith.theme.*}}."""
    await ensure_ready()
    raw = await client.run_snippet(GET_CURRENT_THEME_JS)
    return _as_dict(raw)


@mcp.tool()
async def set_theme(theme_id: str) -> dict:
    """Switch the application to a different theme by id. Use list_themes to find ids."""
    await ensure_ready()
    raw = await client.run_snippet(
        SET_THEME_JS,
        json_constants={"THEME_ID": theme_id},
    )
    return _as_dict(raw)


@mcp.tool()
async def save_custom_theme(name: str) -> dict:
    """Save the current theme (with any local edits) as a named custom theme. The new
    theme appears in list_themes for future set_theme calls."""
    await ensure_ready()
    raw = await client.run_snippet(
        SAVE_CUSTOM_THEME_JS,
        json_constants={"NAME": name},
    )
    return _as_dict(raw)


@mcp.tool()
async def delete_custom_themes(themes: list[dict]) -> list:
    """Delete multiple saved custom themes in one tool call. Each entry is
    `{"theme_id", "name"?}`. `name` is looked up from the themes list per entry if
    omitted."""
    await ensure_ready()
    raw = await client.run_snippet(
        DELETE_CUSTOM_THEMES_JS,
        json_constants={"THEMES": themes or []},
    )
    return _as_list(raw)


@mcp.tool()
async def update_theme(properties: dict) -> dict:
    """Patch the current theme's properties. Pass a dict keyed by section
    (`colors`, `fontFamily`, `borderRadius`, `boxShadow`) whose values are dicts of
    keys to override. Example: {"colors": {"primaryColor": "#1a73e8"}, "fontFamily": {"appFont": "Inter"}}."""
    await ensure_ready()
    raw = await client.run_snippet(
        UPDATE_THEME_JS,
        json_constants={"PROPERTIES": properties or {}},
    )
    return _as_dict(raw)


@mcp.tool()
async def list_widget_types(family: str | None = None) -> list:
    """List every widget type for which a property schema is available.

    `family` filters: `"classic"` (the fixed/auto-layout widgets) or `"responsive"` (the
    Anvil layout: Section, Zone and the WDS_* widgets). Omit it for all types."""
    return sorted(t for t, schema in WIDGET_PROPS.items()
                  if family is None or schema.get("family", "classic") == family)


@mcp.tool()
async def list_icon_names(query: str | None = None) -> dict:
    """List valid `iconName` values for NATIVE icon-bearing widgets (ICON_WIDGET,
    ICON_BUTTON_WIDGET, BUTTON_WIDGET, MENU_BUTTON_WIDGET, and table `iconButton` columns).

    These are Blueprint (`@blueprintjs/icons`) names in kebab-case — a DIFFERENT set from the
    webfont (Tabler/Font Awesome) you load inside a Custom Widget. The same string can differ:
    `"robot"` renders in a custom widget's Tabler markup but is BLANK on a native ICON_WIDGET
    (an invalid iconName renders nothing, with no error). Pass `query` to filter by substring
    (e.g. "cart" → "shopping-cart", "arrow" → all arrows). If nothing matches for a native
    widget, use a Custom Widget with your own icon font instead.

    Returns `{count, iconSet: "blueprint", names}`."""
    names = find_icon_names(query)
    return {"count": len(names), "iconSet": "blueprint", "names": names}


@mcp.tool()
async def get_widget_schema(widget_type: str, property_name: str | None = None) -> dict:
    """Return the full property schema for a widget — defaults, meta properties, and
    every configurable property with its label, controlType, validation, options, and
    section. Use `property_name` to drill into a single property. Use the property
    names with update_widget."""
    schema = WIDGET_PROPS.get(widget_type)
    if schema is None:
        return {"error": f"unknown widget_type {widget_type}", "known": sorted(WIDGET_PROPS.keys())}
    if property_name is None:
        return schema
    prop = (schema.get("properties") or {}).get(property_name)
    if prop is None:
        return {
            "error": f"unknown property {property_name} on {widget_type}",
            "knownProperties": sorted((schema.get("properties") or {}).keys()),
        }
    return {"widgetType": widget_type, "property": property_name, **prop}


COLUMN_CONSTANTS = {"COLUMN_PROPS": sorted(TABLE_COLUMN_PROPS), "COLUMN_EVENTS": COLUMN_EVENT_BY_TYPE}


@mcp.tool()
async def manage_table_columns(
    widget_id: str,
    add: list | None = None,
    remove: list | None = None,
    reorder: list | None = None,
    configure: list | None = None,
    from_schema: list | None = None,
    hide_unlisted: bool = False,
    allow_bindings: list[str] | None = None,
) -> dict:
    """Add, remove, reorder, configure, or seed columns on a TABLE_WIDGET_V2 in one call.

    - `add`: new columns. Each `{"id", "label"?, "columnType"?, "onClick"?, ...}` — defaults
      match Appsmith's "+" button. Numeric columns auto-align RIGHT; `id`/`*_id`/`id_*`
      columns start hidden (override with explicit `align`/`hidden`).
    - `configure`: tidy existing columns declaratively, no dotted paths:
      `[{"id", "label"?, "width"?, "align"?: "LEFT"|"CENTER"|"RIGHT", "hidden"?: bool,
      "columnType"?, "editable"?, "currencyCode"?, "decimals"?, "dateInputFormat"?,
      "dateOutputFormat"?, <any other column property or on* handler>}]`. Replaces the ~20-key
      dotted-path block; `add` takes the same keys. Ids that don't exist yet, keys that are not a
      column property and handlers that column type never fires come back in `ignored`
      (primaryColumns only exists once the table has data — use `from_schema` or
      connect_widget_data).
    - `hide_unlisted`: hide every column not named in `configure`/`from_schema` — the "show
      only these" shortcut.
    - `from_schema`: seed columns before any data exists (a data-bound table only materializes
      columns once a row arrives). Each `{"id", "columnType"?}` (or a bare column name) builds a
      data-mirror column with the correct `[]`-fallback computedValue + binding paths, so columns
      render immediately. An existing column is kept, except that a broken empty-table
      fallback in its computedValue is repaired (`repaired`): the fix for get_render_health's
      `tableColumnFallback`.
    - `remove`: column ids to drop. `reorder`: desired full id order (unlisted keep trailing order).

    Action columns: pass `"onClick": "{{ ... }}"` (+ optional `"buttonLabel"`, `"buttonColor"`,
    `"buttonVariant"`, `"isDisabled"`, or `"columnType": "iconButton"` with `"iconName"`) to make an
    action column — defaults to `columnType: "button"` and registers the onClick as a trigger so it
    fires (a text column's onClick is evaluated as data → "Data fields cannot execute framework
    actions"). For a menu use `"columnType": "menuButton"` with `"menuItems"`. Inside the onClick,
    read the clicked row via `{{ <table>.triggeredRow }}` — NOT `selectedRow` (which doesn't change
    when an action button is clicked).

    Per-row dynamic cell props (`buttonLabel`/`buttonColor`/`buttonVariant`/`isDisabled`/`isCompact`)
    may reference the row directly, e.g. `"buttonLabel": "{{ currentRow.banido ? 'Reativar' :
    'Inativar' }}"` and `"buttonColor": "{{ currentRow.banido ? '#16A34A' : '#D97706' }}"` — they're
    auto-wrapped in `<table>.processedTableData.map((currentRow, currentIndex) => ( ... ))` and
    registered as bindings so they evaluate per row instead of rendering the literal `{{ currentRow…`
    text. A static value (no `{{ }}`) passes through unchanged. Any column handler (`on*`) is
    registered as a trigger.

    ROW_LEVEL inline edit (Save/Discard buttons): add an `editActions` column —
    `add=[{"id": "row_actions", "columnType": "editActions", "onSave": "{{ q_save.run() }}",
    "onDiscard": "{{ q_reload.run() }}", "saveLabel"?, "discardLabel"?}]`. Both handlers are
    required (a partial editActions column breaks the whole table, so it is refused into
    `rejected`); the table switches to `inlineEditingSaveOption: "ROW_LEVEL"`
    (`rowLevelEditEnabled`). Make data columns editable with `configure=[{"id", "editable": true}]`.

    A binding on a column property the column editor shows as a switch/dropdown/colour (e.g.
    `hidden`, `editable`, `align`, `columnType`) is refused, because that control cannot display
    code. Per-row expressions (`{{ currentRow... }}`), `computedValue` and inline-edit
    `validation` are the column editor's own format and always pass. Authorise anything else by
    path: `allow_bindings=["<widget_id>.primaryColumns.<col>.<prop>"]`."""
    await ensure_ready()
    # A bare column name is the same as `{"id": name}` (it used to make a column "undefined").
    from_schema = [{"id": c} if isinstance(c, str) else c for c in (from_schema or [])]
    column_problems, _ = validate_panel_writes(
        [
            {
                "label": f"{widget_id}.primaryColumns.{spec.get('id')}",
                "type": "TABLE_WIDGET_V2",
                "column_prop": True,
                "props": {k: v for k, v in spec.items() if k != "id"},
            }
            for spec in list(add or []) + list(configure or [])
            if isinstance(spec, dict) and spec.get("id")
        ],
        UI_CONTROLS_BY_TYPE,
        allow_bindings=allow_bindings,
    )
    if column_problems:
        raise ValueError(format_problems(column_problems, "manage_table_columns"))
    raw = await client.run_snippet(
        MANAGE_TABLE_COLUMNS_JS,
        json_constants={
            "WIDGET_ID": widget_id,
            "ADD": add or [],
            "REMOVE": remove or [],
            "REORDER": reorder or [],
            "CONFIGURE": configure or [],
            "FROM_SCHEMA": from_schema or [],
            "HIDE_UNLISTED": bool(hide_unlisted),
            **COLUMN_CONSTANTS,
        },
        js_helpers=PERSIST,
    )
    return _as_dict(raw)


@mcp.tool()
async def connect_widget_data(
    widget_id: str,
    query: str,
    columns: list | None = None,
    hide_unlisted: bool = False,
    label_field: str | None = None,
    value_field: str | None = None,
) -> dict:
    """Connect a TABLE_WIDGET_V2 / SELECT_WIDGET / MULTI_SELECT_WIDGET_V2 to a query exactly like
    picking it in the property pane's Data dropdown — the preferred way to feed data to a native
    widget, so whoever maintains the page sees the query selected (not an empty field or a JS blob).

    `query` is the query name (or id) on the current page. The widget gets `{{<query>.data}}`
    (no JS mode). Put filtering/renaming/formatting in the query's SQL, not in the binding.

    Tables: data columns are generated from the query's last result the way the editor generates
    them (isDerived:false, `processedTableData.map` computedValue), with readable labels
    ("valor_total" → "Valor total"), id-like columns hidden, numbers right-aligned, ISO dates as
    date columns shown as DD/MM/YYYY [HH:mm], booleans as checkboxes. The table's custom (derived)
    columns are kept. Run the query first (execute_queries) so there is a result to read; with no
    result, pass `columns` to seed them. `columns` = `[{"id", "label"?, "columnType"?, "width"?,
    "align"?, "hidden"?, "currencyCode"?, "decimals"?, "dateInputFormat"?, "dateOutputFormat"?}]`
    refines the generated columns (currency defaults to BRL with 2 decimals) and sets their order
    first; `hide_unlisted` hides every data column not listed.
    When the editor has no result yet, the query is run once to learn the columns, if the
    read-only policy of execute_queries allows it (one that could write is never run).

    Selects: pass `label_field` / `value_field` (query column names) → `optionLabel`/`optionValue`;
    the sample default selection is cleared.

    Returns `{widgetId, query, tableData|sourceData, columns?, persisted}` or `{error}`."""
    await ensure_ready()

    async def run(sample):
        return await client.run_snippet(
            CONNECT_WIDGET_DATA_JS,
            json_constants={
                "WIDGET_ID": widget_id,
                "QUERY": query,
                "COLUMNS": columns or [],
                "HIDE_UNLISTED": bool(hide_unlisted),
                "LABEL_FIELD": label_field,
                "VALUE_FIELD": value_field,
                "SAMPLE": sample,
                **COLUMN_CONSTANTS,
            },
            js_helpers=WIDGET_WRITE,
        )

    raw = await run(None)
    if isinstance(raw, dict) and raw.get("needsSample"):
        # The table needs one result to generate its columns. Run the query only when it passes
        # the read-only execution policy; never execute anything that could write.
        sample, note, res = [], None, None
        instance = raw.get("instanceId")
        decisions, allowed = await (_assess_instances([instance]) if instance else _assess_queries([raw["queryId"]]))
        if not allowed:
            note = f"{query} was not run to read its columns: {decisions[0][1]['error']} — pass `columns`"
        elif instance:
            res = await _instances("run", {"instances": allowed})
        else:
            res = await client.run_snippet(EXECUTE_QUERIES_JS, json_constants={"ACTION_IDS": allowed, "AWAIT_EVAL": True})
        if res is not None:
            first = res[0] if isinstance(res, list) and res else {}
            if isinstance(first.get("body"), list):
                sample = first["body"]
            else:
                note = f"running {query} to read its columns failed: {first.get('error')}"
        raw = await run(sample)
        if note and isinstance(raw, dict):
            raw["warning"] = "; ".join(filter(None, (note, raw.get("warning"))))
    return _as_dict(raw)


@mcp.tool()
async def manage_tabs(
    widget_id: str,
    add: list | None = None,
    remove: list | None = None,
    reorder: list | None = None,
) -> dict:
    """Add, remove, or reorder tabs on a TABS_WIDGET. Each `add` entry is `{"label"?: str}`
    — Appsmith generates the tab id and creates the child Canvas; if `label` is given
    it overrides the auto-generated "Tab N". `remove` is a list of tab ids. `reorder`
    is the desired full list of tab ids in order. Removing the default tab makes the first
    one left the default (reported in `defaultTab`)."""
    await ensure_ready()
    await require_grid("manage_tabs")
    raw = await client.run_snippet(
        MANAGE_TABS_JS,
        json_constants={
            "WIDGET_ID": widget_id,
            "ADD": add or [],
            "REMOVE": remove or [],
            "REORDER": reorder or [],
        },
        js_helpers=PERSIST,
    )
    return _as_dict(raw)


@mcp.tool()
async def list_js_objects() -> list:
    """List JS objects (collections) in the current application — id, name, pageId,
    and the function ids/names declared in each."""
    await ensure_ready()
    raw = await client.run_snippet(LIST_JS_OBJECTS_JS)
    return [pick(j, JS_OBJECT_FIELDS) for j in (raw or []) if isinstance(j, dict)]


@mcp.tool()
async def get_js_objects(js_object_ids: list[str] | None = None) -> list:
    """Return the full source of JS objects — each object's `body`, every
    function's `body`, and declared `variables`, plus id/name/pageId. Pass a list
    of ids to filter; omit it (or pass an empty list) to return them all."""
    await ensure_ready()
    raw = await client.run_snippet(
        GET_JS_OBJECTS_JS,
        json_constants={"IDS": js_object_ids or []},
    )
    return _as_list(raw)


@mcp.tool()
async def patch_js_objects(edits: list[dict]) -> list:
    """Make targeted string replacements in JS object bodies without rewriting them.

    Each edit is `{"target_id", "old", "new", "replace_all"?}` where `target_id`
    is a JS object id. `old` is matched literally; if it occurs more than once the
    edit fails unless `replace_all` is true (then every occurrence is replaced). Several edits
    of the same object build on each other, in order. The object must belong to the open page.

    Per-edit result reports `replacements` (count), `functionNames` and `persisted` (true only
    once the server has the new code), or an `error` (target not found / on another page / `old`
    not found / ambiguous match / save not confirmed)."""
    await ensure_ready()
    raw = await client.run_snippet(
        PATCH_JS_OBJECTS_JS,
        json_constants={"EDITS": edits or [], "SAVE_WAIT_MS": JS_SAVE_WAIT_MS},
        timeout=_batch_timeout(edits, JS_SAVE_WAIT_MS),
    )
    return _as_list(raw)


@mcp.tool()
async def patch_widget_code(edits: list[dict]) -> list:
    """Make targeted string replacements in a Custom Widget's code without rewriting it.

    Each edit is `{"widget_id", "field", "old", "new", "replace_all"?}` where
    `field` is one of `html`, `css`, or `js`. `old` is matched literally first; if that
    fails it retries with a token-preserving normalized match (whitespace between tokens is
    ignored, but never inside strings/identifiers) so re-indented/prettified code still
    matches — the result reports `matchMode` (`literal` or `normalized`). If `old` occurs more
    than once the edit fails unless `replace_all` is true.

    To apply the SAME edit to several identical widgets in one call, pass `"widget_ids":
    [id1, id2, ...]` instead of `widget_id` — the edit is fanned out to each, with a per-widget
    result. Fan-out only reaches widgets on the CURRENTLY LOADED page: an id on another page returns
    an actionable "not found" telling you to switch_page first. For a component replicated across
    pages (e.g. a navbar as N custom widgets), the reliable pattern is: on each page, switch_page to
    it and apply the edit there — or edit one copy and, on that same page, sync_custom_widget to the
    others on that page. (For a large rewrite where matching `old` is fragile, prefer
    set_custom_widget_code, which replaces a whole field.)

    Per-edit result reports `replacements` (count) + `matchMode`, or an `error` (widget not
    found / wrong type / bad field / `old` not found / ambiguous match). The change is
    written to both `srcDoc` and `uncompiledSrcDoc` so a reload can't revert it;
    successful edits report `synced: true`."""
    await ensure_ready()
    # Fan an edit with `widget_ids` out into one edit per widget so the same change lands on
    # every replicated widget (e.g. a navbar copied across pages) in a single call.
    expanded = []
    for e in (edits or []):
        if isinstance(e.get("widget_ids"), list):
            for wid in e["widget_ids"]:
                expanded.append({**{k: v for k, v in e.items() if k != "widget_ids"}, "widget_id": wid})
        else:
            expanded.append(e)
    edits = expanded
    raw = await client.run_snippet(
        PATCH_WIDGET_CODE_JS,
        json_constants={"EDITS": edits or []},
    )
    if not isinstance(raw, dict):
        return []
    results = raw.get("results") or []
    updates = {}
    for fld in raw.get("fields") or []:
        updates.setdefault(fld["widget_id"], {})[fld["field"]] = format_source(fld["field"], fld["value"])
    if updates:
        written = await client.run_snippet(
            SYNC_WIDGET_SOURCE_JS,
            json_constants={"WIDGETS": [{"widget_id": wid, "srcDoc": sd} for wid, sd in updates.items()]},
            js_helpers=PERSIST,
            wait_for_save=True,
        )
        outcome = {w.get("widget_id"): w for w in _as_list(written)}
        for r in results:
            if "error" not in r and r.get("widget_id") in updates:
                saved = outcome.get(r["widget_id"], {})
                if saved.get("synced"):
                    r["synced"] = True
                else:
                    r["error"] = saved.get("error") or "the save was not confirmed"
    return results


@mcp.tool()
async def set_custom_widget_code(
    widget_ids: list[str],
    html: str | None = None,
    css: str | None = None,
    js: str | None = None,
) -> list:
    """Replace whole source fields of one or more Custom Widgets — the robust alternative to
    patch_widget_code when you're rewriting most of a field, or when matching `old` is fragile
    (Appsmith prettifies/reorders stored HTML). Only the fields you pass (`html`/`css`/`js`)
    are replaced; omitted fields are left untouched. Pass several `widget_ids` to write the
    same code to every replicated widget (e.g. a navbar copied across pages) in one call.

    Source is beautified, then written to both `srcDoc` and `uncompiledSrcDoc` so a reload
    can't revert it. Returns a per-widget result with `synced: true` (or an `error`, e.g. the
    id isn't a CUSTOM_WIDGET)."""
    await ensure_ready()
    src = {}
    if html is not None:
        src["html"] = format_source("html", html)
    if css is not None:
        src["css"] = format_source("css", css)
    if js is not None:
        src["js"] = format_source("js", js)
    if not src:
        return [{"error": "pass at least one of html/css/js"}]
    widgets = [{"widget_id": wid, "srcDoc": src} for wid in (widget_ids or [])]
    raw = await client.run_snippet(
        SYNC_WIDGET_SOURCE_JS,
        json_constants={"WIDGETS": widgets},
        js_helpers=PERSIST,
        wait_for_save=True,
    )
    return _as_list(raw)


@mcp.tool()
async def sync_custom_widget(
    source_id: str,
    target_ids: list[str],
    copy_model: bool = True,
    copy_events: bool = True,
) -> dict:
    """Copy a Custom Widget's source onto one or more OTHER custom widgets — the fix for a
    component replicated across pages (e.g. a navbar that exists as N identical custom widgets).
    Edit the source once, then fan it out here instead of re-applying every edit N times.

    Always copies `srcDoc`/`uncompiledSrcDoc`; also copies `defaultModel` (when `copy_model`)
    and `events` + their trigger handlers (when `copy_events`), keeping each target's dynamic
    binding/trigger path lists consistent. Written through the layout PUT (survives reload) and
    the live client node (so later writes don't drop it). Returns
    `{source, targets:[{widget_id, name, synced}|{widget_id, error}]}`."""
    await ensure_ready()
    raw = await client.run_snippet(
        SYNC_CUSTOM_WIDGET_JS,
        json_constants={
            "SOURCE_ID": source_id,
            "TARGET_IDS": target_ids or [],
            "COPY_MODEL": bool(copy_model),
            "COPY_EVENTS": bool(copy_events),
        },
        js_helpers=PERSIST,
        wait_for_save=True,
    )
    return _as_dict(raw)


@mcp.tool()
async def create_custom_widget(
    html: str | None = None,
    css: str | None = None,
    js: str | None = None,
    default_model: dict | str | None = None,
    name: str | None = None,
    parent_id: str = "0",
    left: int | None = None,
    top: int | None = None,
    columns: int | None = None,
    rows: int | None = None,
    apply_theme: bool = True,
    after: str | None = None,
    before: str | None = None,
) -> dict:
    """Create a single Custom Widget (HTML/CSS/JS in an iframe).

    Build screens with NATIVE widgets first (tables, selects, inputs, charts, containers,
    modals) — they are what a maintainer can inspect and edit in the property pane. Use a Custom
    Widget only for what native widgets can't render (bespoke visuals, a navbar component...), and
    never as a wrapper to feed data to a table/list that a native widget could show.

    By default the widget is auto-sized to fill its parent canvas (full width, height
    measured from available pixels) at the top-left. Pass `parent_id` to place it inside a
    container/tabs canvas, and `left`/`top`/`columns`/`rows` to position/size it explicitly
    (e.g. a navbar: `top=0, rows=7`) — any omitted dimension keeps the auto value.

    `html`/`css`/`js` seed its source (omitted fields fall back to Appsmith's starter
    template). `default_model` seeds the data read via `appsmith.model` (dict or JSON string).

    IMPORTANT — model serialization at the iframe boundary: any NON-string model value arrives
    inside the widget as a JSON STRING, not its native type. A model entry bound to an array/
    object (`"{{ q.data }}"`), a boolean (`"{{ x.isLoading }}"`), or a number reads back as a
    string — so `appsmith.model.rows` is `"[{...}]"` (not an array) and `appsmith.model.loading`
    is `"false"` (a truthy string!). In the widget's JS, parse non-string fields defensively:
    `let rows = appsmith.model.rows; if (typeof rows === "string") { try { rows = JSON.parse(rows) }
    catch(e) { rows = [] } }` — and treat booleans as `String(v) === "true"`. Plain string bindings
    (e.g. a name) pass through untouched. (This is the Appsmith iframe contract, not something the
    MCP can change from here.)

    External data: a Custom Widget runs in a cross-origin sandboxed iframe, so a `fetch()` inside
    it to a CORS-restricted API is blocked (an RSS/news proxy fails; a CORS-open API like a currency
    or weather endpoint works). For CORS-restricted sources, create a server-side REST query
    (create_queries) — the Appsmith server makes the request (no CORS) — and feed its result into the
    widget's `default_model` (remembering the JSON-string boundary above), instead of fetching from
    the iframe.

    With `apply_theme` (default true) the widget is created frameless and blended into the app
    background (`borderWidth:0`, `boxShadow:"none"`, `backgroundColor` bound to the theme) so it
    doesn't get the default white frame. Seeded source is written to both `srcDoc` and
    `uncompiledSrcDoc` so a reload can't revert it (`synced: true`).
    Returns `{widgetId, widgetName, type, parent, columns, rows, measuredHeightPx, persisted,
    synced}`, or `synced: false` plus an `error` when the page was not saved.

    **Responsive (Anvil) pages** get a `WDS_CUSTOM_WIDGET`, added with the same drop action as
    `add_widgets` (it saves the page itself). Place it with `parent_id` (a Zone, Section,
    Card or modal; omitted or "0": a new section at the end of the page), `after` or `before`
    (a widget id or name); `left`/`top`/`columns`/`rows` are refused. The source is handled
    as above; `apply_theme` does nothing there, a WDS widget already follows the app theme.
    Returns `{widgetId, widgetName, type, effectiveParentId, layoutId, alsoCreated?, synced,
    persisted}`, where `persisted` is only true once the server's copy of the page shows the
    widget with its name, source and model."""
    await ensure_ready()
    anvil = await _layout_system("create_custom_widget") == "ANVIL"
    if anvil:
        grid = [k for k, v in (("left", left), ("top", top), ("columns", columns), ("rows", rows)) if v is not None]
        if grid:
            raise ValueError(f"create_custom_widget: {', '.join(grid)} — responsive pages have no grid "
                             "position; pass parent_id/after/before")
    elif after is not None or before is not None:
        raise ValueError("create_custom_widget: after/before place widgets on responsive pages only; "
                         "on this fixed-layout page pass parent_id and left/top/columns/rows")
    wtype = "WDS_CUSTOM_WIDGET" if anvil else "CUSTOM_WIDGET"
    cw_defaults = WIDGET_PROPS.get(wtype, {}).get("defaults", {})
    seed = html is not None or css is not None or js is not None
    src = dict(cw_defaults.get("srcDoc") or {})
    if html is not None:
        src["html"] = format_source("html", html)
    if css is not None:
        src["css"] = format_source("css", css)
    if js is not None:
        src["js"] = format_source("js", js)
    props = {}
    if default_model is not None:
        props["defaultModel"] = default_model if isinstance(default_model, str) else json.dumps(default_model)
    if anvil:
        results = await _anvil_add_widgets(
            [{"widget_type": wtype, "parent_id": None if parent_id in (None, "", "0") else parent_id,
              "after": after, "before": before, "props": props, "name": name}],
            None,
            raw_props=[{"srcDoc": src, "uncompiledSrcDoc": src} if seed else {}],
        )
        entry = results[0] if results and isinstance(results[0], dict) else {"error": "no result from the editor"}
        # A failed add wrote nothing: never claim the source landed.
        entry["synced"] = seed and not entry.get("error")
        return entry
    if apply_theme:
        # Kill the default light-grey frame + white box that clashes with a themed app.
        props["borderWidth"] = 0
        props["boxShadow"] = "none"
        props["backgroundColor"] = "{{appsmith.theme.colors.backgroundColor}}"
    raw = await client.run_snippet(
        CREATE_CUSTOM_WIDGET_JS,
        json_constants={
            "PARENT_ID": parent_id, "PROPS": props, "NAME": name, "SRC": src, "SEED": seed,
            "LEFT": left, "TOP": top, "COLUMNS": columns, "ROWS": rows,
        },
        js_helpers=PERSIST,
        wait_for_save=True,
    )
    return _as_dict(raw)


@mcp.tool()
async def get_custom_widget(widget_id: str) -> dict:
    """Return a Custom Widget's full source (`srcDoc` html/css/js), `defaultModel`,
    events, name, and grid position. Errors if the id is not a custom widget."""
    await ensure_ready()
    # GET_WIDGET_JS closes over FIELDS and INCLUDE_SOURCE consts — inject both (with
    # include_source=true so srcDoc survives), else the snippet throws
    # "ReferenceError: FIELDS is not defined" and this tool crashes.
    raw = await client.run_snippet(
        GET_WIDGET_JS,
        json_constants={"WIDGET_ID": widget_id, "INCLUDE_SOURCE": True, "FIELDS": []},
    )
    if not isinstance(raw, dict):
        return {"raw": raw}
    if raw.get("error"):
        return raw
    if raw.get("type") not in ("CUSTOM_WIDGET", "WDS_CUSTOM_WIDGET"):
        return {"error": f"widget {widget_id} is {raw.get('type')}, not a custom widget"}
    return pick(raw, CUSTOM_WIDGET_FIELDS)


@mcp.tool()
async def update_custom_widget(
    widget_id: str,
    default_model: dict | str | None = None,
    name: str | None = None,
    events: list[str] | None = None,
    triggers: dict | None = None,
    dynamic_height: str | None = None,
    left: int | None = None,
    top: int | None = None,
    columns: int | None = None,
    rows: int | None = None,
) -> dict:
    """Update a Custom Widget's model, name, events, triggers, height mode, and/or position.

    `default_model` replaces the model the widget reads via `appsmith.model` (dict or JSON
    string). NOTE: non-string model values arrive inside the widget as JSON strings — an
    array/object/boolean/number bound into the model reads back as a string, so parse defensively
    (`JSON.parse` for arrays/objects, `String(v) === "true"` for booleans). See
    create_custom_widget for the full contract. `name` renames it. `events` registers the event
    names the widget can emit
    (e.g. `["onRefresh"]`). `triggers` binds those events to expressions, keyed by event
    name (e.g. `{"onRefresh": "{{ bootstrap.load() }}"}`) — each is wired into the widget's
    dynamicTriggerPathList automatically. `dynamic_height` is `"AUTO_HEIGHT"` or `"FIXED"`.
    `left`/`top`/`columns`/`rows` move/resize it. If you pass `rows` together with
    `dynamic_height="AUTO_HEIGHT"`, `rows` is applied as `minDynamicHeight` (not a fixed
    height) so auto-height is preserved — otherwise a fixed row count silently forces FIXED and
    a growing widget (e.g. a navbar with a dropdown) gets clipped. Source code (html/css/js) is
    not editable here — use patch_widget_code for targeted in-place source edits."""
    await ensure_ready()
    props = {}
    if default_model is not None:
        props["defaultModel"] = default_model if isinstance(default_model, str) else json.dumps(default_model)
    if events is not None:
        props["events"] = events
    if dynamic_height is not None:
        props["dynamicHeight"] = dynamic_height
    result = {}
    # rows + explicit AUTO_HEIGHT conflict: honor auto-height, apply rows as the floor.
    rows_for_bounds = rows
    if dynamic_height == "AUTO_HEIGHT" and rows is not None:
        props["minDynamicHeight"] = int(rows)
        rows_for_bounds = None
        result["rowsAppliedAsMinHeight"] = int(rows)
    if props:
        raw = await client.run_snippet(
            UPDATE_WIDGETS_JS,
            json_constants={"UPDATES": [{"widget_id": widget_id, "props": props}]},
            js_helpers=WIDGET_WRITE,
            wait_for_save=True,
        )
        result["update"] = _first(raw)
    if triggers:
        # Wire event handlers in a SEPARATE update, AFTER `events` is declared, forcing the
        # keys into dynamicTriggerPathList (custom-widget event names need not start with
        # `on`). Bundling triggers with an `events` change makes Appsmith reclassify the
        # handler as a data field → "Data fields cannot execute framework actions".
        raw = await client.run_snippet(
            UPDATE_WIDGETS_JS,
            json_constants={"UPDATES": [{
                "widget_id": widget_id,
                "props": dict(triggers),
                "trigger_keys": list(triggers.keys()),
            }]},
            js_helpers=WIDGET_WRITE,
            wait_for_save=True,
        )
        result["triggers"] = _first(raw)
    if name is not None:
        result["rename"] = _first(await _rename_widgets([{"widget_id": widget_id, "new_name": name}]))
    if any(v is not None for v in (left, top, columns, rows_for_bounds)):
        bounds = {"widget_id": widget_id}
        if left is not None:
            bounds["left"] = int(left)
        if top is not None:
            bounds["top"] = int(top)
        if columns is not None:
            bounds["columns"] = int(columns)
        if rows_for_bounds is not None:
            bounds["rows"] = int(rows_for_bounds)
        raw = await client.run_snippet(
            SET_WIDGET_BOUNDS_JS,
            json_constants={"UPDATES": [bounds]},
            js_helpers=PERSIST,
            wait_for_save=True,
        )
        result["bounds"] = _first(raw)
    steps = {k: v for k, v in result.items() if k != "rowsAppliedAsMinHeight"}
    if not steps:
        return {"noop": True}
    failed = {k: (v or {}).get("error") or "the save was not confirmed" for k, v in steps.items()
              if not isinstance(v, dict) or v.get("error") or not (v.get("persisted") or v.get("unchanged"))}
    result["synced"] = not failed
    if failed:
        result["error"] = "; ".join(f"{step}: {error}" for step, error in failed.items())
    return result


@mcp.tool()
async def delete_custom_widget(widget_id: str) -> dict:
    """Delete a Custom Widget by id."""
    await ensure_ready()
    raw = await client.run_snippet(
        DELETE_WIDGETS_JS,
        json_constants={"WIDGET_IDS": [widget_id]},
        js_helpers=PERSIST,
        wait_for_save=True,
    )
    result = _as_dict(_first(raw))
    return {**result, "synced": bool(result.get("persisted"))}


def _js_body(tool: str, entry: dict, allowed: tuple[str, ...]) -> str:
    """The source in a create/update entry. A missing body used to be written as an empty object,
    so anything but a real one is refused, and so is a key that would be silently dropped."""
    label = entry.get("name") or entry.get("js_object_id")
    unknown = [k for k in entry if k not in allowed]
    if unknown:
        raise ValueError(f"{tool}: {label}: unknown key {', '.join(unknown)} (accepted: {', '.join(allowed)}); "
                         "nothing was written")
    body = entry.get("body")
    if not isinstance(body, str) or not body.strip():
        raise ValueError(f"{tool}: {label}: `body` must be the full source of the object; nothing was written")
    return body


@mcp.tool()
async def create_js_objects(objects: list[dict]) -> list:
    """Create multiple JS objects in one tool call. Each entry is `{"name", "body",
    "function_names"?, "page_id"?}`. `body` is the full source (e.g.
    `export default { foo: () => 1, bar: () => 2 }`). If `function_names` is omitted,
    the top-level function names in `body` are parsed automatically per entry. `page_id`
    defaults to the currently open page; for another page the editor moves there (reported in
    `warning`). Waits for each create to land and returns its real `id` (or null plus an
    `error`), so you can immediately patch_js_objects."""
    resolved = []
    for o in objects or []:
        body = _js_body("create_js_objects", o, ("name", "body", "function_names", "page_id"))
        function_names = o.get("function_names")
        names = function_names if function_names is not None else parse_function_names(body)
        resolved.append({
            "name": o.get("name"),
            "body": body,
            "function_names": names,
            "page_id": o.get("page_id"),
        })
    await ensure_ready()
    raw = await client.run_snippet(
        CREATE_JS_OBJECTS_JS,
        json_constants={"OBJECTS": resolved, "WAIT_MS": SAGA_WAIT_MS},
    )
    return _as_list(raw)


@mcp.tool()
async def delete_js_objects(js_object_ids: list[str]) -> list:
    """Delete multiple JS objects in one tool call. Returns per entry
    `{id, name, deleted: true}`, confirmed in the editor, or `{id, error}`."""
    return await _delete_entities("js_object", js_object_ids)


@mcp.tool()
async def update_js_objects(updates: list[dict]) -> list:
    """Replace the source of multiple JS objects in one tool call. Each entry is
    `{"js_object_id", "body", "function_names"?}`; `body` is the complete new source (an entry
    without it, or with a key the tool does not know, is refused before anything is written).
    The object must belong to the open page. Appsmith saves the body and re-parses it into its
    member functions (adding/removing them); this tool waits for both. If `function_names` is
    omitted, the top-level names are parsed from `body` and used to confirm the re-parse.
    Returns per-object `{id, name, functionNames, persisted}` — `persisted` is true only once
    the server has the new code — plus `error` or `warning` when something did not land."""
    resolved = []
    for u in updates or []:
        body = _js_body("update_js_objects", u, ("js_object_id", "body", "function_names"))
        fns = u.get("function_names")
        names = fns if fns is not None else parse_function_names(body)
        resolved.append({
            "js_object_id": u.get("js_object_id"),
            "body": body,
            "function_names": names,
        })
    await ensure_ready()
    raw = await client.run_snippet(
        UPDATE_JS_OBJECTS_JS,
        json_constants={"UPDATES": resolved, "SAVE_WAIT_MS": JS_SAVE_WAIT_MS},
        timeout=_batch_timeout(resolved, JS_SAVE_WAIT_MS),
    )
    if isinstance(raw, dict) and raw.get("refused"):
        raise ValueError(raw["refused"])
    return _as_list(raw)


@mcp.tool()
async def execute_js_functions(executions: list[dict]) -> list:
    """Blocked by the read-only execution policy: JS functions can indirectly run queries that
    write and other side effects. Validate JS with get_js_objects / get_eval_errors /
    eval_value, and let the user run the function in the editor."""
    return [
        {
            "jsObjectId": item.get("js_object_id"),
            "functionName": item.get("function_name"),
            "ok": False,
            "blocked": True,
            "error": (
                "Execution blocked: JavaScript functions can have side effects."
            ),
        }
        for item in (executions or [])
        if isinstance(item, dict)
    ]


@mcp.tool()
async def run_command(snippet: str) -> dict:
    """Blocked by the read-only execution policy: arbitrary JS could bypass it. Use the fixed
    read tools instead (find_widgets, list_widgets, list_children, get_widget, eval_value,
    get_store, get_queries, get_datasource, dump_state, get_eval_errors, get_render_health)."""
    return {
        "ok": False,
        "blocked": True,
        "error": (
            "Execution blocked: arbitrary JavaScript could bypass "
            "the read-only policy."
        ),
    }


@mcp.tool()
async def get_url() -> dict:
    """Return the URL currently loaded in the attached Firefox tab — e.g. the dashboard
    `/applications`, an app editor `/app/<slug>/page1-<id>/edit`, or elsewhere."""
    await ensure_ready()
    return {"url": await client.get_url()}


@mcp.tool()
async def navigate(url: str) -> dict:
    """Navigate the attached Firefox tab to a URL. Resets the Redux store binding."""
    global ready
    await ensure_ready()
    await client.navigate(url)
    ready = False
    return {"navigated": url}


@mcp.tool()
async def refresh_page() -> dict:
    """Reload the attached Firefox tab and wait for it to finish loading. Resets the Redux
    store binding, so the next tool call re-bootstraps it.

    If the URL has an entity selected (`/widgets/<id>`, `/jsObjects/<id>`, `/queries/<id>`,
    `/datasources/<id>`), the reload drops that segment first and returns to the canvas: a selected
    widget narrows the canvas to ~320px, and a selected JS object / query / datasource opens the
    code editor — either makes a follow-up screenshot show the wrong thing when the layout is fine.

    Then waits for the page to settle — artboard up, no query in flight, no loading skeleton — so
    a follow-up screenshot shows the real screen. Returns `{reloaded, normalizedUrl, settled,
    pendingQueries}`."""
    await ensure_ready()
    url = await client.get_url()
    base = re.sub(r"/(?:widgets|jsObjects|queries|datasources|api|datasource)/[^/?#]+", "", url) if isinstance(url, str) else None
    # The entity segment can carry a `?editName=true` (or similar) query that keeps the editor
    # focused after reload — drop the query string too once we've stripped an entity segment.
    if base and base != url:
        base = base.split("?", 1)[0].split("#", 1)[0]
    normalized = bool(base and base != url)
    await _reload_editor(base if normalized else None)
    settle = await client.run_snippet(SETTLE_JS)
    settle = settle if isinstance(settle, dict) else {}
    return {"reloaded": await client.get_url(), "normalizedUrl": normalized, **settle}


@mcp.tool()
async def capture_screenshot(
    widget_id: str | None = None,
    scroll_to: str | None = None,
    full_page: bool = False,
) -> Image:
    """Capture a PNG screenshot of the attached Firefox tab for visual verification. Reuses the
    single BiDi session, so no extra browser is opened.

    By default captures the current viewport (which includes the editor chrome). Narrow it:
      - `widget_id`: scroll that widget into view and CROP to just it (with a little padding) —
        the cleanest way to inspect one widget without the surrounding editor panels.
      - `scroll_to`: scroll that widget into view, then capture the whole viewport — use to bring
        off-screen content on-screen (e.g. action columns on the right, a page footer below).
      - `full_page=True`: capture the entire scrollable document instead of just the viewport."""
    await ensure_ready()
    clip = None
    origin = None
    target = widget_id or scroll_to
    if target:
        rect = await client.run_snippet(SCROLL_WIDGET_JS, json_constants={"WIDGET_ID": target})
        if isinstance(rect, dict) and "error" in rect:
            raise RuntimeError(rect["error"])
        if widget_id and isinstance(rect, dict):
            pad = 8
            clip = {
                "type": "box",
                "x": max(0.0, rect["x"] - pad),
                "y": max(0.0, rect["y"] - pad),
                "width": rect["width"] + 2 * pad,
                "height": rect["height"] + 2 * pad,
            }
    if full_page:
        origin = "document"
        clip = None
    data = await client.capture_screenshot(clip=clip, origin=origin)
    if not data:
        raise RuntimeError("screenshot capture returned no data")
    return Image(data=base64.b64decode(data), format="png")


@mcp.tool()
async def screenshot() -> Image:
    """Alias of `capture_screenshot()` with no arguments: a PNG of what the attached tab is
    showing right now. The store having 55 widgets does not mean 55 widgets rendered."""
    return await capture_screenshot()


async def _preview_modal(modal_id: str) -> Image:
    """Open a modal at runtime, screenshot, and always close it again. SHOW_MODAL/CLOSE_MODAL
    are runtime-only (no persist), so this never dirties the saved page."""
    await client.run_snippet(TOGGLE_MODAL_JS, json_constants={"WIDGET_ID": modal_id, "OPEN": True})
    data = None
    try:
        await client.run_snippet(SETTLE_JS)
        shown = await client.run_snippet(MODAL_SHOWN_JS, json_constants={"WIDGET_ID": modal_id, "WAIT_MS": 3000})
        if isinstance(shown, dict) and shown.get("found") and (shown.get("opacity") or 0) < 0.5:
            if shown.get("visibility") == "hidden":
                raise RuntimeError(
                    "preview_hidden: the modal opened but stayed transparent because the Firefox "
                    "window is minimized or hidden, where the browser runs no animation frame "
                    "and the modal's fade-in never starts. Restore the editor's window and retry.")
            raise RuntimeError(
                f"preview_hidden: the modal opened but is still transparent "
                f"(opacity {shown.get('opacity'):.2f}) after 3 s; no screenshot was taken.")
        data = await client.capture_screenshot()
    finally:
        try:
            await client.run_snippet(TOGGLE_MODAL_JS, json_constants={"WIDGET_ID": modal_id, "OPEN": False})
        except Exception:
            pass
    if not data:
        raise RuntimeError("no screenshot captured")
    return Image(data=base64.b64decode(data), format="png")


async def _preview_tab(tabs_id: str, tab: str) -> Image:
    """Render an inactive tab by temporarily flipping the tabs widget's defaultTab, persisting,
    reloading, screenshotting — then ALWAYS restoring the original defaultTab (even on error),
    so no dirty write is left behind."""
    res = await client.run_snippet(
        SET_DEFAULT_TAB_JS,
        json_constants={"WIDGET_ID": tabs_id, "VALUE": tab, "RESOLVE": True},
    )
    if isinstance(res, dict) and res.get("error"):
        avail = f" — available tabs: {res.get('available')}" if res.get("available") else ""
        raise ValueError(res["error"] + avail)
    original = res.get("original")
    real_id = res.get("widgetId")
    data = not_restored = None
    try:
        saved = await _persist_layout()
        if not saved.get("persisted"):
            raise RuntimeError(f"preview_hidden: could not switch the tab for the screenshot: {saved.get('error')}")
        await _reload_editor()
        await client.run_snippet(SETTLE_JS)
        data = await client.capture_screenshot()
    finally:
        try:
            await client.run_snippet(
                SET_DEFAULT_TAB_JS,
                json_constants={"WIDGET_ID": real_id, "VALUE": original, "RESOLVE": False},
            )
            restored = await _persist_layout()
            if not restored.get("persisted"):
                not_restored = restored.get("error") or "save not confirmed"
            await _reload_editor()
        except Exception as e:
            not_restored = str(e)
    if not_restored:
        raise RuntimeError(f"preview_hidden: the default tab may still be the previewed one ({not_restored}). "
                           f"Put it back with update_widgets: {real_id}.defaultTab = {original!r}")
    if not data:
        raise RuntimeError("no screenshot captured")
    return Image(data=base64.b64decode(data), format="png")


@mcp.tool()
async def preview_hidden(widget_id: str, tab: str | None = None) -> Image:
    """Screenshot something normally not rendered, without leaving a dirty write — an inactive
    tab or a closed modal (both are absent from the DOM by design, so `get_render_health` and
    `capture_screenshot` can't show them).

    - MODAL_WIDGET / WDS_MODAL_WIDGET: opens it at runtime, captures, closes it again (runtime-only, nothing is
      persisted).
    - TABS_WIDGET: pass `tab` (its id or label); temporarily flips defaultTab, reloads,
      captures, then restores the original defaultTab in a finally — the original is put back
      even if the capture fails.

    `widget_id` accepts a hex id or a widget name. Returns the PNG."""
    await ensure_ready()
    rec = await client.run_snippet(
        GET_WIDGET_JS,
        json_constants={"WIDGET_ID": widget_id, "INCLUDE_SOURCE": False, "FIELDS": ["type", "widgetId"]},
    )
    if not isinstance(rec, dict) or not rec.get("type"):
        raise ValueError(f"widget '{widget_id}' not found on the current page")
    wtype = rec.get("type")
    real_id = rec.get("widgetId")
    if wtype in ("MODAL_WIDGET", "WDS_MODAL_WIDGET"):
        return await _preview_modal(real_id)
    if wtype in ("TABS_WIDGET", "TABS_WIDGET_V2"):
        if not tab:
            raise ValueError("preview_hidden on a TABS_WIDGET needs `tab` (the tab's id or label)")
        return await _preview_tab(real_id, tab)
    raise ValueError(f"preview_hidden supports MODAL_WIDGET, WDS_MODAL_WIDGET or TABS_WIDGET, not {wtype}")


@mcp.tool()
async def get_render_health() -> dict:
    """Compare what the DSL says exists against what actually rendered in the DOM.

    `get_state_summary` answers "is the widget in Redux", which is not the same question
    as "is the widget on screen" — a page can report 55 widgets while showing nothing.

    It waits for the page to settle first (no query in flight, no loading skeleton): `settled`
    says whether the wait completed and `pendingQueries` names anything still loading — if
    `settled` is false, re-read rather than trusting the numbers.

    Returns `widgetsInDsl` vs `widgetsRendered`, a `blankPage` flag, evaluation errors *with
    their text*, and two separate lists:
      - `problems` — genuine defects: missing from DOM, zero size, empty render, a table with
        columns configured but no header cells, or a column whose computedValue falls back to
        a bare identifier (throws ReferenceError while the table is empty).
      - `expected` — widgets legitimately absent because they are inside a closed modal, an
        inactive tab, or an isVisible:false subtree, each with the reason.

    Call this before telling anyone a screen is finished."""
    await ensure_ready()
    raw = await client.run_snippet(RENDER_HEALTH_JS)
    return _as_dict(raw)


def _dsl_summary(node: dict | None) -> dict | None:
    """A light structural tree of a DSL node: identity + grid box + children, dropping the
    heavy per-widget property payload so the shape fits in a response."""
    if not isinstance(node, dict):
        return None
    out = {
        "name": node.get("widgetName"),
        "id": node.get("widgetId"),
        "type": node.get("type"),
        "topRow": node.get("topRow"),
        "bottomRow": node.get("bottomRow"),
        "leftColumn": node.get("leftColumn"),
        "rightColumn": node.get("rightColumn"),
    }
    children = [_dsl_summary(c) for c in (node.get("children") or [])]
    children = [c for c in children if c]
    if children:
        out["children"] = children
    return out


@mcp.tool()
async def export_page(
    page_id: str | None = None,
    save_to_path: str | None = None,
    summary: bool = False,
) -> dict:
    """Return a page's complete persisted DSL as JSON — a snapshot you can restore with
    `import_page`.

    Take one before any risky batch: there is no undo for a layout write, and a page that
    stops loading cannot be repaired by deleting widgets. `page_id` defaults to the
    currently open page.

    The full DSL is hundreds of KB. To keep it out of the context window:
      - `save_to_path` writes the whole export (metadata + `dsl`) to a file and returns only
        `{savedTo, bytes, widgetCount, ...}` — grep the file, and restore later with
        `import_page(from_path=...)`.
      - `summary=true` returns a light structural tree (name/id/type/grid box + children) of
        every widget instead of the full property payload.

    Every form carries `layoutSystem` (FIXED / AUTO / ANVIL, the app's layout): `import_page`
    only restores a snapshot onto a page with the same layout."""
    await ensure_ready()
    layout_system = await _layout_system("export_page")
    raw = await client.run_snippet(EXPORT_PAGE_JS, json_constants={"PAGE_ID": page_id})
    if not isinstance(raw, dict):
        return {"raw": raw}
    if "error" in raw:
        return raw
    raw["layoutSystem"] = layout_system
    meta_keys = ("applicationId", "pageId", "pageName", "layoutId", "widgetCount", "layoutSystem")
    if save_to_path:
        path = Path(save_to_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        meta = {k: raw.get(k) for k in meta_keys}
        meta["savedTo"] = str(path.resolve())
        meta["bytes"] = path.stat().st_size
        if summary:
            meta["tree"] = _dsl_summary(raw.get("dsl"))
        return meta
    if summary:
        return {k: raw.get(k) for k in meta_keys} | {"tree": _dsl_summary(raw.get("dsl"))}
    return raw


@mcp.tool()
async def import_page(
    dsl: dict | None = None,
    page_id: str | None = None,
    from_path: str | None = None,
) -> dict:
    """Overwrite a page's layout with a DSL previously returned by `export_page`.

    Pass `dsl` (a bare DSL, or the whole `export_page` result), or `from_path` to load a file
    written by `export_page(save_to_path=...)` (the file's `dsl` field, or a bare DSL object).
    Replaces the whole widget tree — anything added since the snapshot is lost. Call
    `refresh_page` afterwards so the editor rebuilds from the restored DSL. `page_id` defaults
    to the currently open page. It waits for the editor's pending saves first, then reads the
    page back: `verified: true` once the server holds exactly the snapshot's widgets. An editor
    save of the old tree landing after the write is undone by one rewrite (`rewrites: 1`);
    if it still does not hold, the result carries an `error`.

    The snapshot's layout must match the page's: an export carries `layoutSystem`, and a bare
    DSL (no `layoutSystem`) counts as FIXED. A fixed-layout snapshot is refused on a responsive
    (Anvil) page and the other way round; for a responsive page pass the whole export (the
    file, or the `export_page` result as `dsl`)."""
    await ensure_ready()
    source = dsl
    if from_path:
        source = json.loads(Path(from_path).read_text(encoding="utf-8"))
    # An export_page result (or file) wraps the DSL with its metadata, including layoutSystem.
    is_export = isinstance(source, dict) and isinstance(source.get("dsl"), dict)
    dsl = source.get("dsl") if is_export else source
    if not isinstance(dsl, dict):
        return {"error": "no dsl to import — pass dsl=... or from_path to an export_page file"}
    source_layout = (source.get("layoutSystem") if is_export else None) or "FIXED"
    target_layout = await _layout_system("import_page")
    if source_layout != target_layout:
        raise ValueError(
            f"import_page: the snapshot has source layout {source_layout} but this page's layout "
            f"{target_layout}; a page can only be restored from a snapshot of the same layout "
            "(a bare DSL without layoutSystem counts as FIXED: pass the whole export_page result "
            "or its file). Nothing was written."
        )
    raw = await client.run_snippet(
        IMPORT_PAGE_JS,
        json_constants={"DSL": dsl, "PAGE_ID": page_id},
        wait_for_save=True,
    )
    return _as_dict(raw)


# ---------------------------------------------------------------------------------------------
# Packages (code packages: query/JS modules; UI packages: UI modules) and their use on pages.
# ---------------------------------------------------------------------------------------------

# Probe finding (f): a UI-module drop on an Anvil page was never verified, so it stays refused.
ANVIL_MODULE_HINT = "The responsive editor does not support module instances."

DEFAULT_UI_MODULE_DSL = json.loads((Path(__file__).parent / "default_ui_module_dsl.json").read_text(encoding="utf-8"))


async def _packages(op: str, args: dict, confirm: bool = False):
    await ensure_ready()
    return await client.run_snippet(
        PACKAGES_JS,
        json_constants={"OP": op, "ARGS": args, "CONFIRM": bool(confirm), "DEFAULT_UI_DSL": DEFAULT_UI_MODULE_DSL},
    )


async def _instances(op: str, args: dict):
    await ensure_ready()
    return await client.run_snippet(
        MODULE_INSTANCES_JS,
        json_constants={"OP": op, "ARGS": args},
        js_helpers=PERSIST,
    )


@mcp.tool()
async def list_packages(workspace_id: str | None = None) -> list:
    """List the workspace's packages — code packages (`CODE`: query and JS modules) and UI packages
    (`UI`: UI modules). Returns `[{id, name, type, lastPublishedAt, modifiedAt, gitConnected,
    gitRepo?}]`. `workspace_id` defaults to the current workspace."""
    raw = await _packages("list", {"workspace_id": workspace_id})
    return _as_list(raw)


@mcp.tool()
async def get_package(package_id: str) -> dict:
    """Return a package and its modules: `{package, modules:[{id, name, type (QUERY_MODULE |
    JS_MODULE | UI_MODULE), moduleUUID, inputs:[{name, default}], outputs:[{name, value}],
    editorUrl}]}`. Open a module with `open_module` to edit its query/JS/widgets."""
    raw = await _packages("get", {"package_id": package_id})
    return _as_dict(raw)


@mcp.tool()
async def open_module(package_id: str, module_id: str, timeout: int = 40) -> dict:
    """Open a package module in the editor (`/pkg/...` for code packages, `/ui-pkg/...` for UI
    packages) so the regular tools work on it:

    - query module: `get_queries` / `update_queries` / `execute_queries` edit its query;
    - JS module: `get_js_objects` / `update_js_objects` / `patch_js_objects`;
    - UI module: widget tools (`add_widgets`, `update_widgets`, `connect_widget_data`...) save to
      the module layout; `create_queries` / `create_js_objects` create module-level entities;
      `set_run_behaviour` / `set_page_load_actions` apply to the module.

    `get_build_context` then reports `context: "module"`. Inputs/outputs/name are edited with
    `update_module`; changes reach apps only after `publish_package`."""
    info = await get_package(package_id)
    mod = next((m for m in (info.get("modules") or []) if m.get("id") == module_id), None)
    if not mod:
        return {"error": f"module {module_id} not found in package {package_id}", "package": info}
    await _reload_editor(mod["editorUrl"])
    loaded, ctx = await _wait_for_editor(timeout, lambda c: c.get("context") == "module" and c.get("moduleId") == module_id
                                         and (mod["type"] != "UI_MODULE" or c.get("rootChildren")))
    if loaded:
        return {"opened": mod["name"], "type": mod["type"], "url": mod["editorUrl"], "context": ctx}
    return {"error": f"module editor did not finish loading {mod['name']} in {timeout}s — retry open_module",
            "url": mod["editorUrl"], "context": ctx}


@mcp.tool()
async def create_package(name: str, type: str = "CODE", module_name: str | None = None,
                         workspace_id: str | None = None) -> dict:
    """Create a package (on the dashboard pass `workspace_id` — list_workspaces).
    `type="CODE"` for query/JS modules (add them with `create_modules`);
    `type="UI"` creates it with a first UI module (`module_name`, default "UIModule1") exactly as
    the dashboard's "New UI package" does. Returns the package summary."""
    raw = await _packages("create", {"name": name, "type": type.upper(), "module_name": module_name,
                                     "workspace_id": workspace_id})
    return _as_dict(raw)


@mcp.tool()
async def create_modules(package_id: str, modules: list[dict]) -> list:
    """Create modules in a package. Each entry:

    - `{"type": "QUERY", "name", "datasource_id" (id or name), "body"? (SQL), "action_config"?,
      "inputs"?}` — a query module; reference inputs as `{{inputs.<name>}}` in the body.
    - `{"type": "JS", "name", "body" (export default {...}), "function_names"?, "inputs"?}` — a JS
      module; functions start MANUAL.
    - `{"type": "UI", "name", "inputs"?, "outputs"?}` — an empty UI module (open it with
      `open_module` to build its widgets).

    `inputs` = `[{"name", "default"?}]`; `outputs` (UI) = `[{"name", "value": "{{widget.prop}}"}]`.
    Returns `[{id, name, type, moduleUUID}|{name, error}]`."""
    raw = await _packages("create_modules", {"package_id": package_id, "modules": modules or []})
    return _as_list(raw)


@mcp.tool()
async def update_module(module_id: str, name: str | None = None, inputs: list | None = None,
                        outputs: list | None = None) -> dict:
    """Edit a module's contract. `inputs` = full list `[{"name", "default"?}]` (existing fields keep
    their ids, so instance values survive); `outputs` (UI modules) = full list `[{"name", "value":
    "{{widget.prop}}"}]` — bindings are registered. `name` renames the module through Appsmith's
    refactor (references are rewritten). Publish afterwards for apps to see it."""
    raw = await _packages("update_module", {"module_id": module_id, "name": name,
                                            "inputs": inputs, "outputs": outputs})
    return _as_dict(raw)


@mcp.tool()
async def publish_package(package_id: str, confirm: bool = False) -> dict:
    """Publish a package so apps can take the new version. This affects EVERY app that uses the
    package once they update (update_app_packages / editor prompt), so it only runs with
    `confirm=True` — ask the user first. Without it, returns an error describing the impact.
    Git-connected packages also need a commit through Appsmith's Git panel (reported as `warning`).
    Returns `{package, published, lastPublishedVersion}`."""
    raw = await _packages("publish", {"package_id": package_id}, confirm=confirm)
    return _as_dict(raw)


@mcp.tool()
async def list_module_instances() -> dict:
    """On the current app page: the package module instances (`{id, name, type, module, inputs,
    outputs}`), the modules `available` to add (published packages of the workspace), and
    `packageUpdates` — `UPGRADABLE` when a newer published version is waiting
    (see update_app_packages). Query instances are used like queries (`{{name.data}}`,
    `{{name.run()}}`); JS instances like JS objects (`{{name.fn()}}`)."""
    raw = await _instances("list", {})
    return _as_dict(raw)


@mcp.tool()
async def add_module_instances(instances: list[dict]) -> list:
    """Add package modules to the current page. Each entry `{"module": <name|id|moduleUUID>,
    "name": <instance name>, "inputs"?: {<input>: <value or {{binding}}>}}`; UI modules also take
    `parent_id`, `left`, `top`, `columns`, `rows` (grid units) and are dropped as a module widget
    exactly like dragging them from the explorer. Returns `[{id, name, type, module, widgetId?,
    inputs?}|{error}]`. Feed a query instance to a table with `connect_widget_data`.

    On responsive (Anvil) pages query and JS modules work the same (they have no layout); a
    batch with a UI module is refused as a whole, before anything is created."""
    await ensure_ready()
    anvil = await _layout_system("add_module_instances") == "ANVIL"
    raw = await _instances("add", {"instances": instances or [], "anvil": anvil})
    if isinstance(raw, dict) and raw.get("refusedUiModules"):
        names = ", ".join(f"{r.get('name') or r.get('module')} ({r.get('module')})" for r in raw["refusedUiModules"])
        raise ValueError(
            f"add_module_instances: refused UI module instance(s) {names} on this responsive (Anvil) "
            f"page; nothing was added. {ANVIL_MODULE_HINT} Query and JS modules can be added."
        )
    return _as_list(raw)


@mcp.tool()
async def run_module_instances(instances: list[str], max_bytes: int = 40000) -> list:
    """Run query-module instances of the current page (by name or id) the way their Run button
    does — the editor evaluates the instance inputs — and return `[{name, ok, body, error?}]`. The
    result also becomes `{{<instance>.data}}` in the editor. Bodies larger than `max_bytes` are
    truncated like execute_queries.

    The same fail-closed read-only policy as execute_queries applies: each instance's public
    query is read and assessed first; an instance that could write (or whose query can't be
    read) comes back with `blocked=true` and is never run."""
    await ensure_ready()
    refs = list(instances or [])
    decisions, allowed = await _assess_instances(refs)
    ran = []
    if allowed:
        raw = await _instances("run", {"instances": allowed})
        if not isinstance(raw, list):
            return [raw]
        ran = raw
    _truncate_bodies(ran, int(max_bytes))
    ran_iter = iter(ran)
    out = []
    for _ref, blocked in decisions:
        out.append(blocked if blocked is not None else next(ran_iter, {"ok": False, "error": "no result"}))
    return out


@mcp.tool()
async def update_module_instances(updates: list[dict]) -> list:
    """Set input values on module instances of the current page. Each entry
    `{"instance": <name|id>, "inputs": {<input>: <value or {{binding}}>}}` — merged into the
    current inputs."""
    raw = await _instances("update", {"updates": updates or []})
    return _as_list(raw)


@mcp.tool()
async def delete_module_instances(instances: list[str]) -> list:
    """Remove module instances (by name or id) from the current page; a UI instance's module widget
    is removed with it."""
    raw = await _instances("delete", {"instances": instances or []})
    return _as_list(raw)


@mcp.tool()
async def delete_packages(package_ids: list[str], confirm: bool = False) -> list:
    """Delete packages permanently. Every app still holding an instance of one of their modules
    breaks, and there is no undo, so this requires `confirm=true` — ask the user first.
    Returns `[{id, ok, error?}]`."""
    if not confirm:
        raise ValueError(
            "delete_packages: pass confirm=true — deleting a package is irreversible and breaks "
            "every app that still uses its modules. List them with list_module_instances first."
        )
    raw = await _packages("delete_package", {"ids": package_ids})
    return _as_list(raw)


@mcp.tool()
async def delete_modules(module_ids: list[str], confirm: bool = False) -> list:
    """Delete modules from their package. Instances of a deleted module stop working in every
    app that uses it, so this requires `confirm=true`. Publish the package afterwards for the
    removal to reach apps. Returns `[{id, ok, error?}]`."""
    if not confirm:
        raise ValueError(
            "delete_modules: pass confirm=true — instances of a deleted module stop working in "
            "every app that uses it."
        )
    raw = await _packages("delete_module", {"ids": module_ids})
    return _as_list(raw)


@mcp.tool()
async def update_app_packages() -> dict:
    """Bring the current app's module instances to the latest published package versions (the
    editor's "update packages" action). No-op when already up to date. Returns
    `{before, after, instancesUpdated}` — then refresh_page."""
    raw = await _instances("pull", {})
    return _as_dict(raw)


# ---- workflows --------------------------------------------------------------------------------
# Endpoints and store keys: docs/workflows-probe-findings.md.


async def _workflows(op: str, args: dict, confirm: bool = False):
    await ensure_ready()
    return await client.run_snippet(WORKFLOWS_JS, json_constants={"OP": op, "ARGS": args, "CONFIRM": bool(confirm)})


def _require_execute_workflow(body: str) -> None:
    if "executeWorkflow" not in parse_function_names(body):
        raise ValueError("Main must define executeWorkflow(data): it is the workflow's entry point.")


@mcp.tool()
async def list_workflows(workspace_id: str | None = None) -> list:
    """List the workspace's workflows: `[{id, name, workspaceId, deployed, webhookEnabled}]`.
    `workspace_id` defaults to the workspace of what is open in the editor. The webhook URL is never
    listed (it carries an API key); see `set_workflow_webhook`."""
    raw = await _workflows("list", {"workspace_id": workspace_id})
    return _as_list(raw)


@mcp.tool()
async def get_workflow(workflow_id: str) -> dict:
    """Read a workflow: `{id, name, workspaceId, deployed, webhookEnabled, mainJsObjectId,
    lastDeployedAt, modifiedAt, jsObjects: [{id, name, body}], queries: [{id, name,
    pluginPackageName, datasourceName, actionConfiguration, updatedAt}]}`. Literal credential headers are redacted. To edit its
    logic or queries, `open_workflow` and use the regular JS object / query tools."""
    raw = await _workflows("get", {"workflow_id": workflow_id})
    return _as_dict(raw)


@mcp.tool()
async def create_workflow(name: str, workspace_id: str | None = None, main_body: str | None = None) -> dict:
    """Create a workflow in a workspace (default: the one open in the editor). Appsmith gives it a
    `Main` JS object whose `executeWorkflow(data)` is the entry point. Returns `{id, name,
    workspaceId, mainJsObjectId, persisted}`. A `main_body` must define `executeWorkflow`; with it
    the workflow is opened in the editor (`open_workflow`) to save `Main`, and `main` reports that
    save. `navigate` goes back to the app."""
    if main_body is not None:
        _require_execute_workflow(main_body)
    raw = await _workflows("create", {"name": name, "workspace_id": workspace_id})
    if not isinstance(raw, dict):
        return {"raw": raw}
    if main_body is None or raw.get("error"):
        return raw
    # Main's body is saved by the workflow editor's JS saga, so open the workflow and edit it there.
    opened = await open_workflow(raw["id"])
    if opened.get("error"):
        return {**raw, "main": {"error": f"workflow created, but Main was not set: {opened['error']}"}}
    main = await update_js_objects([{"js_object_id": raw["mainJsObjectId"], "body": main_body}])
    return {**raw, "main": main[0] if main else {"error": "no result from update_js_objects"}}


@mcp.tool()
async def deploy_workflow(workflow_id: str) -> dict:
    """Deploy a workflow: webhook calls, schedules and app workflow queries run the deployed
    version, never the draft. Returns `{id, deployed, lastDeployedAt, persisted, upToDate}` read back:
    `upToDate` compares the deployed version with the draft (a deploy that published an older draft
    is done once more; still behind → `false`, `differs` and a `warning`; not comparable → `null`).
    Refused (`blocked`) when a schedule is on and the draft does not pass the read-only policy: the
    schedule would run it with no one asking (turn the schedule off first)."""
    schedules = await list_workflow_schedules(workflow_id)
    unread = [s for s in schedules if isinstance(s, dict) and s.get("error")]
    if unread:
        return {"id": workflow_id, "deployed": False,
                "error": f"Deploy not done: the schedules could not be read to check them ({unread[0]['error']})."}
    active = [s for s in schedules if isinstance(s, dict) and s.get("enabled")]
    if active:
        blocked = await _assess_workflow(workflow_id)
        if blocked:
            names = ", ".join(str(s.get("name") or s.get("scheduleId")) for s in active)
            return {**blocked, "error": f"Deploy refused: schedule {names} is on and would run the new version "
                                        f"by itself. {blocked['error']} Turn the schedule off first "
                                        "(set_workflow_schedule_state)."}
    raw = await _workflows("deploy", {"workflow_id": workflow_id})
    if not isinstance(raw, dict) or raw.get("error") or not raw.get("deployed"):
        return _as_dict(raw)
    # A deploy right after a save can publish the draft before that save (seen live): check it
    # against the draft in the export and deploy once more if it is behind.
    check = await _workflows("deploy_check", {"workflow_id": workflow_id})
    if isinstance(check, dict) and check.get("differs"):
        await asyncio.sleep(WORKFLOW_DEPLOY_RETRY_S)
        again = await _workflows("deploy", {"workflow_id": workflow_id})
        if isinstance(again, dict) and not again.get("error"):
            raw = {**raw, "lastDeployedAt": again.get("lastDeployedAt") or raw.get("lastDeployedAt"),
                   "persisted": bool(raw.get("persisted") or again.get("persisted"))}
        check = await _workflows("deploy_check", {"workflow_id": workflow_id})
    if not isinstance(check, dict) or not isinstance(check.get("differs"), list):
        why = check.get("error") if isinstance(check, dict) else None
        return {**raw, "upToDate": None,
                "warning": f"The deployed version could not be compared with the draft ({why or 'no answer'})."}
    if check["differs"]:
        names = ", ".join(map(str, check["differs"]))
        return {**raw, "upToDate": False, "differs": check["differs"],
                "warning": f"The deployed version still differs from the draft ({names}): save the draft and "
                           "deploy again."}
    return {**raw, "upToDate": True}


@mcp.tool()
async def set_workflow_webhook(workflow_id: str, enabled: bool, regenerate: bool = False) -> dict:
    """Turn a workflow's webhook trigger on or off. Returns `{id, webhookEnabled, persisted, url?,
    note?}`. `url` (it embeds the API key; treat it as a secret) is returned only when a key is
    made: on enabling, or with `regenerate=true`, which makes a new key and stops the old URL. The
    webhook runs the deployed version (see `deploy_workflow`)."""
    if regenerate and not enabled:
        raise ValueError("set_workflow_webhook: regenerate=true needs enabled=true.")
    raw = await _workflows("webhook", {"workflow_id": workflow_id, "enabled": bool(enabled),
                                       "regenerate": bool(regenerate)})
    return _as_dict(raw)

# ---- workflow runs ---------------------------------------------------------------------------
# A run executes every query the workflow reaches, so it gets the same read-only policy as
# execute_queries: all of the workflow's queries must pass it (workflow_policy).

WORKFLOW_POLL_S = 1.0


WORKFLOW_NESTING_LIMIT = 3  # workflows started by workflows, checked this many levels down
WORKFLOW_DEPLOY_RETRY_S = 2.0  # wait before deploying again when the deploy published an older draft
_SAME_TIME = timedelta(seconds=1)  # the editor's "pending deployment" margin


def _parse_time(value) -> datetime | None:
    """An ISO time or an epoch (s or ms) as an aware datetime; None when it cannot be read."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _change_times(info: dict) -> list[tuple[str, object]]:
    """(label, last change time) of the workflow and of each of its queries. JS objects have no
    change time, and JS reaches data only through queries, so they are left out."""
    return ([("the workflow", info.get("modifiedAt"))]
            + [(f"query {q.get('name')}", q.get("updatedAt")) for q in info.get("queries") or []])


async def _deployed_queries(workflow_id: str, info: dict) -> tuple[list | None, str | None]:
    """The queries the deployed version runs, read from the export, or (None, why not)."""
    if not info.get("lastDeployedAt"):
        return None, "it is not deployed; deploy it first (deploy_workflow)"
    raw = await _workflows("deployed", {"workflow_id": workflow_id})
    if not isinstance(raw, dict) or not isinstance(raw.get("queries"), list):
        why = raw.get("error") if isinstance(raw, dict) else None
        return None, f"its deployed version could not be read to check it ({why or 'no query list'})"
    return raw["queries"], None


def _stale_run_reason(info: dict, request: dict) -> str | None:
    """Why a waiting run may go on with other code than the checked version, or None. A run keeps
    the code it started with: the deployed version (PUBLISHED) or the draft (EDIT) of that time."""
    run = request.get("runId")
    started = _parse_time(request.get("runStartedAt"))
    if request.get("mode") == "EDIT":
        times = [_parse_time(value) for _, value in _change_times(info)]
        version = None if any(t is None for t in times) else max(times)
    else:
        version = _parse_time(info.get("lastDeployedAt"))
    if started is None or version is None:
        return f"the start of run {run} or the time of the checked version is unknown"
    if started + _SAME_TIME < version:
        return (f"run {run} started before the checked version, so it goes on with older code that was "
                "not checked")
    return None


async def _waiting_runs_reason(workflow_id: str, info: dict) -> str | None:
    """Why one of the workflow's waiting runs may not be resumed, or None."""
    pending = await list_workflow_requests(workflow_id)
    for request in pending:
        if not isinstance(request, dict) or request.get("error"):
            return f"its approval requests could not be read ({(request or {}).get('error')})"
        reason = _stale_run_reason(info, request)
        if reason:
            return reason
    return None


async def _assess_workflow(workflow_id: str, info: dict | None = None, deployed: bool = False,
                           _seen: frozenset = frozenset(), _depth: int = 0) -> dict | None:
    """`None` when the workflow may run, else the blocked result to return. `deployed=True` for a
    run of the deployed version: the queries checked are the deployed ones (from the export), not
    the draft's. A workflow that its queries start or resume is checked the same way (its deployed
    version)."""
    info = info if info is not None else await get_workflow(workflow_id)
    unread = info.get("error") or info.get("warning") or next(
        (f"no {key} list" for key in ("queries", "jsObjects") if not isinstance(info.get(key), list)), None)
    if unread:
        return {"id": workflow_id, "ok": False, "blocked": True, "blocking": [],
                "error": f"Workflow not run: its queries could not be read to check them ({unread})."}
    queries = info["queries"]
    if deployed:
        queries, reason = await _deployed_queries(workflow_id, info)
        if reason:
            return {"id": workflow_id, "ok": False, "blocked": True, "blocking": [],
                    "error": f"Workflow not run: {reason}."}
    seen = _seen | {workflow_id}
    checked: dict[str, str | None] = {}
    for nested in nested_workflow_ids(queries):
        if nested in seen:
            checked[nested] = None  # already being checked
        elif _depth >= WORKFLOW_NESTING_LIMIT:
            checked[nested] = "it starts workflows nested too deep to check"
        else:
            sub = await _assess_workflow(nested, deployed=True, _seen=seen, _depth=_depth + 1)
            checked[nested] = sub["error"].removeprefix("Workflow not run: ") if sub else None
    decision = assess_workflow_actions(queries, checked)
    if not decision.allowed:
        return {"id": workflow_id, "ok": False, "blocked": True, "error": decision.message,
                "blocking": decision.blocking}
    return None


@mcp.tool()
async def run_workflow_test(workflow_id: str, data: dict | None = None, timeout: int = 60) -> dict:
    """Run the workflow's saved draft with `data` (what `executeWorkflow(data)` gets), as the
    editor's Run button does, and wait up to `timeout` s for it to end. Returns `{runId, status,
    result?, logs, steps, error?}`; still going at the timeout → `status: "running"` and a note.
    Refused (`blocked`) unless every query of the workflow passes the read-only policy."""
    blocked = await _assess_workflow(workflow_id)
    if blocked:
        return blocked
    before = await _test_run_ids(workflow_id)
    start = await _workflows("run_start", {"workflow_id": workflow_id, "mode": "EDIT", "data": data or {}})
    if not isinstance(start, dict) or start.get("error"):
        return start if isinstance(start, dict) else {"error": "no answer from the test run"}
    run_id = start.get("workflowRunId")
    deadline = time.monotonic() + max(0, timeout)
    while not run_id:
        # Appsmith can accept the run with an empty answer: the run is the new one in the history.
        now = await _test_run_ids(workflow_id) if before is not None else None
        new = [r for r in now or [] if r not in before]
        if new:
            run_id = new[0]
            break
        if time.monotonic() >= deadline:
            return {"runId": None, "status": "started",
                    "note": f"Appsmith accepted the test run without a run id, and no new run showed in the "
                            f"history within {timeout}s: see list_workflow_runs later."}
        await asyncio.sleep(WORKFLOW_POLL_S)
    while True:
        run = await _workflows("run", {"workflow_id": workflow_id, "run_id": run_id, "mode": "EDIT"})
        if not isinstance(run, dict):
            return {"runId": run_id, "error": "no result reading the run"}
        if run.get("error") and run.get("status") == "unknown":
            return run
        if run.get("status") not in ("running", "pending"):
            return run
        if time.monotonic() >= deadline:
            return {**run, "status": "running",
                    "note": f"Still running after {timeout}s: read it later with get_workflow_run."}
        await asyncio.sleep(WORKFLOW_POLL_S)


@mcp.tool()
async def trigger_workflow(workflow_id: str, data: dict | None = None) -> dict:
    """Start a run of the deployed version with `data`, as a webhook call would, without waiting.
    Returns `{workflowRunId}`; follow it with `get_workflow_run`. When Appsmith gives no run id it
    returns `{started: true, workflowRunId: null, note}`. Refused unless the workflow is
    deployed and every query of it passes the read-only policy."""
    info = await get_workflow(workflow_id)
    if info.get("error") and not info.get("name"):
        return info
    if not info.get("deployed"):
        raise ValueError(f"{info.get('name') or workflow_id} is not deployed; deploy it first (deploy_workflow)")
    blocked = await _assess_workflow(workflow_id, info, deployed=True)
    if blocked:
        return blocked
    raw = await _workflows("run_start", {"workflow_id": workflow_id, "mode": "PUBLISHED", "data": data or {}})
    if not isinstance(raw, dict) or raw.get("error"):
        return _as_dict(raw)
    if raw.get("workflowRunId"):
        return {"workflowRunId": raw["workflowRunId"]}
    return {"started": True, "workflowRunId": None,
            "note": "Appsmith accepted the run without a run id: see list_workflow_runs."}


async def _test_run_ids(workflow_id: str) -> list | None:
    """Ids of the workflow's test runs (newest first), or None when the history cannot be read."""
    raw = await _workflows("runs", {"workflow_id": workflow_id})
    if not isinstance(raw, list) or any(isinstance(r, dict) and r.get("error") for r in raw):
        return None
    return [r.get("runId") for r in raw if isinstance(r, dict) and r.get("mode") == "EDIT" and r.get("runId")]


@mcp.tool()
async def list_workflow_runs(workflow_id: str, failed_only: bool = False, limit: int = 20) -> list:
    """The workflow's runs, test (`mode: EDIT`) and deployed (`PUBLISHED`), newest first:
    `[{runId, status, mode, startedAt, endedAt}]`."""
    raw = await _workflows("runs", {"workflow_id": workflow_id})
    if not isinstance(raw, list):
        return [raw]
    runs = [r for r in raw if not failed_only or r.get("status") in ("failed", "timed_out")]
    return runs[: max(0, limit)]


@mcp.tool()
async def get_workflow_run(workflow_id: str, run_id: str) -> dict:
    """One run in detail: `{runId, mode, status, startedAt, endedAt, steps: [{status, at,
    description}], logs, result?, error?}`."""
    raw = await _workflows("run", {"workflow_id": workflow_id, "run_id": run_id})
    return _as_dict(raw)


@mcp.tool()
async def terminate_workflow_run(workflow_id: str, run_id: str) -> dict:
    """Stop a running run. Returns `{runId, terminated, status}` read back after the stop."""
    raw = await _workflows("terminate", {"workflow_id": workflow_id, "run_id": run_id})
    return _as_dict(raw)

@mcp.tool()
async def list_workflow_requests(workflow_id: str | None = None, workspace_id: str | None = None) -> list:
    """Approval requests waiting on a resolution (made by `assignRequest` in a workflow), from the
    workflow's open runs: `[{requestId, workflowId, runId, mode, requestName, resolutions, message,
    metadata, createdAt}]`. Without `workflow_id`, every workflow of the workspace that has
    requests."""
    raw = await _workflows("requests", {"workflow_id": workflow_id, "workspace_id": workspace_id})
    return _as_list(raw)


@mcp.tool()
async def resolve_workflow_request(request_id: str, resolution: str, payload: dict | None = None,
                                   workflow_id: str | None = None) -> dict:
    """Resolve an approval request with one of its `resolutions`; `payload` reaches the workflow
    as the resolution metadata. Resolving resumes the run, so it is refused (`blocked`) unless every
    query of the workflow passes the read-only policy. Returns `{requestId, resolution, resolved,
    persisted}`, where `persisted` means the request is no longer pending. Pass `workflow_id` when
    known: it saves looking through the workspace."""
    pending = await list_workflow_requests(workflow_id)
    unread = next((r for r in pending if isinstance(r, dict) and r.get("error")), None)
    if unread:
        raise ValueError(f"Cannot read the approval requests: {unread['error']}")
    req = next((r for r in pending if isinstance(r, dict) and r.get("requestId") == request_id), None)
    if not req:
        raise ValueError(f"No pending approval request {request_id}; see list_workflow_requests.")
    if resolution not in (req.get("resolutions") or []):
        raise ValueError(f"resolution must be one of: {', '.join(req.get('resolutions') or [])}")
    info = await get_workflow(req["workflowId"])
    blocked = await _assess_workflow(req["workflowId"], info, deployed=req.get("mode") != "EDIT")
    if blocked:
        return blocked
    stale = _stale_run_reason(info, req)
    if stale:
        return {"id": req["workflowId"], "ok": False, "blocked": True, "blocking": [],
                "error": f"Workflow not run: {stale}."}
    raw = await _workflows("resolve", {"request_id": request_id, "workflow_id": req["workflowId"],
                                       "resolution": resolution, "resolutions": req["resolutions"],
                                       "payload": payload})
    return _as_dict(raw)

_CRON_FIELD = re.compile(r"^[0-9A-Za-z*?,/\-]+$")


def _check_cron(cron: str) -> str:
    fields = str(cron or "").split()
    if len(fields) != 5 or not all(_CRON_FIELD.match(f) for f in fields):
        raise ValueError("cron must have 5 fields: minute hour day-of-month month day-of-week "
                         "(e.g. \"0 9 * * 1\" = Mondays 09:00).")
    return " ".join(fields)


@mcp.tool()
async def list_workflow_schedules(workflow_id: str) -> list:
    """The workflow's scheduled triggers: `[{scheduleId, name, enabled, cron, timezone, data}]`."""
    raw = await _workflows("schedules", {"workflow_id": workflow_id})
    return _as_list(raw)


@mcp.tool()
async def set_workflow_schedule(workflow_id: str, cron: str, timezone: str = "UTC", data: dict | None = None,
                                enabled: bool = True, schedule_id: str | None = None,
                                name: str | None = None) -> dict:
    """Create (no `schedule_id`) or update a scheduled trigger. `cron` has 5 fields (minute hour
    day-of-month month day-of-week), `timezone` an IANA name, `data` is what the run gets. It runs
    the deployed version. An enabled schedule makes runs, so it is refused (`blocked`) unless every
    query of the workflow passes the read-only policy. Returns `{scheduleId, enabled, cron,
    timezone, data, persisted, note?}`."""
    cron = _check_cron(cron)
    info = None
    if enabled:
        info = await get_workflow(workflow_id)
        blocked = await _assess_workflow(workflow_id, info, deployed=True)
        if blocked:
            return blocked
    raw = await _workflows("schedule_save", {
        "workflow_id": workflow_id, "schedule_id": schedule_id, "cron": cron, "timezone": timezone,
        "message": json.dumps(data if data is not None else {}), "enabled": bool(enabled), "name": name})
    return _as_dict(raw)


@mcp.tool()
async def set_workflow_schedule_state(workflow_id: str, schedule_id: str, enabled: bool) -> dict:
    """Turn a scheduled trigger on or off. Turning it on is refused (`blocked`) unless every query
    of the workflow passes the read-only policy. Returns `{scheduleId, enabled, persisted}`."""
    if enabled:
        blocked = await _assess_workflow(workflow_id, deployed=True)
        if blocked:
            return blocked
    raw = await _workflows("schedule_state", {"workflow_id": workflow_id, "schedule_id": schedule_id,
                                              "enabled": bool(enabled)})
    return _as_dict(raw)


@mcp.tool()
async def export_workflow(workflow_id: str) -> dict:
    """The workflow as the editor exports it (its JSON file: workflow, JS, queries). Literal
    credential headers are redacted. Feed it to `import_workflow` to copy the workflow."""
    raw = await _workflows("export", {"workflow_id": workflow_id})
    return _as_dict(raw)


@mcp.tool()
async def import_workflow(workflow_json: dict | str, workspace_id: str | None = None,
                          workflow_id: str | None = None, confirm: bool = False) -> dict:
    """Import an exported workflow into a workspace (default: the open one). With `workflow_id`
    the file replaces that workflow instead of making a new one: without `confirm` nothing is
    imported and `{confirmed: false, wouldReplace: {id, name}}` is returned to show the user.
    Schedules in the file come in turned off (`schedulesTurnedOff`): `set_workflow_schedule_state`
    turns them on after checking the queries. Returns `{id, name, mainJsObjectId, isPartialImport,
    unconfiguredDatasources}`; a partial import lists the datasources to set up. Redacted values
    (`[REDACTED]`) come back literally: fix them after."""
    try:
        data = json.loads(workflow_json if isinstance(workflow_json, str) else json.dumps(workflow_json))
    except ValueError as e:
        raise ValueError("import_workflow: workflow_json is not JSON (pass what export_workflow returned).") from e
    if workflow_id and not confirm:
        current = await get_workflow(workflow_id)
        if current.get("error") and not current.get("name"):
            return current
        return {"confirmed": False, "wouldReplace": {"id": workflow_id, "name": current.get("name")}}
    turned_off = _schedules_off(data)
    raw = await _workflows("import", {"file": json.dumps(data), "workspace_id": workspace_id,
                                      "target_workflow_id": workflow_id})
    if isinstance(raw, dict) and turned_off and not raw.get("error"):
        raw = {**raw, "schedulesTurnedOff": turned_off}
    return _as_dict(raw)


def _schedules_off(node) -> list[str]:
    """Turn every active schedule in an export file off, in place; the names turned off."""
    names: list[str] = []
    if isinstance(node, dict):
        if "scheduleSpec" in node and node.get("state") == "ACTIVE":
            node["state"] = "INACTIVE"
            names.append(str(node.get("name") or "unnamed schedule"))
        for value in node.values():
            names += _schedules_off(value)
    elif isinstance(node, list):
        for value in node:
            names += _schedules_off(value)
    return names


@mcp.tool()
async def create_workflow_approval_page(workflow_id: str, application_id: str | None = None) -> dict:
    """Have Appsmith add a page to an app (default: the open one) that lists the workflow's
    approval requests and resolves them. Returns `{pageId, pageName, applicationId, persisted}`;
    `refresh_page` to see the page in the editor."""
    raw = await _workflows("approval_page", {"workflow_id": workflow_id, "application_id": application_id})
    return _as_dict(raw)

@mcp.tool()
async def open_workflow(workflow_id: str, timeout: int = 40) -> dict:
    """Open a workflow in the editor so the regular tools work on it: `create_queries` /
    `update_queries` / `get_queries` for its queries, `create_js_objects` / `update_js_objects` /
    `patch_js_objects` for its JS (`Main.executeWorkflow(data)` is the entry point and cannot be
    removed). Widget tools are refused there. `get_build_context` then reports
    `context: "workflow"`. Use `navigate` to go back to an app."""
    raw = await _workflows("editor_url", {"workflow_id": workflow_id})
    if not isinstance(raw, dict) or not raw.get("url"):
        return raw if isinstance(raw, dict) else {"error": "could not build the workflow editor URL"}
    url = raw["url"]
    await _reload_editor(url)
    loaded, ctx = await _wait_for_editor(
        timeout, lambda c: c.get("context") == "workflow" and c.get("workflowId") == workflow_id)
    if loaded:
        return {"opened": ctx.get("workflowName"), "url": url, "context": ctx}
    return {"error": f"workflow editor did not finish loading {workflow_id} in {timeout}s — retry open_workflow",
            "url": url, "context": ctx}


@mcp.tool()
async def rename_workflow(workflow_id: str, name: str) -> dict:
    """Rename a workflow. Returns `{id, name, persisted}` read back from the server."""
    raw = await _workflows("rename", {"workflow_id": workflow_id, "name": name})
    return _as_dict(raw)


@mcp.tool()
async def delete_workflows(workflow_ids: list[str], confirm: bool = False):
    """Delete workflows permanently (their queries, JS, run history and webhook go with them).
    Without `confirm` nothing is deleted: returns `{confirmed: false, wouldDelete: [{id, name}]}` to
    show the user. With `confirm=true` returns `[{id, name, deleted, persisted}]`, where `persisted`
    means the workflow is gone from the workspace list."""
    raw = await _workflows("delete", {"ids": workflow_ids}, confirm=confirm)
    if not confirm and isinstance(raw, list):
        return {"confirmed": False, "wouldDelete": raw}
    return _as_list(raw)


def main():
    # SIGTERM would kill the process with the session still open; as an interrupt, _lifespan runs.
    signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))
    mcp.run()


if __name__ == "__main__":
    main()
