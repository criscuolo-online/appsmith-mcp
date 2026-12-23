(async () => {
    const store = window.__store;
    /*@include _drop_canvas*/
    const cw = store.getState().entities.canvasWidgets || {};
    if (!cw[PARENT_ID || "0"]) return { error: `parent ${PARENT_ID} not found` };
    const parentId = dropCanvas(cw, PARENT_ID || "0");
    const parent = cw[parentId];

    // Width: caller's COLUMNS, else fill the parent canvas's full column count.
    const columns = (typeof COLUMNS === "number" && COLUMNS > 0) ? COLUMNS : (parent.snapColumns || 64);
    const leftColumn = (typeof LEFT === "number") ? LEFT : 0;
    const topRow = (typeof TOP === "number") ? TOP : 0;

    // Height: caller's ROWS, else auto-height so the box tracks the content (the widget CSS
    // sets the content to a 16:9 ratio via ui-width). Auto stays correct across editor/preview
    // where the widget's pixel width differs — a fixed row count overflows in preview. The
    // measured value is just a sensible starting estimate (16:9 at the current width).
    const rowSpace = parent.parentRowSpace || 10;
    const canvasDom = document.querySelector(`.appsmith_widget_${parentId}`);
    const widthPx = canvasDom ? canvasDom.getBoundingClientRect().width : window.innerWidth;
    const availPx = widthPx * 0.5625;
    const rows = (typeof ROWS === "number" && ROWS > 0)
        ? ROWS
        : (availPx ? Math.max(4, Math.floor(availPx / rowSpace)) : (parent.bottomRow || 30));

    const id = "w_" + Math.random().toString(36).slice(2, 10);
    store.dispatch({
        type: "WIDGET_ADD_CHILD",
        payload: {
            widgetId: parentId, type: "CUSTOM_WIDGET", newWidgetId: id,
            leftColumn, topRow, columns, rows,
            parentRowSpace: rowSpace, parentColumnSpace: parent.parentColumnSpace || 10,
            props: {},
        },
    });

    const modify = {
        ...(PROPS || {}),
        dynamicHeight: "AUTO_HEIGHT",
        minDynamicHeight: 4,
        maxDynamicHeight: 200,
    };
    if (NAME) modify.widgetName = NAME;
    // Register any {{...}} prop (e.g. the themed backgroundColor) as a dynamic binding, else
    // Appsmith stores it as a literal string and never evaluates it. A default binding replaced by
    // a literal (boxShadow: "none") leaves the list: the server refuses a page that still has it.
    const w0 = store.getState().entities.canvasWidgets[id] || {};
    const isBinding = v => typeof v === "string" && /\{\{[\s\S]*?\}\}/.test(v);
    const bindPaths = (w0.dynamicBindingPathList || []).filter(p => !(p.key in modify) || isBinding(modify[p.key]));
    const seen = new Set(bindPaths.map(p => p.key));
    for (const [k, v] of Object.entries(modify)) {
        if (isBinding(v) && !seen.has(k)) {
            bindPaths.push({ key: k }); seen.add(k);
        }
    }
    modify.dynamicBindingPathList = bindPaths;
    store.dispatch({
        type: "BATCH_UPDATE_WIDGET_PROPERTY",
        payload: { widgetId: id, updates: { modify } },
    });

    // Seeded source: write to both srcDoc and uncompiledSrcDoc via the persisting saga so
    // a reload / editor-pane interaction can't recompile stale uncompiled source over it.
    if (SEED) {
        store.dispatch({
            type: "UPDATE_WIDGET_PROPERTY_REQUEST",
            payload: { widgetId: id, propertyPath: "srcDoc", propertyValue: SRC },
        });
        store.dispatch({
            type: "UPDATE_WIDGET_PROPERTY_REQUEST",
            payload: { widgetId: id, propertyPath: "uncompiledSrcDoc", propertyValue: SRC },
        });
    }

    const w = store.getState().entities.canvasWidgets[id];
    if (!w) return { error: "the editor did not add the widget (see get_logs)" };
    const p = await __persistLayout({ overrides: { [id]: { ...modify, ...(SEED ? { srcDoc: SRC, uncompiledSrcDoc: SRC } : {}) } } });
    return {
        widgetId: id, widgetName: w.widgetName, type: w.type, parent: w.parentId,
        columns, rows, measuredHeightPx: availPx,
        ...(p.persisted ? { persisted: true, synced: SEED } : { synced: false, error: p.error || ("save failed: HTTP " + p.status) }),
    };
})()
