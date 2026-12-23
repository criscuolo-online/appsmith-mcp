(async () => {
    const store = window.__store;
    const cw = () => store.getState().entities.canvasWidgets || {};
    const w = cw()[WIDGET_ID];
    if (!w) return { error: `widget ${WIDGET_ID} not found` };
    if (w.type !== "TABS_WIDGET") return { error: `widget is ${w.type}, not TABS_WIDGET` };
    const tabsObj = () => (cw()[WIDGET_ID] || {}).tabsObj || {};
    const ordered = () => Object.values(tabsObj()).sort((a, b) => a.index - b.index);
    const waitFor = async (pred) => {
        for (const end = Date.now() + 3000; Date.now() < end;) {
            if (pred()) return true;
            await new Promise(r => setTimeout(r, 50));
        }
        return !!pred();
    };

    const before = ordered().map(t => t.label);
    const result = { added: [], removed: [], reordered: false };
    const errors = [];
    const removedIds = [];  // the tabs' canvases and everything in them: a loss asked for
    const subtree = id => [id, ...((cw()[id] || {}).children || []).flatMap(subtree)];

    for (const tabId of REMOVE) {
        const tab = tabsObj()[tabId];
        if (!tab) { errors.push(`tab ${tabId} not found`); continue; }
        // The editor silently ignores deleting the only tab left.
        if (ordered().length === 1) { errors.push(`tab ${tabId} is the last tab, which cannot be removed`); continue; }
        // The saga looks the tab up by its CANVAS id and drops the entry at this POSITION of the
        // ordered tabs (not the stored `index`, which may have holes).
        const content = subtree(tab.widgetId);
        store.dispatch({
            type: "WIDGET_DELETE_TAB_CHILD",
            payload: { id: tab.id, index: ordered().findIndex(t => t.id === tabId), isVisible: tab.isVisible,
                       label: tab.label, widgetId: tab.widgetId },
        });
        if (await waitFor(() => !tabsObj()[tabId] && !cw()[tab.widgetId])) { result.removed.push(tabId); removedIds.push(...content); }
        else errors.push(`the editor did not remove tab ${tabId}`);
    }

    for (const tab of ADD) {
        // The saga generates the id, label, and child Canvas: the new tab is the one not there before.
        const known = new Set(Object.keys(tabsObj()));
        const added = () => Object.keys(tabsObj()).find(id => !known.has(id));
        store.dispatch({ type: "WIDGET_ADD_NEW_TAB_CHILD", payload: { widgetId: WIDGET_ID } });
        if (!await waitFor(added)) { errors.push(`the editor did not add tab ${tab.label || ""}`.trim()); continue; }
        const id = added();
        if (tab.label) {
            const now = tabsObj();
            store.dispatch({
                type: "BATCH_UPDATE_WIDGET_PROPERTY",
                payload: { widgetId: WIDGET_ID, updates: { modify: { tabsObj: { ...now, [id]: { ...now[id], label: tab.label } } } } },
            });
        }
        result.added.push({ id, label: tab.label || tabsObj()[id].label });
    }

    if (REORDER.length) {
        // Anyone not in REORDER goes after, preserving the original order.
        const listed = REORDER.filter(id => tabsObj()[id]);
        const order = [...listed, ...ordered().map(t => t.id).filter(id => !listed.includes(id))];
        store.dispatch({
            type: "BATCH_UPDATE_WIDGET_PROPERTY",
            payload: { widgetId: WIDGET_ID, updates: { modify: {
                tabsObj: Object.fromEntries(order.map((id, index) => [id, { ...tabsObj()[id], index }])) } } },
        });
        result.reordered = true;
    }

    // `defaultTab` holds a label: left on a tab that was removed, it puts the widget in error.
    const labels = ordered().map(t => t.label);
    if (result.removed.length && before.includes(w.defaultTab) && !labels.includes(w.defaultTab)) {
        result.defaultTab = labels[0];
        store.dispatch({ type: "BATCH_UPDATE_WIDGET_PROPERTY",
            payload: { widgetId: WIDGET_ID, updates: { modify: { defaultTab: labels[0] } } } });
    }

    // Tab add/remove/reorder all land in canvasWidgets (tabsObj + child canvases) before this
    // point; persist the whole tree via the shared layout PUT so the tabs survive a reload.
    const p = await __persistLayout({ removedIds });
    const out = {
        widgetId: WIDGET_ID,
        tabs: ordered().map(t => ({ id: t.id, label: t.label, widgetId: t.widgetId, index: t.index })),
        ...result,
    };
    if (p.persisted) out.persisted = true;
    else errors.push(p.error || ("save failed: HTTP " + p.status));
    if (errors.length) out.error = errors.join("; ");
    return out;
})()
