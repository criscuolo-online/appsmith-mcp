const store = window.__store;
const st = () => store.getState();
const cw = () => st().entities.canvasWidgets || {};
const sleep = ms => new Promise(r => setTimeout(r, ms));
const waitFor = async (pred, ms) => {
    const end = Date.now() + ms;
    for (;;) {
        const v = pred();
        if (v || Date.now() >= end) return v;
        await sleep(50);
    }
};
// The node with widgetId `id` in a DSL tree (the server's copy of the page).
const findNode = (node, id) => (!node ? null : node.widgetId === id ? node
    : (node.children || []).map(c => findNode(c, id)).find(Boolean) || null);
// The layout entry that lists `widgetId` inside `layouts`: its layoutId.
const containingLayoutId = (layouts, widgetId) => {
    for (const l of layouts || []) {
        if (!l || !Array.isArray(l.layout)) continue;
        if (l.layout.some(e => e && !e.layoutId && e.widgetId === widgetId)) return l.layoutId;
        const hit = containingLayoutId(l.layout.filter(e => e && e.layoutId), widgetId);
        if (hit) return hit;
    }
    return null;
};
