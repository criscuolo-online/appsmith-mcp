(async () => {
    // Constants: UPDATES ([{js_object_id, body, function_names}]), SAVE_WAIT_MS.
    const store = window.__store;
    /*@include _workflow_context*/
    /*@include _js_save*/
    // In a workflow, Main.executeWorkflow is the entry point: refuse a body without it, before
    // anything is written.
    const st = store.getState();
    const workflow = (st.entities.workflows || {})[workflowEditorId(st)] || {};
    const badMain = UPDATES.find(u => workflow.mainJsObjectId && u.js_object_id === workflow.mainJsObjectId
        && !(u.function_names || []).includes("executeWorkflow"));
    if (badMain) return { refused: "Main must define executeWorkflow(data): it is the workflow's entry point" };
    const out = [];
    for (const u of UPDATES) {
        const id = u.js_object_id;
        const col = jsObject(id);
        const error = !col ? `js object ${id} not found` : jsOtherPage(col);
        if (error) { out.push({ id, error }); continue; }
        out.push({ id, name: col.config.name, ...(await saveJsBody(id, u.body, u.function_names)) });
    }
    return out;
})()
