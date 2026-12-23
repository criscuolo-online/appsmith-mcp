# Appsmith MCP — Recipes & implicit contracts

Patterns that aren't bugs but cost discovery cycles. Written for an agent driving the MCP so a
"simple prompt → complete build" doesn't stall on an undocumented contract. Each recipe names the
tools involved and the gotcha.

---

## 1. Download a binary file produced by a webhook (n8n / any HTTP endpoint)

When a query's response IS a file (zip/xlsx/pdf) rather than JSON, **`query.data` is already a blob
URL** — do not base64-encode it yourself.

- The REST query receives the raw binary (the webhook replies with a *Binary* response, not JSON).
- Appsmith exposes the response as a blob URL at `<query>.data`.
- Download it with the framework's `download(...)`, then release the URL:

```js
await envia_n8n.run({ finalidade, dados_bancarios, pagamento });
await download(envia_n8n.data, `PAGAMENTOS - ${hoje}.zip`, "application/zip");
URL.revokeObjectURL(envia_n8n.data);
```

Put this in a JS object function and wire it to the button's `onClick`. The base64-JSON path also
works but is the fragile one — prefer the blob URL.

## 2. Consume a CORS-restricted external API → use a server-side REST query, not `fetch` in a custom widget

A Custom Widget runs in a **cross-origin sandboxed iframe**, so `fetch()` from inside it is blocked
by CORS for restricted sources (e.g. an RSS/news proxy). A CORS-open API (some currency/weather
endpoints) works from the iframe, which is why it's inconsistent.

The reliable pattern for any external data:
- Create a **REST datasource + query** (`create_datasources` / `create_queries`). The Appsmith
  **server** makes the request, so there is no CORS.
- Parse/shape the result in a JS object if needed (e.g. RSS XML → array).
- Feed the result into the widget via `default_model` (see the JSON-string boundary note below).

## 3. Custom-widget model values arrive as JSON strings

Any NON-string value bound into a Custom Widget's `default_model` reads back inside the widget as a
**JSON string**, not its native type:

- `model.rows` bound to `{{ q.data }}` (an array) → `appsmith.model.rows` is `"[{...}]"` (string).
- `model.loading` bound to `{{ q.isLoading }}` (a boolean) → `"false"` (a truthy string!).

Parse defensively inside the widget:

```js
let rows = appsmith.model.rows;
if (typeof rows === "string") { try { rows = JSON.parse(rows); } catch (e) { rows = []; } }
const loading = String(appsmith.model.loading) === "true";
```

Plain string bindings (a name, a label) pass through untouched.

## 4. Run a query when the page opens

Setting a query's `runBehaviour: "ON_PAGE_LOAD"` (via `update_queries`) is **not enough on its own**
— the page's `layoutOnLoadActions` must be regenerated too, or the query never fires. Use
`set_page_load_actions([queryId])`: it sets `runBehaviour` AND re-saves the layout so the server
recomputes the on-load schedule, then reads it back so you can confirm. Be on the page that owns the
query (`switch_page` first). `refresh_page` to see it run immediately.

## 5. Per-row button label/color in a table

An action column whose label or color depends on the row uses `currentRow` — but the value must be
an array mapped over `processedTableData`. `manage_table_columns` auto-wraps this, so just write the
natural expression:

```jsonc
manage_table_columns(tableId, { add: [{
  id: "acao_status", label: "Status", columnType: "button",
  buttonLabel: "{{ currentRow.banido ? 'Reativar' : 'Inativar' }}",
  buttonColor: "{{ currentRow.banido ? '#16A34A' : '#D97706' }}",
  onClick:     "{{ gestaoJS.confirmarStatus(currentRow) }}"
}]})
```

Read the clicked row in `onClick` via `{{ <table>.triggeredRow }}` (NOT `selectedRow`).

## 6. Add a child to a modal/container/tabs

Pass the wrapper's id as `parent_id` to `add_widgets` — it auto-redirects to the wrapper's inner
canvas so the child actually renders (the result reports `redirectedToInnerCanvas`). You no longer
need to add-then-`reparent_widgets`.

## 7. Two icon universes

Native `ICON_WIDGET` / `ICON_BUTTON_WIDGET` / `BUTTON_WIDGET` / table `iconButton` columns use
**Blueprint** icon names — look them up with `list_icon_names("cart")`. Custom widgets use whatever
icon font YOU load (Tabler, Font Awesome, …). The same string can differ: `robot` is a Tabler icon
(works in a custom widget) but is NOT a Blueprint icon (renders blank on a native ICON_WIDGET, with
no error).

