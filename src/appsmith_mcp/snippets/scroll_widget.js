(() => {
    // Scroll a widget into view (through Appsmith's internal scroll containers too) and return its
    // viewport rect, so capture_screenshot can bring an off-screen widget on-screen and/or clip to
    // just it. devicePixelRatio is returned so the caller can scale the clip box if needed.
    // WIDGET_ID is a widget id or, failing that, a unique widget name. A fixed-layout widget is
    // `.appsmith_widget_<id>`; on a responsive (Anvil) page it is `#anvil_widget_<id>`.
    const cw = window.__store?.getState().entities.canvasWidgets || {};
    const named = Object.values(cw).filter(x => x && x.widgetName === WIDGET_ID);
    const id = cw[WIDGET_ID] ? WIDGET_ID : (named.length === 1 ? named[0].widgetId : WIDGET_ID);
    const el = document.querySelector(`.appsmith_widget_${id}`) || document.getElementById(`anvil_widget_${id}`)
        || document.getElementById(id);
    if (!el) return { error: `widget ${WIDGET_ID} not found in DOM (is it on the current page and not inside a closed modal/inactive tab?)` };
    el.scrollIntoView({ block: "center", inline: "center" });
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height, dpr: window.devicePixelRatio || 1 };
})()
