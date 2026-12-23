// Shared by the snippets that save queries. Needs `store` and _workflow_context.
//
// Appsmith only evaluates the {{ }} whose dotted path (relative to actionConfiguration, e.g.
// "path", "body", "headers[1].value") is in the action's dynamicBindingPathList; the others go out
// as literal text. So the list is always rebuilt from the final configuration. `extra` paths may
// come as "body" or { key: "body" }.
const bindingPaths = (actionConfig, extra) => {
    const keys = [];
    const walk = (val, path) => {
        if (typeof val === "string") { if (/\{\{[\s\S]*?\}\}/.test(val)) keys.push(path); }
        else if (Array.isArray(val)) val.forEach((v, i) => walk(v, `${path}[${i}]`));
        else if (val && typeof val === "object") for (const [k, v] of Object.entries(val)) walk(v, path ? `${path}.${k}` : k);
    };
    walk(actionConfig, "");
    for (const e of (extra || [])) {
        const k = (e && typeof e === "object") ? e.key : e;
        if (typeof k === "string" && k && !keys.includes(k)) keys.push(k);
    }
    return keys.map(key => ({ key }));
};
const actionConfigOf = id => (store.getState().entities.actions || []).find(a => a.config?.id === id)?.config;
// Ask the editor for the queries again and wait until it has the new version of every id in `ids`:
// a query run before that still runs the old one. Returns the ids that did not arrive.
const refetchActions = async (ids) => {
    const s = store.getState();
    const moduleId = s.ui.editor?.currentModuleId;
    const workflowId = moduleId ? null : workflowEditorId(s);
    const applicationId = s.ui.applications?.currentApplication?.id;
    if (!moduleId && !workflowId && !applicationId) return [];
    const before = Object.fromEntries(ids.map(id => [id, actionConfigOf(id)]));
    store.dispatch(moduleId ? { type: "FETCH_MODULE_ENTITIES_INIT", payload: { moduleId } }
        : workflowId ? { type: "FETCH_WORKFLOW_ACTIONS_INIT", payload: { workflowId } }
        : { type: "FETCH_ACTIONS_INIT", payload: { applicationId } });
    const stale = () => ids.filter(id => !actionConfigOf(id) || actionConfigOf(id) === before[id]);
    for (const end = Date.now() + REFETCH_WAIT_MS; Date.now() < end && stale().length;) await new Promise(r => setTimeout(r, 50));
    return stale();
};
const STALE_QUERY = "saved, but the open editor does not show it yet: refresh_page before running it";