## 8. Testing a session-token-authenticated query

After updating UI session state with `set_store`,
the eval worker needs a moment to resync before a query's `{{appsmith.store.*}}` header resolves to
the new value. `execute_queries` waits for that sync by default (`await_eval`); if a query still
reports the old auth state on the first call, `refresh_page` and run it again.

Only execute a query when the read-only execution policy permits it. The MCP blocks
`execute_js_functions` and `run_command`; authoring a JS function does not authorise
the agent to execute it. Never put literal tokens in source or query headers.


## Build like a person would (maintainability)

- Feed tables/selects with `connect_widget_data(widget, query)`: the Data dropdown shows the query,
  columns get readable labels, ids are hidden, numbers are right-aligned, dates/currency formatted.
  Shape data in the query's SQL, not in `{{ q.data.map(...) }}`.
- `{{ query.data }}` with spaces is not recognised by the Data dropdown — the MCP normalises it.
- Any binding on a property with a visual control (switch, dropdown, colour) is stored with the
  "JS" toggle on, otherwise the pane shows the control and hides the code. `lint_design` reports
  `binding_hidden_in_ui` for pages built another way.
- Run behaviour: MANUAL by default (call from the event), ON_PAGE_LOAD only for what the screen
  shows on open, AUTOMATIC only with a reason (`set_run_behaviour`); `lint_design` flags AUTOMATIC.

## Packages

1. `list_packages` → `get_package(id)` → `open_module(package, module)`.
2. Query module: `get_queries` / `update_queries` (inputs are `{{inputs.x}}`). JS module:
   `update_js_objects`. UI module: widget tools + `create_queries` / `create_js_objects`
   (module-level) — saves go through the module editor itself.
3. Contract: `update_module(inputs=[...], outputs=[...])`.
4. `publish_package(id, confirm=True)` — only after the user agrees (every consuming app is affected).
5. In an app page: `update_app_packages` (the editor also upgrades on open), then
   `add_module_instances` / `update_module_instances` / `run_module_instances`, and
   `connect_widget_data(table, "<query instance>")`.

## Reading state without large payloads

Start with `get_capabilities` for registered tools and policy, then `get_build_context`
to check the current app/page/module. Capability discovery does not inspect the browser.

- `list_widgets`: ids, names, types and bounds, without full properties or sources.
- `list_children(parent_id)`: direct children of a container/modal/canvas.
- `dump_state(sections=["connections"])`: compact widget tree plus binding/event references,
  without full widget source, query SQL or JS bodies.
- `get_widget(widget_id, fields=["text", "isVisible"])`: only the properties you need.
- `get_queries` / `get_js_objects` / `get_custom_widget`: source only when it is needed.
- `export_page(summary=True)`: structural summary of the persisted page DSL. It covers the
  page's widget layout, not queries or JS objects. `save_to_path` writes a local file.

Avoid an unrestricted `dump_state(verbose=True)` for routine discovery. Text-based
connection references are hints, not a complete dependency graph of arbitrary JavaScript.

## Diagnosing and verifying a saved change

1. Call `get_build_context`: confirm the intended app/page/module and `consistent` state.
   Use `switch_page` / `open_module` before authoring another page/module.
2. Apply the smallest targeted change. `configure_table` and `set_validation` accept named
   options/rules; omitted/None values are unchanged, while false/zero/empty text are written.
3. Check persistence in the result. These two helpers raise on an unconfirmed save.
   `set_widget_events` returns `ok`/`persisted` per event, preserves mixed-success batches,
   and raises if every target failed. Repeated widget/event pairs are saved/reported once,
   using the last code supplied. Inspect errors before continuing.
4. Re-read the affected values. For page persistence verification, reload when appropriate
   and inspect again. A screenshot or Redux dispatch alone does not prove the save landed.
5. `get_eval_errors` diagnoses broken bindings; `get_render_health` / `check_layout` inspect
   rendered geometry. `capture_screenshot` verifies appearance and can scroll a target into view.

When the connection drops after a mutation, its outcome can be partial. Re-read the state
before retrying. Do not automatically repeat a write. A full page DSL export can be restored
with `import_page`, but it does not restore queries, JS objects, datasources or packages.

## Responsive applications (Anvil)

