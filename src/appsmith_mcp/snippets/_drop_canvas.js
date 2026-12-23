// The canvas a child of `requested` must really be parented to. A MODAL/CONTAINER/TABS/FORM/LIST/
// STATBOX widget wraps an inner CANVAS_WIDGET; a child put on the wrapper itself never renders.
// For a TABS_WIDGET this is the canvas of the first tab shown: pass a tab's canvas id for another.
// In a UI module the page root "0" only holds the module container, whose canvas is the real root.
const dropCanvas = (cw, requested) => {
    let id = requested;
    if (id === "0") {
        const container = Object.values(cw).find(w => w && w.type === "MODULE_CONTAINER_WIDGET" && w.parentId === "0");
        if (container) id = container.widgetId;
    }
    if (!cw[id] || cw[id].type === "CANVAS_WIDGET") return id;
    const firstTab = Object.values(cw[id].tabsObj || {}).sort((a, b) => a.index - b.index)[0];
    if (firstTab && cw[firstTab.widgetId]) return firstTab.widgetId;
    const inner = Object.values(cw).find(c => c && c.parentId === id && c.type === "CANVAS_WIDGET");
    return inner ? inner.widgetId : id;
};
