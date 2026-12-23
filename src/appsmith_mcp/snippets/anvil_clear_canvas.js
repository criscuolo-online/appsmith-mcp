(async () => {
    // clear_canvas on a responsive (Anvil) page. Constants: CONFIRM_MS, SAVE_IDLE_MS, STEP_MS.
    // Helper: __anvilConfirm.
    //
    // Every widget directly on the page (its sections, plus detached modals and sheets) is
    // deleted with the editor's own delete saga, WIDGET_SINGLE_DELETE: the action WIDGET_DELETE
    // forwards to for one widget (WIDGET_DELETE itself would also bulk-delete whatever the user
    // has selected). The saga removes the widget and its subtree, updates the Anvil layout and
    // saves the page, so nothing is PUT here. One at a time: each delete starts from the store
    // the previous one left. Then the page is re-read from the server to confirm.
    // (Kept inside the IIFE: run_snippet returns this expression.)
    /*@include _anvil_common*/
    const root = cw()["0"];
    if (!root) return { error: "MainContainer not found" };
    const pageId = st().entities.pageList?.currentPageId;
    const rendered = st().ui.editor?.currentPageId;
    if (rendered && pageId && rendered !== pageId) {
        return { error: `page context inconsistent: canvas renders ${rendered} but selected page is ${pageId} — call switch_page(${pageId}) first` };
    }
    const ids = (root.children || []).filter(id => cw()[id]);
    if (!ids.length) return { deleted: 0, persisted: true };
    const names = Object.fromEntries(ids.map(id => [id, cw()[id].widgetName || id]));

    const failed = [];
    for (const id of ids) {
        if (!cw()[id]) continue;  // already gone with an earlier one
        store.dispatch({
            type: "WIDGET_SINGLE_DELETE",
            payload: { widgetId: id, parentId: cw()[id].parentId || "0", disallowUndo: true, isShortcut: false },
        });
        const gone = await waitFor(() => !cw()[id] && !((cw()["0"] || {}).children || []).includes(id), STEP_MS);
        if (!gone) failed.push(id);
    }

    // The ids a layout tree lists (layout entries are widget refs or nested layouts).
    const listed = (layouts, out = []) => {
        for (const l of layouts || []) {
            for (const e of (l && l.layout) || []) {
                if (e && e.layoutId) listed([e], out);
                else if (e && e.widgetId) out.push(e.widgetId);
            }
        }
        return out;
    };
    const gone = dsl => !(dsl.children || []).some(c => ids.includes(c.widgetId))
        && !listed(dsl.layout).some(x => ids.includes(x));
    const { confirmed, fetchError } = await __anvilConfirm(pageId, [gone],
        { saveIdleMs: SAVE_IDLE_MS, confirmMs: CONFIRM_MS });
    const out = { deleted: ids.length - failed.length, persisted: !!confirmed[0] && !failed.length };
    if (failed.length) {
        out.error = `the editor did not delete ${failed.map(id => names[id]).join(", ")}; see get_logs`;
    } else if (!confirmed[0]) {
        out.error = "save not confirmed: the server's copy of the page still shows deleted widgets"
            + (fetchError ? ` (re-reading the page failed: ${fetchError})` : "")
            + "; check get_logs, then refresh_page and re-read before retrying";
    }
    return out;
})()
