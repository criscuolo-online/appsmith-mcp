(async () => {
    // Constants: QUERIES, DEFAULTS, REFETCH_WAIT_MS.
    const store = window.__store;
    /*@include _xsrf*/
    /*@include _workflow_context*/
    /*@include _action_save*/
    /*@include _redact*/
    const out = [];
    for (const q of QUERIES) {
        const s = store.getState();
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
                   runBehaviour: j.data?.runBehaviour, actionConfiguration: redactAction(actionConfig) });
    }
    const stale = await refetchActions(out.filter(r => r.id).map(r => r.id));
    for (const r of out) if (stale.includes(r.id)) (r.warnings = r.warnings || []).push(STALE_QUERY);
    return out;
})()
