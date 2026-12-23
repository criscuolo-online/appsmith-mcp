(async () => {
    // The app's layout system, read only from the app the editor URL names. Constants: WAIT_MS,
    // APP_ID (null: whichever app the URL names; an id: that app must be the one open).
    // Helpers: __layoutSystem, __editorApp.
    //
    // Right after create_app (or any app switch) the editor re-initialises, and after deleting
    // the open app it can keep the old app, or none, while the URL already names the new one.
    // __layoutSystem() would then read FIXED and a mutation would take the wrong (grid) path.
    // So on an app editor URL, wait (bounded by WAIT_MS) until the store holds the URL's app,
    // and otherwise report { notLoaded } instead of a layout. Other pages (dashboard, viewer,
    // package editor) answer at once, unless APP_ID asks for a specific app editor.
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    // A workflow editor has no page, so no layout: report it instead of a layout system.
    /*@include _workflow_context*/
    const openWorkflowId = workflowEditorId(window.__store.getState());
    if (openWorkflowId) return { workflowEditor: true, workflowId: openWorkflowId };
    const want = APP_ID || null;
    const ok = st => (st.editorUrl ? st.matches && (!want || st.appId === want) : !want);
    const end = Date.now() + WAIT_MS;
    let st = __editorApp();
    while (!ok(st) && Date.now() < end) {
        await sleep(200);
        st = __editorApp();
    }
    if (!ok(st)) {
        return { notLoaded: true, url: st.url, urlApp: st.urlApp ?? null, editorAppId: st.appId ?? null,
                 editorAppSlug: st.appSlug ?? null };
    }
    return __layoutSystem();
})()
