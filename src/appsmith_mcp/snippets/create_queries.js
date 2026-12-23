(async () => {
    /*@include _xsrf*/
    /*@include _workflow_context*/
    // Auto-register bindings: walk actionConfiguration for {{...}} string leaves and record their
    // dotted paths (relative to actionConfiguration, e.g. "path", "body", "headers[1].value") in
    // the action's top-level dynamicBindingPathList — exactly the shape Appsmith persists. Without
    // this the `{{ }}` go literal ("Illegal character in path...", unevaluated bodies).
    const bindRe = /\{\{[\s\S]*?\}\}/;
    const collectBindings = (val, prefix, out) => {
        if (typeof val === "string") { if (bindRe.test(val)) out.push(prefix); return; }
        if (Array.isArray(val)) { val.forEach((v, i) => collectBindings(v, `${prefix}[${i}]`, out)); return; }
        if (val && typeof val === "object") { for (const [k, v] of Object.entries(val)) collectBindings(v, prefix ? `${prefix}.${k}` : k, out); return; }
    };
    const bindingPaths = (actionConfig, extra) => {
        const keys = [];
        collectBindings(actionConfig, "", keys);
        // Extra paths may come as "body" or {key: "body"} (the server's query policy sends the latter).
        for (const e of (extra || [])) {
            const k = (e && typeof e === "object") ? e.key : e;
            if (typeof k === "string" && k && !keys.includes(k)) keys.push(k);
        }
        return keys.map(key => ({ key }));
    };
    const out = [];
    let lastApplicationId = null;
    for (const q of QUERIES) {
        const s = window.__store.getState();
        // A plugin with no datasource of its own (the workflow plugin) gets the embedded datasource
        // the editor gives it; every other query names one of the workspace's datasources.
        let ds, datasource;
        if (q.plugin_package) {
            const plugin = (s.entities.plugins?.list || []).find(p => p.packageName === q.plugin_package);
            if (!plugin) { out.push({ error: `plugin ${q.plugin_package} is not installed`, name: q.name }); continue; }
            const ws = s.ui.applications?.currentApplication?.workspaceId || s.ui.selectedWorkspace?.workspace?.id;
            ds = { pluginId: plugin.id, workspaceId: ws };
            datasource = { name: q.datasource_name, pluginId: plugin.id, workspaceId: ws, datasourceConfiguration: {} };
        } else {
            ds = (s.entities.datasources?.list || []).find(d => d.id === q.datasource_id);
            if (!ds) { out.push({ error: `datasource ${q.datasource_id} not found in current workspace`, name: q.name }); continue; }
            datasource = { id: q.datasource_id };
        }
        const applicationId = s.ui.applications?.currentApplication?.id;
        const moduleId = s.ui.editor?.currentModuleId || null;
        const workflowId = moduleId ? null : workflowEditorId(s);
        const pageId = moduleId || workflowId ? null : (q.page_id || s.entities.pageList?.currentPageId);
        const workspaceId = ds.workspaceId;
        lastApplicationId = applicationId;

        let actionConfig = q.action_config;
        if (!actionConfig || Object.keys(actionConfig).length === 0) {
            const plugin = (s.entities.plugins?.list || []).find(p => p.id === ds.pluginId);
            actionConfig = (DEFAULTS || {})[plugin?.packageName] || {};
        }

        // Inside a package module or a workflow the query belongs to it (contextType MODULE /
        // WORKFLOW), not to a page.
        const owner = moduleId ? { moduleId, contextType: "MODULE" }
            : workflowId ? { workflowId, contextType: "WORKFLOW" } : { pageId, applicationId };
        const body = {
            name: q.name, workspaceId, ...owner,
            pluginId: ds.pluginId,
            datasource,
            actionConfiguration: actionConfig,
            dynamicBindingPathList: bindingPaths(actionConfig, q.dynamic_binding_paths),
        };
        // Settable at creation so a query does not need a follow-up update_queries call
        // just to stop running on page load.
        if (q.run_behaviour != null) body.runBehaviour = q.run_behaviour;
        if (q.confirm_before_execute != null) body.confirmBeforeExecute = q.confirm_before_execute;
        if (q.user_set_on_load != null) body.userSetOnLoad = q.user_set_on_load;
        const r = await fetch('/api/v1/actions', {
            method: 'POST', credentials: 'include',
            headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-XSRF-TOKEN': xsrf },
            body: JSON.stringify(body),
        });
        const j = await r.json();
        if (!j.responseMeta?.success) {
            out.push({ error: j.responseMeta?.error?.message || 'create failed', status: r.status, name: q.name });
            continue;
        }
        out.push({ id: j.data?.id, name: j.data?.name, ...(moduleId ? { moduleId } : workflowId ? { workflowId } : { pageId }), datasourceId: q.datasource_id,
                   runBehaviour: j.data?.runBehaviour, actionConfiguration: actionConfig });
    }
    const currentModuleId = window.__store.getState().ui.editor?.currentModuleId;
    const currentWorkflowId = workflowEditorId(window.__store.getState());
    if (currentModuleId) {
        window.__store.dispatch({ type: "FETCH_MODULE_ENTITIES_INIT", payload: { moduleId: currentModuleId } });
    } else if (currentWorkflowId) {
        window.__store.dispatch({ type: "FETCH_WORKFLOW_ACTIONS_INIT", payload: { workflowId: currentWorkflowId } });
    } else if (lastApplicationId) {
        window.__store.dispatch({ type: "FETCH_ACTIONS_INIT", payload: { applicationId: lastApplicationId } });
    }
    return out;
})()