A responsive app has no grid. `get_build_context()` reports `layoutSystem: "ANVIL"`; the layout
of an app is fixed at creation (`create_app(name, layout="responsive")`), and `update_app` refuses
to switch it (Appsmith rejects mixing layouts, #42525). Build it top-down:

1. **Page → sections.** `add_widgets` with no target appends a widget as a new last row: the
   editor wraps it in a new Section and Zone, reported in `alsoCreated` (keep their ids).
2. **Section → zones.** `set_section_zones(section_id, widths=[8, 4])`: 1 to 4 zones whose widths
   (in twelfths) sum to 12. Fewer zones merge into the last kept one (`mergedZones`), never delete
   widgets. On narrow screens zones stack.
3. **Zones → widgets.** `add_widgets([{widget_type, parent_id, after?, before?, props?, name?}])`:
   - `parent_id` = a Zone: a new last row in it; a Section: a new zone at its end (max 4);
     a modal/sheet: a new row inside it; a Card: the Zone inside the card (`innerZoneId`);
   - `after` / `before` = a widget: a new row right below / above that widget's row.
   `left`/`top`/`columns`/`rows` are refused. Classic types are translated when a WDS equivalent
   exists (`TABLE_WIDGET_V2` → `WDS_TABLE_WIDGET`, with a warning); `list_widget_types(family=
   "responsive")` lists what this instance registers. Move widgets with `reparent_widgets` (same
   targets).
4. **Cards and lists.** `WDS_CARD_WIDGET` holds its content in an inner Zone: target the card (or
   its `innerZoneId`), never the card's column. A card drop can create two zones with the same
   name; `add_widgets` renames the duplicate (`renamedDuplicates`). A new card has its header
   off (`showHeader: false`): pass `showHeader: true` with its `title`. For a list of cards use
   one card per zone of a section (`set_section_zones([4, 4, 4])`, up to 4 per row, more sections
   for more rows), or a `create_custom_widget` that renders the cards from its model. Avoid
   `WDS_LIST_VIEW_WIDGET`: in live tests its rows never resolved `currentItem` and the first row
   crashed, in preview and in the deployed app (`add_widgets` warns when you add one).
5. **Modal.** Add a `WDS_MODAL_WIDGET` with no target (it always goes on the page, outside the
   layout); fill it with `parent_id` = the modal, which creates a Section and Zone inside it.
   Open it with `showModal(Modal1.name)`; a closed modal is not in the DOM, so check its content
   with `preview_hidden`.
6. **Theme.** `update_app(theme_settings={...})` takes only the WDS keys: `accentColor` (the seed of
   every color), `colorMode` (`LIGHT`/`DARK`), `borderRadius` (`0px`/`8px`/`20px`), `density` and
   `sizing` (0.8/1/1.2), `fontFamily`, `appMaxWidth` (`UNLIMITED`/`LARGE`/`MEDIUM`). The given keys
   merge into the current theme. On Business/Enterprise a theme with `themeSource: "INSTANCE"`
   follows the instance's brand theme and ignores these keys: changing one switches the app to
   `"CUSTOM"` (reported in `warnings`). WDS widgets follow the theme; do not hard-code colors.

**Grid-only tools refuse on responsive pages**, with a hint: `set_widget_bounds` (use
`set_section_zones` and `reparent_widgets`), `check_layout` (use `get_render_health`),
`reset_widget_tree` (delete and re-add), `manage_tabs` (add a `WDS_TABS_WIDGET` and set its tabs
with `update_widgets`) and `lint_design`. Layout-independent tools work as usual: `update_widgets`,
`rename_widgets`, `delete_widgets`, `set_widget_events`, `find_widgets`, `list_children`, queries,
JS objects. `import_page` refuses a DSL of the other layout system; `clear_canvas` deletes every
section and modal.

**Tables.** `configure_table` and `connect_widget_data` cover `TABLE_WIDGET_V2` only and refuse a
`WDS_TABLE_WIDGET` without writing: bind it with `update_widgets` (`tableData: "{{q.data}}"`) and
set its options there (`isVisibleSearch`, `isVisiblePagination`, `pageSize`, `isSortable`).

**Known limits.** Right after `switch_page`, a new widget can be lost to the page's late fetch
(`persisted: false`): `refresh_page` and add again. `import_page` into the page the editor has open
can be overwritten by the editor's own pending save: it waits for the editor to be quiet, reads
the page back and rewrites once (`verified`, `rewrites`); on an `error`, import with another page
open. UI-module
instances are refused on responsive pages until verified.

## Workflows

A workflow is server-side logic with no UI (Appsmith Business). `list_workflows` answers
`{unavailable: true}` on an instance without Workflows. Every workflow has a JS object `Main`;
its `executeWorkflow(data)` is the entry point and gets the trigger data.

1. **Build.** `create_workflow(name, main_body?)`, then `open_workflow(id)`: the regular tools
   now work on the workflow (`get_build_context` reports `context: "workflow"`).
   `create_queries` / `update_queries` add its queries; `update_js_objects` / `patch_js_objects`
   edit `Main` and other JS. An edit that removes `executeWorkflow` from `Main` is refused. Widget
   tools are refused: a workflow has no page. `navigate` goes back to an app.
2. **Inside `Main`.** Call queries as in an app (`await q_orders.run({id: data.id})`).
   `appsmith.workflows.response({statusCode, body})` sets what a webhook caller gets back.
   `appsmith.workflows.assignRequest({requestName, message, resolutions: ["Approve", "Reject"],
   requestToUsers: [email] | requestToGroups: [group], metadata})` pauses the run until somebody
   resolves the request; it then returns `{resolution, payload}` (`payload` = the metadata sent
   with the resolution). A new workflow already has an approval query, `approval_request`
   (`requestName`, `approvers`, `resolutions` "Approve, Reject", `metadata`), and its `Main` calls
   `await approval_request.run()`: replace `Main` (and delete that query) when no approval is needed.
3. **Test.** `run_workflow_test(id, data)` runs the saved draft and waits (`timeout`, default 60 s)
   for `{status, result, logs, steps}`. Still running → `status: "running"`: read it later with
   `get_workflow_run`. Appsmith may accept a run without a run id: the tool then follows the new run
   in the history, or answers `status: "started"` with `runId: null` (see `list_workflow_runs`). `list_workflow_runs` / `get_workflow_run` / `terminate_workflow_run` cover the
   history, test runs (`mode: EDIT`) and deployed runs (`PUBLISHED`).
4. **Deploy.** Webhook calls, schedules and app queries run the deployed version only:
   `deploy_workflow(id)` after each change. It compares the deployed version with the draft
   (`upToDate`) and deploys once more when the deploy caught an older draft (a JS save still on its
   way); `upToDate: false` names what `differs`. `trigger_workflow(id, data)` starts a deployed run.
5. **Webhook.** `set_workflow_webhook(id, enabled=True)` returns the `url` once: it embeds the API
   key, so treat it as a secret and give it only to the caller that needs it. `list_workflows`
   and `get_workflow` never show it. Lost URL → `regenerate=True` (the old URL stops working).
   Callers send `POST <url>` with a JSON body.
6. **Schedules.** `set_workflow_schedule(id, cron="0 9 * * 1", timezone="America/Sao_Paulo",
   data)`; `set_workflow_schedule_state` turns one on or off; `list_workflow_schedules`.
7. **Approvals.** `list_workflow_requests(id?)` lists the requests that open runs wait on;
   `resolve_workflow_request(request_id, resolution, payload?)` resolves one with one of its
   `resolutions`. `create_workflow_approval_page(id)` adds a page to the open app that lists and
   resolves them.
8. **From an app.** `create_queries([{name, workflow: {workflow_id, request_type: "trigger",
   trigger_data: "{{ {id: Table1.selectedRow.id} }}"}}])`; `"get_requests"` reads approval
   requests, `"resolve_requests"` resolves one (`request_id`, `resolution`, `metadata`). A query
   that triggers or resolves stays MANUAL (call it from an event, run it with `execute_queries`):
   On page load / Automatic is refused, because it would run the workflow with no check.
9. **Copy.** `export_workflow(id)` / `import_workflow(json, workspace_id)`. Literal credential
   headers and secret-like values (the webhook key) come out as `[REDACTED]`: set them again after
   import (better: use a binding). Schedules come in turned off (`schedulesTurnedOff`).
   `import_workflow(..., workflow_id=...)` replaces that workflow: it previews first and needs
   `confirm=true`.

**Execution policy.** A run executes every query the workflow reaches, so the MCP runs a workflow
(`run_workflow_test`, `trigger_workflow`, `resolve_workflow_request`, an enabled schedule, an app
query that triggers or resolves) only when every query of that workflow passes the same read-only
policy as `execute_queries`. Otherwise the result is `blocked: true` and names the queries. A run
of the deployed version is checked against the deployed queries, read from the workflow's export
(a query deleted from the draft still runs there until the next deploy); a deployed version that
cannot be read is refused. JS is not checked: it reaches data only through the queries.
Resolving a request is refused when its run started before the checked version, because a run
goes on with the code it started with. A workflow whose queries start or resume another workflow
is checked with that workflow too (3 levels; an approval request made inside it is fine).
`deploy_workflow` is refused while a schedule is on and the draft does not pass, because the
schedule would run it. A workflow that writes data is built and deployed by the MCP, and a person
runs it. Reading (`get_requests` queries, run history) is never blocked.
