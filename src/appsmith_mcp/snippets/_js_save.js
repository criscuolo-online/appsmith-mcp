// Saving a JS object body the way the editor does (UPDATE_JS_ACTION_BODY_INIT). Needs `store`
// and _workflow_context.
//
// Two things about that action decide how it must be used. Its save is debounced (100 ms) across
// ALL JS objects, so of two dispatches in a row only the last is ever saved: one object at a time.
// And the reducer shows the new body at once, before anything is sent, so the store cannot tell a
// saved body from a pending one: only the server's copy can.
const jsObject = id => (store.getState().entities.jsActions || []).find(j => j.config?.id === id);
// An object of another page is in the store too, but the editor only evaluates the open page:
// its body would change without its functions following.
const jsOtherPage = col => {
    const s = store.getState();
    if (s.ui.editor?.currentModuleId || workflowEditorId(s)) return null;
    const open = s.entities.pageList?.currentPageId;
    const page = col.config.pageId;
    return page && open && page !== open
        ? `${col.config.name} belongs to page ${page}, not to the open one — switch_page(${page}) and retry` : null;
};
const jsServerBody = async (id) => {
    const s = store.getState();
    const moduleId = s.ui.editor?.currentModuleId;
    const workflowId = moduleId ? null : workflowEditorId(s);
    const url = moduleId ? `/api/v1/modules/${moduleId}/entities`
        : `/api/v1/collections/actions?${workflowId ? `workflowId=${workflowId}`
            : `pageId=${jsObject(id)?.config.pageId || s.entities.pageList?.currentPageId}`}`;
    try {
        const j = await (await fetch(url, { credentials: "include", headers: { "Accept": "application/json" } })).json();
        const found = Object.values(j.data || {}).flat().find(c => c && c.id === id);
        return found ? found.body : undefined;
    } catch (e) { return undefined; }
};
// Returns { persisted, functionNames, error?, warning? }. `expected`: the function names the body
// declares, or null when unknown.
const saveJsBody = async (id, body, expected) => {
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const same = (a, b) => String(a).replace(/\r\n/g, "\n") === String(b).replace(/\r\n/g, "\n");
    const names = () => (jsObject(id)?.config.actions || []).map(a => a.name);
    const end = Date.now() + SAVE_WAIT_MS;
    store.dispatch({ type: "UPDATE_JS_ACTION_BODY_INIT", payload: { id, body, isReplay: false } });
    let saved = false;
    while (!saved && Date.now() < end) {
        await sleep(200);
        saved = same(await jsServerBody(id), body);
    }
    if (!saved) {
        return { persisted: false, functionNames: names(),
                 error: "save not confirmed: the server still has the previous code (see get_logs); read it back with get_js_objects before retrying" };
    }
    // The re-parse that adds/removes member functions comes after the save.
    const wanted = expected && expected.length ? [...expected].sort().join() : null;
    let last = null, stableSince = Date.now();
    while (Date.now() < end) {
        const now = [...names()].sort().join();
        if (now !== last) { last = now; stableSince = Date.now(); }
        const idle = !jsObject(id)?.isLoading;
        if (idle && (wanted === null ? Date.now() - stableSince >= 400 : now === wanted)) break;
        await sleep(100);
    }
    const out = { persisted: true, functionNames: names() };
    if (wanted !== null && last !== wanted) {
        out.warning = `code saved, but the editor lists other functions than the ones expected (${expected.join(", ")}); check get_eval_errors for a syntax error`;
    }
    return out;
};
