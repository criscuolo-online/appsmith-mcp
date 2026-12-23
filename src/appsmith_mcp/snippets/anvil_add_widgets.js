(async () => {
    // add_widgets on a responsive (Anvil) page. Constants: WIDGETS (resolved entries, see
    // server._anvil_add_widgets), CONFIRM_MS, SAVE_IDLE_MS. Helpers: __anvilTarget, __propertyPolicy, __anvilConfirm.
    //
    // Every structure change goes through the editor's own ANVIL_ADD_NEW_WIDGET saga, one entry at a
    // time (the saga is takeLatest, so a second dispatch would cancel a running first one). The saga
    // builds the layout tree (Section / Zone / rows) and saves the page by itself, so there is no
    // explicit layout PUT here (it would save twice). Props and the caller's name are applied after
    // the widget exists, with the same property policy as update_widgets.
    //
    // Persistence is confirmed, not assumed: after the editor's save, the page is re-read from the
    // server and each new widget must be there with its final name and plain prop values.
    // (Kept inside the IIFE: run_snippet returns this expression, and a leading comment
    // line would make `return` return nothing.)
    /*@include _anvil_common*/
    const out = [];

    const pageId = st().entities.pageList?.currentPageId;
    const rendered = st().ui.editor?.currentPageId;
    if (rendered && pageId && rendered !== pageId) {
        const error = `page context inconsistent: canvas renders ${rendered} but selected page is ${pageId} — call switch_page(${pageId}) before adding widgets`;
        return WIDGETS.map(spec => ({ type: spec.widget_type, error }));
    }

    // Entity names in use (widgets, queries, JS objects), optionally ignoring one widget.
    const usedNames = (exceptId) => {
        const names = new Set();
        for (const w of Object.values(cw())) if (w && w.widgetId !== exceptId && w.widgetName) names.add(w.widgetName);
        for (const a of st().entities.actions || []) if (a && a.config && a.config.name) names.add(a.config.name);
        for (const j of st().entities.jsActions || []) if (j && j.config && j.config.name) names.add(j.config.name);
        return names;
    };
    const uniqueName = (base, taken) => {
        const prefix = String(base).replace(/\d+$/, "") || "Widget";
        for (let n = 1; ; n++) if (!taken.has(prefix + n)) return prefix + n;
    };
    const plain = v => v === null || ["string", "number", "boolean"].includes(typeof v);

    const added = [];     // { res, expect: { [widgetId]: { widgetName?, props } } }
    for (const spec of WIDGETS) {
        const target = __anvilTarget(cw(), {
            parent_id: spec.parent_id, after: spec.after, before: spec.before,
            detach: !!spec.detach, widget_type: spec.widget_type,
        });
        if (target.error) { out.push({ type: spec.widget_type, error: target.error }); continue; }
        const id = spec.new_id || Math.random().toString(36).slice(2, 12);
        if (cw()[id]) { out.push({ type: spec.widget_type, error: `widget id ${id} already exists` }); continue; }
        const before = new Set(Object.keys(cw()));
        store.dispatch({
            type: "ANVIL_ADD_NEW_WIDGET",
            payload: {
                newWidget: { newWidgetId: id, type: spec.widget_type, width: 0, height: 0, detachFromLayout: !!spec.detach },
                highlight: target.highlight,
                dragMeta: { draggedOn: target.draggedOn, draggedWidgetTypes: "WIDGETS" },
            },
        });
        const created = await waitFor(() => cw()[id], 8000);
        if (!created) {
            out.push({ type: spec.widget_type, error: `the editor did not create the widget; check that ${spec.widget_type} is registered on this edition (list_widget_types) and see get_logs` });
            continue;
        }
        const res = { widgetId: id, widgetName: created.widgetName, type: created.type };
        const modify = {};
        if (Object.keys(spec.props || {}).length) {
            const policy = __propertyPolicy({ widget: created, props: spec.props, replaceKeys: ["chartData", "options", "sourceData"] });
            Object.assign(modify, policy.modify);
            res.applied = policy.registered;
        }
        // Internal callers' values written as they are, outside the property policy (a Custom
        // Widget's source: `{{` in its HTML is not a binding). Confirmed on the server like props.
        const raw = spec.raw_props || {};
        Object.assign(modify, raw);
        if (spec.name && spec.name !== created.widgetName) {
            if (usedNames(id).has(spec.name)) {
                res.nameError = `${spec.name} is already used by another widget, query or JS object; kept ${created.widgetName} (rename it with rename_widgets)`;
            } else {
                modify.widgetName = spec.name;
            }
        }
        if (Object.keys(modify).length) {
            store.dispatch({ type: "BATCH_UPDATE_WIDGET_PROPERTY", payload: { widgetId: id, updates: { modify } } });
        }
        // The editor names every widget of one drop against the names that existed before it,
        // so a Card dropped with a new Section + Zone gets two zones with the same name. Rename
        // the newer duplicates by id (they are brand new, so nothing refers to them yet).
        const newIds = Object.keys(cw()).filter(k => !before.has(k));
        const renamed = [];
        for (const nid of newIds) {
            const w = cw()[nid];
            if (!w || nid === id) continue;
            const others = usedNames(nid);
            if (!others.has(w.widgetName)) continue;
            const from = w.widgetName;
            const to = uniqueName(from, others);
            store.dispatch({ type: "BATCH_UPDATE_WIDGET_PROPERTY", payload: { widgetId: nid, updates: { modify: { widgetName: to } } } });
            renamed.push({ widgetId: nid, from, to });
        }
        if (renamed.length) res.renamedDuplicates = renamed;

        const w = cw()[id];
        res.widgetName = w.widgetName;
        res.effectiveParentId = w.parentId;
        const parent = cw()[w.parentId];
        res.layoutId = w.detachFromLayout ? null : containingLayoutId(parent && parent.layout, id);
        // Layout widgets the saga made around the new widget (the Section + Zone of a page drop):
        // their ids are what later entries target with parent_id.
        const around = newIds.filter(k => k !== id && cw()[k] && ["SECTION_WIDGET", "ZONE_WIDGET"].includes(cw()[k].type)
            && !(cw()[k].parentId === id));
        if (around.length) res.alsoCreated = around.map(k => ({ widgetId: k, widgetName: cw()[k].widgetName, type: cw()[k].type }));
        // Where this widget's own content goes (a Card holds a Zone).
        const inner = __anvilTarget(cw(), { parent_id: id });
        if (!inner.error && inner.effectiveParentId !== id && cw()[inner.effectiveParentId]?.type === "ZONE_WIDGET") {
            res.innerZoneId = inner.effectiveParentId;
        }
        const props = {};
        for (const [k, v] of Object.entries(modify)) if ((plain(v) || k in raw) && k !== "widgetName") props[k] = v;
        const expect = { [id]: props };
        for (const r of renamed) expect[r.widgetId] = {};
        out.push(res);
        added.push({ res, expect });
    }

    for (const r of out) if (!("persisted" in r)) r.persisted = false;
    if (!added.length) return out;

    // Let the editor's own save run (SAVE_PAGE_INIT is debounced), then confirm on the server.
    const landed = (dsl, expect) => Object.entries(expect).every(([id, props]) => {
        const node = findNode(dsl, id);
        const live = cw()[id];
        return node && live && node.widgetName === live.widgetName
            && Object.entries(props).every(([k, v]) => JSON.stringify(node[k]) === JSON.stringify(v));
    });
    const { confirmed, fetchError } = await __anvilConfirm(pageId, added.map(a => dsl => landed(dsl, a.expect)),
        { saveIdleMs: SAVE_IDLE_MS, confirmMs: CONFIRM_MS });
    added.forEach((a, i) => {
        a.res.persisted = confirmed[i];
        if (!a.res.persisted) {
            a.res.error = "save not confirmed: the server's copy of the page does not show this widget as added"
                + (fetchError ? ` (re-reading the page failed: ${fetchError})` : "")
                + "; check get_logs, then refresh_page and re-read before retrying";
        }
    });
    return out;
})()
