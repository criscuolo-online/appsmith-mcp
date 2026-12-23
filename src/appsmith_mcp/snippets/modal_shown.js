(async () => {
    // Is the modal WIDGET_ID, just opened with SHOW_MODAL, actually on screen? A WDS modal fades
    // in on the next animation frame, and a minimized or hidden window runs none, so it can stay
    // fully transparent; a capture then shows the page alone. Returns the modal node's effective
    // opacity (its own times its ancestors') once it is shown, or after WAIT_MS. A classic modal
    // node may not match the selectors: `found: false` then, and the caller just captures.
    const sel = `.appsmith_widget_${WIDGET_ID}, [id^="layout_${WIDGET_ID}_"], #anvil_widget_${WIDGET_ID}`;
    const opacityOf = el => {
        let o = 1;
        for (let p = el; p && p.nodeType !== 9; p = p.parentElement) {
            const cs = typeof getComputedStyle === "function" ? getComputedStyle(p) : null;
            const v = cs ? Number(cs.opacity) : 1;
            o *= Number.isFinite(v) ? v : 1;
        }
        return o;
    };
    const visibility = document.visibilityState || "visible";
    // No frame will ever run in a hidden window: do not wait for a fade-in that cannot start.
    const limit = visibility === "hidden" ? 300 : WAIT_MS;
    const t0 = Date.now();
    let el = null, opacity = 0;
    for (;;) {
        el = document.querySelector(sel);
        if (el) { opacity = opacityOf(el); if (opacity > 0.9) break; }
        if (Date.now() - t0 >= limit) break;
        await new Promise(r => setTimeout(r, 100));
    }
    return { found: !!el, opacity, visibility };
})()
