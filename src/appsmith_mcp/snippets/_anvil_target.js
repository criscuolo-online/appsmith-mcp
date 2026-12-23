// Shared Anvil drop-target helper. Raw JS *expression* (a function) injected into a snippet's
// outer scope via run_snippet(js_helpers={"__anvilTarget": ...}); call
// `__anvilTarget(canvasWidgets, spec)`. Pure: it reads the widget map and returns what to
// dispatch, it never touches the store.
//
// spec: { parent_id?, after?, before?, detach?, widget_type? }. Ids or widget names.
// Returns { highlight, draggedOn, effectiveParentId } for ANVIL_ADD_NEW_WIDGET, or { error }.
//
// The rules follow the editor's own (layoutSystems/anvil/integrations/sagas/
// anvilWidgetAdditionSagas and anvilDraggingSagas/helpers.ts, getMainCanvasLastRowHighlight):
//   - no target            -> the page ("0"), a new last row (the saga wraps the widget in a new
//                             Section + Zone);
//   - Section              -> a new zone at the end (a section holds at most 4 zones);
//   - Zone                 -> that zone, a new last row;
//   - modal / sheet        -> its own layout, a new last row (a new Section + Zone inside it);
//   - Card / Tabs / List…  -> their layout when it is a drop target, else the first child that
//                             is one (a Card's content goes in the Zone it holds);
//   - after / before X     -> next to X in X's flow: a row-wrapped widget gets a new row right
//                             below / above X's row, a zone gets the slot after / before it.
//   - anything else        -> { error: "<name> is not a drop target" }.
(widgets, spec) => {
    const all = widgets || {};
    const s = spec || {};
    const MAX_ZONES = 4;
    const find = ref => {
        if (ref === undefined || ref === null || ref === "") return null;
        if (all[ref]) return all[ref];
        return Object.values(all).find(w => w && w.widgetName === ref) || null;
    };
    const nameOf = w => (w && (w.widgetName || w.widgetId)) || "?";
    const rootLayout = w => (Array.isArray(w && w.layout) && w.layout[0]) || null;
    const isPage = w => w.widgetId === "0";
    // How the saga treats a drop on this widget's own layout.
    const draggedOnFor = w => {
        if (isPage(w) || w.detachFromLayout) return "MAIN_CANVAS";
        if (w.type === "SECTION_WIDGET") return "SECTION";
        return "ZONE";
    };
    const highlight = (canvasId, layoutOrder, rowIndex) => ({
        canvasId,
        layoutId: layoutOrder[layoutOrder.length - 1],
        layoutOrder,
        rowIndex,
        alignment: "start",
        posX: 0, posY: 0, width: 0, height: 0,
        isVertical: false,
        dropZone: {},
        edgeDetails: { top: false, bottom: false, left: false, right: false },
    });
    const zoneLimit = (section, layout) => {
        const max = layout.maxChildLimit || MAX_ZONES;
        return (layout.layout || []).length >= max
            ? { error: `${nameOf(section)} already has ${max} zones, the most a section can hold; add to one of its zones or to a new section` }
            : null;
    };
    // The widget whose own layout receives the drop: the widget itself, or (Card and the like,
    // whose layout is not a drop target) the first descendant that is one.
    const dropTargetOf = (w, depth = 0) => {
        const top = rootLayout(w);
        if (top && (top.isDropTarget || isPage(w) || w.detachFromLayout)) return w;
        if (depth > 4) return null;
        for (const cid of w.children || []) {
            const c = all[cid];
            const hit = c && dropTargetOf(c, depth + 1);
            if (hit) return hit;
        }
        return null;
    };
    const checkType = (target, draggedOn) => {
        if (s.widget_type === "SECTION_WIDGET" && draggedOn !== "MAIN_CANVAS") {
            return { error: "a SECTION_WIDGET goes on the page or in a modal, not in " + nameOf(target) };
        }
        if (s.widget_type === "ZONE_WIDGET" && draggedOn === "ZONE") {
            return { error: "a ZONE_WIDGET goes in a section or on the page, not in " + nameOf(target) };
        }
        return null;
    };
    // Depth-first search for the layout that lists `widgetId`. Returns the layoutId path to it,
    // the layout itself, and the widget's index there.
    const locate = (layouts, widgetId, trail = []) => {
        for (const l of layouts || []) {
            if (!l || !Array.isArray(l.layout)) continue;
            const path = [...trail, l.layoutId];
            const index = l.layout.findIndex(e => e && e.widgetId === widgetId && !e.layoutId);
            if (index >= 0) return { path, layout: l, index };
            const hit = locate(l.layout.filter(e => e && e.layoutId), widgetId, path);
            if (hit) return hit;
        }
        return null;
    };
    const getLayout = (layouts, path) => {
        let level = layouts, node = null;
        for (const id of path) {
            node = (level || []).find(l => l && l.layoutId === id) || null;
            if (!node) return null;
            level = node.layout;
        }
        return node;
    };

    if (s.after && s.before) return { error: "pass after or before, not both" };

    if (s.detach) {
        if ((s.parent_id && s.parent_id !== "0") || s.after || s.before) {
            return { error: `${s.widget_type || "this widget"} is detached from the layout (a modal or sheet); it is always added to the page, so omit parent_id/after/before` };
        }
        const page = all["0"];
        const top = page && rootLayout(page);
        if (!top) return { error: "the page has no responsive layout" };
        return { highlight: highlight("0", [top.layoutId], (top.layout || []).length), draggedOn: "MAIN_CANVAS", effectiveParentId: "0" };
    }

    const siblingRef = s.after || s.before;
    if (siblingRef) {
        const sib = find(siblingRef);
        if (!sib) return { error: `widget ${siblingRef} not found` };
        if (sib.detachFromLayout) return { error: `${nameOf(sib)} is detached from the layout; nothing can be placed next to it` };
        const parent = all[sib.parentId];
        if (!parent) return { error: `${nameOf(sib)} has no parent` };
        const requested = find(s.parent_id);
        if (s.parent_id && (!requested || requested.widgetId !== parent.widgetId)) {
            return { error: `${nameOf(sib)} is not a child of ${s.parent_id}` };
        }
        const hit = locate(parent.layout, sib.widgetId);
        if (!hit) return { error: `${nameOf(sib)} is not in ${nameOf(parent)}'s layout` };
        let path = hit.path, index = hit.index;
        // A widget wrapped in its own row (WIDGET_ROW / ALIGNED_WIDGET_ROW): place the new widget
        // in a new row next to that row, in the layout that holds the rows.
        if (hit.layout.insertChild && path.length > 1) {
            const holder = getLayout(parent.layout, path.slice(0, -1));
            const rowIndex = holder ? holder.layout.findIndex(e => e && e.layoutId === hit.layout.layoutId) : -1;
            if (holder && rowIndex >= 0) { path = path.slice(0, -1); index = rowIndex; }
        }
        // The flow X sits in must accept drops. A Card's inner zone sits in the Card's
        // WIDGET_COLUMN (isDropTarget: false): a widget dropped there is saved but never
        // rendered, so refuse and say what to pass instead.
        const flow = getLayout(parent.layout, path);
        if (!flow || flow.isDropTarget !== true) {
            return { error: `${nameOf(sib)} sits in ${nameOf(parent)}'s layout, which is not a drop target; `
                + `pass parent_id=${nameOf(parent)} (or parent_id=${nameOf(sib)}) to add inside it, `
                + `or after=${nameOf(parent)} to add next to ${nameOf(parent)}` };
        }
        const draggedOn = draggedOnFor(parent);
        if (draggedOn === "SECTION") {
            const full = zoneLimit(parent, rootLayout(parent));
            if (full) return full;
        }
        const bad = checkType(parent, draggedOn);
        if (bad) return bad;
        return {
            highlight: highlight(parent.widgetId, path, s.after ? index + 1 : index),
            draggedOn,
            effectiveParentId: parent.widgetId,
        };
    }

    const requested = s.parent_id ? find(s.parent_id) : all["0"];
    if (!requested) return { error: `widget ${s.parent_id || "0"} not found` };
    const target = dropTargetOf(requested);
    if (!target) return { error: `${nameOf(requested)} is not a drop target` };
    const top = rootLayout(target);
    const draggedOn = draggedOnFor(target);
    if (draggedOn === "SECTION") {
        const full = zoneLimit(target, top);
        if (full) return full;
    }
    const bad = checkType(target, draggedOn);
    if (bad) return bad;
    return {
        highlight: highlight(target.widgetId, [top.layoutId], (top.layout || []).length),
        draggedOn,
        effectiveParentId: target.widgetId,
    };
}
