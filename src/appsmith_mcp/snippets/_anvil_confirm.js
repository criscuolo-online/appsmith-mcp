// Shared save confirmation for Anvil structure changes. Raw JS *expression* (an async function)
// injected via run_snippet(js_helpers={"__anvilConfirm": ...}); call
// `await __anvilConfirm(pageId, checks, { saveIdleMs, confirmMs })`.
//
// The editor's Anvil sagas save the page themselves (one layout PUT each, probe finding (e)), so
// nothing is PUT here. This waits for that save cycle to run, then re-reads the page from the
// server until every check passes or `confirmMs` runs out. `checks` is a list of functions
// `dsl => boolean`. Returns { confirmed: [boolean per check], fetchError }.
async (pageId, checks, opts) => {
    const store = window.__store;
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const o = opts || {};
    const ls = () => store.getState().ui.editor?.loadingStates || {};
    // SAVE_PAGE_INIT is debounced: wait until a save was seen and ended, or until nothing
    // started within saveIdleMs.
    {
        const t0 = Date.now();
        let saw = false;
        while (Date.now() - t0 < 8000) {
            const s = ls();
            if (s.saving || s.savingEntity) saw = true;
            else if (saw || Date.now() - t0 >= (o.saveIdleMs ?? 900)) break;
            await sleep(50);
        }
    }
    const confirmed = checks.map(() => false);
    let fetchError = null;
    const deadline = Date.now() + (o.confirmMs ?? 10000);
    for (;;) {
        try {
            const r = await fetch(`/api/v1/pages/${pageId}`, { credentials: "include", headers: { Accept: "application/json" } });
            const j = await r.json();
            const dsl = ((((j || {}).data || {}).layouts || [])[0] || {}).dsl || null;
            fetchError = r.ok ? null : `HTTP ${r.status}`;
            checks.forEach((check, i) => {
                if (confirmed[i] || !dsl) return;
                try { confirmed[i] = !!check(dsl); } catch (e) { confirmed[i] = false; }
            });
        } catch (e) {
            fetchError = String(e);
        }
        if (confirmed.every(Boolean) || Date.now() >= deadline) break;
        await sleep(500);
    }
    return { confirmed, fetchError };
}
