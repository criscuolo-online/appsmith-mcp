(async () => {
    const store = window.__store;
    const boxesIntersect = (a, b) =>
        a.leftColumn < b.rightColumn && b.leftColumn < a.rightColumn &&
        a.topRow < b.bottomRow && b.topRow < a.bottomRow;
    const out = [];
    const added = [];
    const modalsToFix = [];
    for (const spec of WIDGETS) {
        const cw = store.getState().entities.canvasWidgets || {};
        const requestedParent = spec.parent_id || "0";
        if (!cw[requestedParent]) { out.push({ error: `parent ${requestedParent} not found`, spec }); continue; }
        // Resolve the real drop target. A MODAL/CONTAINER/TABS/FORM/LIST/STATBOX widget wraps an
        // inner CANVAS_WIDGET, and children must be parented to THAT canvas — not the outer wrapper.
        // WIDGET_ADD_CHILD does NOT auto-resolve this (unlike reparent_widgets), so a child added
        // with parent_id=<modalId> lands on the wrapper and never renders (the "empty modal/card"
        // bug). Redirect to the inner canvas here, mirroring reparent_widgets. (MainContainer "0"
        // and any explicit CANVAS_WIDGET id are already canvases, so they pass through untouched;
        // for a TABS_WIDGET this picks the first tab's canvas — pass a tab's canvas id to target
        // another tab.)
        let parentId = requestedParent;
        let redirectedToInnerCanvas = null;
        if (cw[parentId].type !== "CANVAS_WIDGET") {
            const innerCanvas = Object.values(cw).find(c => c.parentId === parentId && c.type === "CANVAS_WIDGET");
            if (innerCanvas) { parentId = innerCanvas.widgetId; redirectedToInnerCanvas = parentId; }
        }
        const id = spec.new_id || ("w_" + Math.random().toString(36).slice(2, 10));
        // WIDGET_ADD_CHILD mints the widget (and, for composites, its inner CANVAS_WIDGET via
        // blueprint) synchronously into canvasWidgets; BATCH_UPDATE applies props/name. Both are
        // reflected in the store immediately, so the PUT below persists the finished widget.
        store.dispatch({
            type: "WIDGET_ADD_CHILD",
            payload: {
                widgetId: parentId, type: spec.widget_type, newWidgetId: id,
                leftColumn: spec.left, topRow: spec.top,
                columns: spec.columns, rows: spec.rows,
                parentRowSpace: 10, parentColumnSpace: 10,
                props: {},
            },
        });
        // Auto-assigned name BEFORE our rename — a modal's skeleton close/cancel buttons were
        // wired to this name, so we rewrite those refs to the new name below (item 10).
        const preName = store.getState().entities.canvasWidgets[id]?.widgetName;
        // Same property policy as update_widgets: bindings/triggers registered, JS mode set the way
        // the property pane stores it, sample select defaults dropped. Sample datasets
        // (chartData/options/sourceData) are replaced, not merged, so no sample series survives.
        const created = store.getState().entities.canvasWidgets[id];
        let applied = null;
        const modify = {};
        if (created && Object.keys(spec.props || {}).length) {
            const policy = __propertyPolicy({ widget: created, props: spec.props, replaceKeys: ["chartData", "options", "sourceData"] });
            Object.assign(modify, policy.modify);
            applied = policy.registered;
        }
        if (spec.name) modify.widgetName = spec.name;
        // House rule: a TEXT_WIDGET is always auto-height (grows with its text instead of
        // clipping it). The editor's default already is on most pages, but not on all of them
        // (imported/older pages, other layout systems), so enforce it unless the caller opts out.
        let forcedAutoHeight = false;
        if (spec.widget_type === "TEXT_WIDGET" && !spec.fixed_height && created && created.dynamicHeight !== "AUTO_HEIGHT") {
            Object.assign(modify, {
                dynamicHeight: "AUTO_HEIGHT",
                minDynamicHeight: created.minDynamicHeight || 4,
                maxDynamicHeight: created.maxDynamicHeight || 9000,
            });
            forcedAutoHeight = true;
        } else if (spec.widget_type === "TEXT_WIDGET" && spec.fixed_height && created && created.dynamicHeight !== "FIXED") {
            modify.dynamicHeight = "FIXED";
        }
        if (Object.keys(modify).length) {
            store.dispatch({
                type: "BATCH_UPDATE_WIDGET_PROPERTY",
                payload: { widgetId: id, updates: { modify } },
            });
        }
        // A raw widgetName write is not the editor's rename saga, so the widget's OWN props that
        // the blueprint wired to its auto-name keep pointing at it — e.g. LIST_WIDGET_V2's
        // primaryKeys `{{List1.listData.map(...)}}` turns into "List1 is not defined" and the list
        // renders no items. Rewrite `<preName>.` refs on the widget itself to the new name.
        let selfRefsRewritten = 0;
        if (spec.name && preName && preName !== spec.name) {
            const self = store.getState().entities.canvasWidgets[id] || {};
            const esc = preName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
            const selfTest = new RegExp(`\\b${esc}\\.`);
            const selfAll = new RegExp(`\\b${esc}\\.`, "g");
            const patch = {};
            for (const [prop, val] of Object.entries(self)) {
                if (prop !== "widgetName" && typeof val === "string" && selfTest.test(val)) {
                    patch[prop] = val.replace(selfAll, `${spec.name}.`);
                }
            }
            if (Object.keys(patch).length) {
                store.dispatch({ type: "BATCH_UPDATE_WIDGET_PROPERTY", payload: { widgetId: id, updates: { modify: patch } } });
                selfRefsRewritten = Object.keys(patch).length;
            }
        }
        const w = store.getState().entities.canvasWidgets[id];
        if (spec.widget_type === "MODAL_WIDGET" && spec.name && preName && preName !== spec.name) {
            modalsToFix.push({ id, oldName: preName, newName: spec.name });
        }
        // Surface the inner CANVAS_WIDGET id for container/tabs/form/modal so callers can parent
        // children without an extra get_widget round-trip.
        const innerCanvas = w ? Object.values(store.getState().entities.canvasWidgets)
            .find(c => c.parentId === id && c.type === "CANVAS_WIDGET") : null;
        const res = { widgetId: id, widgetName: w?.widgetName, type: w?.type, parent: w?.parentId };
        if (applied) res.applied = applied;
        if (selfRefsRewritten) res.rewroteSelfRefs = selfRefsRewritten;
        if (forcedAutoHeight) res.autoHeight = "forced";
        if (redirectedToInnerCanvas) { res.effectiveParentId = parentId; res.redirectedToInnerCanvas = redirectedToInnerCanvas; }
        if (innerCanvas) res.innerCanvasId = innerCanvas.widgetId;
        if (w) {
            res.box = { leftColumn: w.leftColumn, topRow: w.topRow, rightColumn: w.rightColumn, bottomRow: w.bottomRow };
            // Positioning is raw grid, so a new widget silently lands on top of a sibling.
            // Report which siblings it overlaps instead of leaving it for the screenshot.
            // Modals are hidden popovers whose grid box may cover anything, so they neither
            // overlap nor get overlapped (same rule as check_layout).
            const overlaps = w.type === "MODAL_WIDGET" ? [] : Object.values(store.getState().entities.canvasWidgets)
                .filter(o => o && o.widgetId !== id && o.parentId === w.parentId
                    && o.type !== "CANVAS_WIDGET" && o.type !== "MODAL_WIDGET" && boxesIntersect(res.box, o))
                .map(o => o.widgetName);
            if (overlaps.length) res.overlaps = overlaps;
        }
        out.push(res);
        if (w) added.push(res);
    }

    // Rewrite modal skeleton handlers: the blueprint wires the close (X) and Cancel buttons to
    // closeModal('<auto name>'); after we rename the modal those refs dangle ("'Modal1' is not
    // defined"). Rewrite them to the new name. Blueprint children may land a tick later, so poll
    // briefly for them; the final __persistLayout rebuilds the DSL from the store, so mutating
    // the children via BATCH_UPDATE here is enough to persist.
    const descendantsOf = rootId => {
        const all = store.getState().entities.canvasWidgets || {};
        const acc = []; const stack = [rootId];
        while (stack.length) {
            const pid = stack.pop();
            for (const c of Object.values(all)) if (c.parentId === pid) { acc.push(c); stack.push(c.widgetId); }
        }
        return acc;
    };
    // Both spellings of a modal reference: `closeModal('Modal1')` and, as this Appsmith writes
    // the skeleton buttons, `closeModal(Modal1.name)`.
    const refSrc = m => {
        const n = m.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        return `(closeModal|showModal)\\((?:(['"])${n}\\2|${n}(\\.name))\\)`;
    };
    for (const m of modalsToFix) {
        const src = refSrc(m.oldName);
        // Separate regexes: a plain one for .test() (a /g regex is stateful across test calls),
        // a global one for .replace().
        const reTest = new RegExp(src);
        const reAll = new RegExp(src, "g");
        const start = Date.now();
        let rewritten = 0;
        // Wait until a descendant actually references the old name (skeleton buttons rendered).
        while (Date.now() - start < 1500) {
            const kids = descendantsOf(m.id);
            const hit = kids.some(k => Object.values(k).some(v => typeof v === "string" && reTest.test(v)));
            if (hit) break;
            await new Promise(r => setTimeout(r, 100));
        }
        for (const k of descendantsOf(m.id)) {
            const patch = {};
            for (const [prop, val] of Object.entries(k)) {
                if (typeof val === "string" && reTest.test(val)) {
                    patch[prop] = val.replace(reAll, (_, fn, q, dotName) =>
                        dotName ? `${fn}(${m.newName}.name)` : `${fn}(${q}${m.newName}${q})`);
                }
            }
            if (Object.keys(patch).length) {
                store.dispatch({ type: "BATCH_UPDATE_WIDGET_PROPERTY", payload: { widgetId: k.widgetId, updates: { modify: patch } } });
                rewritten += Object.keys(patch).length;
            }
        }
        const res = out.find(r => r.widgetId === m.id);
        if (res) res.rewroteModalRefs = rewritten;
    }

    // LIST_WIDGET_V2 item template: the item container (isListItemContainer) clips anything that
    // reaches its bottom edge — a child ending on the last row loses its bottom border, and the
    // container's own 1px border makes even a 1-row gap too little. Grow the template container
    // to the lowest child + 2 rows (+3 while it still draws a border). A CARD_WIDGET already draws
    // its own surface, so the item container behind it is made transparent (no fill, border or
    // shadow) instead of showing a box around every card.
    const listFits = {};
    for (const r of added) {
        const all = store.getState().entities.canvasWidgets || {};
        const child = all[r.widgetId];
        const canvas = child && all[child.parentId];
        const item = canvas && all[canvas.parentId];
        if (!item || !item.isListItemContainer) continue;
        const fit = listFits[item.widgetId] || (listFits[item.widgetId] = { item, canvasId: canvas.widgetId, results: [], hasCard: false });
        fit.results.push(r);
        if (child.type === "CARD_WIDGET") fit.hasCard = true;
    }
    for (const fit of Object.values(listFits)) {
        const itemId = fit.item.widgetId;
        const report = {};
        if (fit.hasCard) {
            store.dispatch({
                type: "BATCH_UPDATE_WIDGET_PROPERTY",
                payload: { widgetId: itemId, updates: { modify: {
                    backgroundColor: "transparent", borderWidth: "0", borderColor: "transparent", boxShadow: "none",
                } } },
            });
            report.transparent = true;
            // The LIST_WIDGET_V2 itself draws a frame too (theme shadow + fill; it has no border
            // props), which shows as a box around all the cards — drop it the same way.
            const allNow = store.getState().entities.canvasWidgets || {};
            const mainCanvas = allNow[fit.item.parentId];
            const list = mainCanvas && allNow[mainCanvas.parentId];
            if (list && list.type === "LIST_WIDGET_V2") {
                store.dispatch({
                    type: "BATCH_UPDATE_WIDGET_PROPERTY",
                    payload: { widgetId: list.widgetId, updates: { modify: { boxShadow: "none", backgroundColor: "transparent" } } },
                });
                report.listFrameRemoved = list.widgetName;
            }
        }
        const all = store.getState().entities.canvasWidgets || {};
        const item = all[itemId];
        const lowest = Math.max(0, ...Object.values(all)
            .filter(c => c && c.parentId === fit.canvasId && c.type !== "CANVAS_WIDGET")
            .map(c => c.bottomRow));
        const bordered = parseFloat(item.borderWidth || "0") > 0;
        // 1 row only just clears the edge: the child's bottom border lands exactly on the item's
        // bottom edge (and its shadow is cut). 2 rows leave visible breathing room.
        const needed = lowest + (bordered ? 3 : 2);
        if (item.bottomRow - item.topRow < needed) {
            store.dispatch({
                type: "WIDGET_RESIZE",
                payload: {
                    widgetId: itemId, parentId: item.parentId,
                    leftColumn: item.leftColumn, topRow: item.topRow,
                    rightColumn: item.rightColumn, bottomRow: item.topRow + needed,
                    snapColumnSpace: item.parentColumnSpace || 10,
                    snapRowSpace: item.parentRowSpace || 10,
                },
            });
            report.resizedRows = needed;
        }
        if (Object.keys(report).length) {
            for (const r of fit.results) r.listItemContainer = { widgetId: itemId, name: item.widgetName, ...report };
        }
    }

    if (added.length) {
        // WIDGET_ADD_CHILD does not re-run auto-height, so an AUTO_HEIGHT parent (CARD_WIDGET,
        // CONTAINER_WIDGET, ...) keeps its old height and clips the new child until the page is
        // reloaded. Ask the editor to re-measure (what the property pane's postUpdateAction does),
        // then wait for canvasWidgets to stop changing so the persisted DSL carries the new heights.
        const autoHeightAncestors = r => {
            const all = store.getState().entities.canvasWidgets || {};
            const acc = [];
            let cur = all[r.widgetId] && all[all[r.widgetId].parentId];
            while (cur && cur.widgetId !== "0") {
                if (cur.type !== "CANVAS_WIDGET" && cur.dynamicHeight === "AUTO_HEIGHT") acc.push(cur);
                cur = all[cur.parentId];
            }
            return acc;
        };
        const heightsBefore = {};
        for (const r of added) for (const a of autoHeightAncestors(r)) heightsBefore[a.widgetId] = a.bottomRow - a.topRow;
        store.dispatch({ type: "CHECK_CONTAINERS_FOR_AUTO_HEIGHT", payload: { resettingTabs: false } });
        const settleStart = Date.now();
        let last = store.getState().entities.canvasWidgets;
        let stableSince = Date.now();
        while (Date.now() - settleStart < 2000 && Date.now() - stableSince < 300) {
            await new Promise(r => setTimeout(r, 50));
            const now = store.getState().entities.canvasWidgets;
            if (now !== last) { last = now; stableSince = Date.now(); }
        }
        // The saved height is right, but the open editor keeps drawing the parent's body canvas
        // at its old size until a reload — say so instead of letting a screenshot look clipped.
        for (const r of added) {
            const grown = autoHeightAncestors(r)
                .filter(a => heightsBefore[a.widgetId] != null && heightsBefore[a.widgetId] !== a.bottomRow - a.topRow)
                .map(a => ({ name: a.widgetName, fromRows: heightsBefore[a.widgetId], toRows: a.bottomRow - a.topRow }));
            if (grown.length) {
                r.autoHeightResized = grown;
                r.note = "auto-height parent resized and saved; call refresh_page before screenshot — the open editor redraws it only on reload";
            }
        }
        const p = await __persistLayout({});
        for (const r of added) {
            if (p.persisted) r.persisted = true;
            else r.error = p.error || ("save failed: HTTP " + p.status);
        }
    }
    return out;
})()
