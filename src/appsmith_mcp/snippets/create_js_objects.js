(async () => {
    /*@include _workflow_context*/
    const store = window.__store;
    const s = store.getState();
    const applicationId = s.ui.applications?.currentApplication?.id;
    const workspaceId = s.ui.selectedWorkspace?.workspace?.id;
    const jsPlugin = (s.entities.plugins?.list || []).find(p => p.type === "JS");
    if (!jsPlugin) return { error: "JS plugin not found" };

    // Inside a package module or workflow editor, JS objects belong to it: create them the way
    // that editor does (POST collections/actions with moduleId / workflowId + contextType).
    const moduleId = s.ui.editor?.currentModuleId;
    const workflowId = moduleId ? null : workflowEditorId(s);
    const owner = moduleId ? { moduleId, contextType: "MODULE" } : workflowId ? { workflowId, contextType: "WORKFLOW" } : null;
    if (owner) {
        /*@include _xsrf*/
        const out = [];
        for (const o of OBJECTS) {
            const body = {
                name: o.name, workspaceId, pluginId: jsPlugin.id, pluginType: "JS", body: o.body, variables: [],
                actions: (o.function_names || []).map(name => ({
                    name, workspaceId, runBehaviour: "MANUAL", clientSideExecution: true,
                    actionConfiguration: { body: "", timeoutInMillisecond: 0, jsArguments: [] },
                })),
                ...owner,
            };
            const r = await fetch('/api/v1/collections/actions', {
                method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-XSRF-TOKEN': xsrf },
                body: JSON.stringify(body),
            });
            const j = await r.json();
            if (!j.responseMeta?.success) { out.push({ name: o.name, error: j.responseMeta?.error?.message || 'create failed', status: r.status }); continue; }
            out.push({ name: o.name, ...(moduleId ? { moduleId } : { workflowId }), functionNames: o.function_names, id: j.data?.id || null,
                ...(j.data?.id ? {} : { error: "the server returned no id for the new JS object" }) });
        }
        store.dispatch(moduleId ? { type: "FETCH_MODULE_ENTITIES_INIT", payload: { moduleId } }
            : { type: "FETCH_WORKFLOW_JS_ACTIONS_INIT", payload: { workflowId } });
        return out;
    }

    const openPage = () => store.getState().entities.pageList?.currentPageId;
    const here = openPage();
    const before = new Set((store.getState().entities.jsActions || []).map(j => j.config?.id));
    const requested = [];
    for (const o of OBJECTS) {
        const pageId = o.page_id || s.entities.pageList?.currentPageId;
        const actions = (o.function_names || []).map(name => ({
            name, workspaceId, pageId,
            pluginId: jsPlugin.id,
            actionConfiguration: { body: "" },
        }));
        store.dispatch({
            type: "CREATE_JS_ACTION_INIT",
            payload: {
                request: {
                    name: o.name,
                    pageId, applicationId, workspaceId,
                    pluginId: jsPlugin.id,
                    pluginType: "JS",
                    body: o.body,
                    variables: [],
                    actions,
                },
                from: "JS_OBJECT_GUTTER_RUN_BUTTON",
            },
        });
        requested.push({ name: o.name, pageId, functionNames: o.function_names });
    }

    // CREATE_JS_ACTION_INIT is a saga that mints the real collection id; poll jsActions so
    // the caller gets the id needed for execute_js_functions / patch_js_objects.
    const wanted = new Set(OBJECTS.map(o => o.name));
    const found = {};
    const start = Date.now();
    while (Date.now() - start < WAIT_MS && Object.keys(found).length < OBJECTS.length) {
        for (const j of (store.getState().entities.jsActions || [])) {
            const c = j.config || {};
            if (!before.has(c.id) && wanted.has(c.name) && !found[c.name]) found[c.name] = c.id;
        }
        if (Object.keys(found).length >= OBJECTS.length) break;
        await new Promise(r => setTimeout(r, 200));
    }

    // The editor opens what it creates, so an object of another page takes it there, and the next
    // write would land on that page.
    if (requested.some(o => found[o.name] && o.pageId !== here)) {
        for (const end = Date.now() + 3000; Date.now() < end && openPage() === here;) await new Promise(r => setTimeout(r, 100));
    }
    const moved = openPage() !== here
        ? { warning: `the editor is now on page ${openPage()}: switch_page(${here}) before writing to the previous page` } : {};

    return requested.map(o => ({ dispatched: true, name: o.name, pageId: o.pageId, functionNames: o.functionNames, id: found[o.name] || null, ...moved,
        ...(found[o.name] ? {} : { error: "the JS object did not appear: the name may be taken or invalid (see get_logs)" }) }));
})()
