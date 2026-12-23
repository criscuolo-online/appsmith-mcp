(async () => {
    // Constants: UPDATES, REFETCH_WAIT_MS. Each action_config is a PATCH, merged here into the
    // stored configuration: what the tools show has its secrets replaced, so it must never be
    // what gets written back.
    const store = window.__store;
    /*@include _xsrf*/
    /*@include _workflow_context*/
    /*@include _workflow_autorun*/
    /*@include _action_save*/
    /*@include _redact*/
    const out = [];
    for (const u of UPDATES) {
        const current = actionConfigOf(u.query_id);
        if (!current) { out.push({ error: `query ${u.query_id} not found`, queryId: u.query_id }); continue; }
        const merged = { ...current };
        if (u.name) merged.name = u.name;
        const stored = current.actionConfiguration || {};
        const patch = u.action_config || {};
        merged.actionConfiguration = { ...stored, ...patch };
        if (u.json_body) {
            // The body became JSON: say so in the headers and in the body tab, keeping the rest.
            const isContentType = h => String(h?.key || "").trim().toLowerCase() === "content-type";
            const rows = patch.headers || (stored.headers || []).filter(h => !isContentType(h));
            merged.actionConfiguration.headers = rows.some(isContentType) ? rows
                : [{ key: "Content-Type", value: "application/json" }, ...rows];
            merged.actionConfiguration.formData = { ...stored.formData, apiContentType: "application/json", ...patch.formData };
        }
        if (u.run_behaviour) merged.runBehaviour = u.run_behaviour;
        const autoRun = workflowAutoRunRefusal(merged, merged.runBehaviour);
        if (autoRun) { out.push({ error: autoRun, queryId: u.query_id }); continue; }
        if (u.datasource_id) {
            // Point the query at a saved datasource (same as picking it in the editor's URL
            // dropdown): the query then inherits the datasource's base URL + headers.
            const ds = (store.getState().entities.datasources?.list || []).find(d => d.id === u.datasource_id);
            if (!ds) { out.push({ error: `datasource ${u.datasource_id} not found`, queryId: u.query_id }); continue; }
            if (ds.pluginId !== current.pluginId) { out.push({ error: `datasource ${ds.name} uses another plugin`, queryId: u.query_id }); continue; }
            merged.datasource = { id: ds.id, name: ds.name, pluginId: ds.pluginId, workspaceId: ds.workspaceId };
        }
        merged.dynamicBindingPathList = bindingPaths(merged.actionConfiguration, u.dynamic_binding_paths);
        delete merged.eventData; delete merged.isValid;
        const r = await fetch(`/api/v1/actions/${u.query_id}`, {
            method: 'PUT', credentials: 'include',
            headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-XSRF-TOKEN': xsrf },
            body: JSON.stringify(merged),
        });
        const j = await r.json();
        if (!j.responseMeta?.success) {
            out.push({ error: j.responseMeta?.error?.message || 'update failed', status: r.status, queryId: u.query_id });
            continue;
        }
        out.push({ id: u.query_id, name: j.data?.name, actionConfiguration: redactAction(j.data?.actionConfiguration) });
    }
    const stale = await refetchActions(out.filter(r => !r.error).map(r => r.id));
    for (const r of out) if (stale.includes(r.id)) (r.warnings = r.warnings || []).push(STALE_QUERY);
    return out;
})()
