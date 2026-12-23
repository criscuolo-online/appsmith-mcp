(async () => {
    // reparent_widgets on a responsive (Anvil) page. Constants: UPDATES ([{widget_id, parent_id?,
    // after?, before?}], ids or names; checked in Python), CONFIRM_MS, SAVE_IDLE_MS. Helpers:
    // __anvilTarget, __anvilConfirm.
    //
    // Each move is the editor's own drag-and-drop action, ANVIL_MOVE_WIDGET {highlight,
    // movedWidgets: [{widgetId, type, parentId}], dragMeta: {draggedOn}} (anvilDraggingSagas),
    // one at a time (the saga is takeLatest). The saga takes the widget out of its parent
    // (severTiesFromParents: an emptied row goes with it), places it at the highlight, deletes
    // the old zone when it is now empty and was its section's only zone (and then that section),
    // and saves the page. So the highlight is computed against the page as the saga sees it,
    // with the widget already taken out.
    /*@include _anvil_common*/
    const pageId = st().entities.pageList?.currentPageId;
    const rendered = st().ui.editor?.currentPageId;
    if (rendered && pageId && rendered !== pageId) {
        const error = `page context inconsistent: canvas renders ${rendered} but selected page is ${pageId} — call switch_page(${pageId}) before moving widgets`;
        return UPDATES.map(u => ({ widgetId: u.widget_id, error, persisted: false }));
    }
    const find = ref => (ref === undefined || ref === null || ref === "") ? null
        : cw()[ref] || Object.values(cw()).find(w => w && w.widgetName === ref) || null;
    // deleteWidgetFromPreset: drop the widget's entry; a layout left empty goes too unless it
    // is permanent.
    const prune = (layouts, id) => (layouts || []).map(l => {
        if (!l || !Array.isArray(l.layout)) return l;
        const inner = l.layout
            .filter(e => !(e && !e.layoutId && e.widgetId === id))
            .map(e => (e && e.layoutId ? prune([e], id)[0] : e))
            .filter(Boolean);
        const out = { ...l, layout: inner };
        return out.isPermanent || inner.length ? out : null;
    }).filter(Boolean);
    // The widget map as the move saga sees it once the widget is out of its parent.
    const withoutWidget = (all, w) => {
        const parent = all[w.parentId];
        if (!parent) return all;
        return { ...all, [parent.widgetId]: {
            ...parent,
            children: (parent.children || []).filter(c => c !== w.widgetId),
            layout: prune(parent.layout, w.widgetId),
        } };
    };
    const isInside = (id, ancestorId) => {
        for (let cur = cw()[id], hops = 0; cur && hops < 50; cur = cw()[cur.parentId], hops++) {
            if (cur.widgetId === ancestorId) return true;
        }
        return false;
    };

    const out = [];
    const moved = [];   // { res, check }
    for (const u of UPDATES) {
        const w = find(u.widget_id);
        if (!w) { out.push({ widgetId: u.widget_id, error: `widget ${u.widget_id} not found`, persisted: false }); continue; }
        const base = { widgetId: w.widgetId, widgetName: w.widgetName, type: w.type };
        const fail = error => out.push({ ...base, error, persisted: false });
        if (w.widgetId === "0") { fail("the page itself cannot be moved"); continue; }
        if (w.detachFromLayout) {
            fail(`${w.widgetName} is detached from the layout (a modal or sheet); it always stays on the page`);
            continue;
        }
        if (!u.parent_id && !u.after && !u.before) { fail("pass parent_id, after or before"); continue; }
        if ([u.after, u.before].some(ref => find(ref)?.widgetId === w.widgetId)) {
            fail(`${w.widgetName} cannot be placed next to itself`);
            continue;
        }
        const target = __anvilTarget(withoutWidget(cw(), w), {
            parent_id: u.parent_id, after: u.after, before: u.before, widget_type: w.type,
        });
        if (target.error) { fail(target.error); continue; }
        if (isInside(target.effectiveParentId, w.widgetId)) {
            fail(`${w.widgetName} cannot be moved inside itself`);
            continue;
        }
        const from = w.parentId;
        const beforeMap = cw();
        store.dispatch({
            type: "ANVIL_MOVE_WIDGET",
            payload: {
                highlight: target.highlight,
                movedWidgets: [{ widgetId: w.widgetId, type: w.type, parentId: from }],
                dragMeta: { draggedOn: target.draggedOn },
            },
        });
        const landed = await waitFor(() => {
            const x = cw()[w.widgetId];
            const p = x && cw()[x.parentId];
            return cw() !== beforeMap && x && x.parentId === target.effectiveParentId
                && p && containingLayoutId(p.layout, x.widgetId) ? x : null;
        }, 8000);
        if (!landed) { fail(`the editor did not move ${w.widgetName}; see get_logs`); continue; }
        const res = { ...base, from, effectiveParentId: landed.parentId };
        res.layoutId = containingLayoutId(cw()[landed.parentId].layout, w.widgetId);
        const removed = Object.keys(beforeMap).filter(k => !cw()[k])
            .map(k => ({ widgetId: k, widgetName: beforeMap[k].widgetName, type: beforeMap[k].type }));
        if (removed.length) res.removed = removed;
        const parentId = landed.parentId;
        const check = dsl => {
            const p = findNode(dsl, parentId);
            return !!(p && (p.children || []).some(c => c && c.widgetId === w.widgetId)
                && containingLayoutId(p.layout, w.widgetId)
                && removed.every(r => !findNode(dsl, r.widgetId)));
        };
        out.push(res);
        moved.push({ res, check });
    }
    if (!moved.length) return out;

    const { confirmed, fetchError } = await __anvilConfirm(pageId, moved.map(m => m.check),
        { saveIdleMs: SAVE_IDLE_MS, confirmMs: CONFIRM_MS });
    moved.forEach((m, i) => {
        m.res.persisted = confirmed[i];
        if (!confirmed[i]) {
            m.res.error = "save not confirmed: the server's copy of the page does not show this widget in its new place"
                + (fetchError ? ` (re-reading the page failed: ${fetchError})` : "")
                + "; check get_logs, then refresh_page and re-read before retrying";
        }
    });
    return out;
})()
