// Bring the editor's own copy of a widget in line with what __persistLayout just saved, without a
// BATCH_UPDATE (on a table that fires a saga which empties columnOrder and schedules an autosave).
// Without this the next page save is built from the old node and undoes the change. Needs `store`.
// The store may be frozen (immer): then the page is loaded again from the server. Returns whether
// the editor's copy is up to date.
const syncLiveWidget = async (id, props) => {
    const node = () => (store.getState().entities.canvasWidgets || {})[id];
    const before = node();
    const same = () => node() && Object.entries(props).every(([k, v]) => JSON.stringify(node()[k]) === JSON.stringify(v));
    if (same()) return true;
    const old = Object.fromEntries(Object.keys(props).map(k => [k, JSON.stringify(before[k])]));
    try { Object.assign(before, props); } catch (e) { /* frozen */ }
    if (same()) return true;
    const pageId = store.getState().entities.pageList?.currentPageId;
    if (!pageId || store.getState().ui.editor?.currentModuleId) return false;
    store.dispatch({ type: "FETCH_PAGE_INIT", payload: { id: pageId, pageId, isFirstLoad: false } });
    for (const end = Date.now() + 8000; Date.now() < end;) {
        // Any of the values moving means the saved page arrived; the editor may reshape the others.
        if (node() && Object.keys(old).some(k => JSON.stringify(node()[k]) !== old[k])) return true;
        await new Promise(r => setTimeout(r, 100));
    }
    return false;
};
const STALE_EDITOR = "saved, but the open editor still has the previous version: call refresh_page before any other write to this page, or that write will undo this one";
