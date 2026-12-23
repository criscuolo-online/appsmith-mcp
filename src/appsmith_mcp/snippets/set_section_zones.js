(async () => {
    // set_section_zones on a responsive (Anvil) page. Constants: SECTION_ID (id or name), WIDTHS
    // (1-4 ints summing to 12, checked in Python), CONFIRM_MS, SAVE_IDLE_MS. Helper:
    // __anvilConfirm.
    //
    // Two editor actions, as the section's property pane uses them:
    //   1. ANVIL_SECTION_ZONES_UPDATE {sectionWidgetId, zoneCount} (sectionSagas.ts), only when
    //      the count changes. More zones are appended empty. Fewer zones MERGE the last zones
    //      into the one before them (mergeLastZonesOfSection): their widgets move, nothing is
    //      deleted but the zones themselves.
    //   2. ANVIL_SPACE_DISTRIBUTION_UPDATE {sectionLayoutId, zonesDistributed: {zoneId: cols}}
    //      (anvilSpaceDistributionSagas.ts), which sets each zone's flexGrow and the section's
    //      spaceDistributed.
    // Both sagas save the page by themselves; persistence is confirmed by re-reading the page.
    /*@include _anvil_common*/
    const pageId = st().entities.pageList?.currentPageId;
    const rendered = st().ui.editor?.currentPageId;
    if (rendered && pageId && rendered !== pageId) {
        return { error: `page context inconsistent: canvas renders ${rendered} but selected page is ${pageId} — call switch_page(${pageId}) first` };
    }
    const find = ref => cw()[ref] || Object.values(cw()).find(w => w && w.widgetName === ref) || null;
    const sec0 = find(SECTION_ID);
    if (!sec0) return { error: `widget ${SECTION_ID} not found` };
    if (sec0.type !== "SECTION_WIDGET") {
        return { error: `${sec0.widgetName} is a ${sec0.type}, not a SECTION_WIDGET; pass the section that holds the zones` };
    }
    const sid = sec0.widgetId;
    const n = WIDTHS.length;
    const zoneOrder = () => {
        const top = ((cw()[sid] || {}).layout || [])[0];
        return ((top && top.layout) || []).filter(e => e && !e.layoutId).map(e => e.widgetId);
    };
    const res = { sectionId: sid, sectionName: sec0.widgetName };
    const before = zoneOrder();
    const beforeIds = new Set(Object.keys(cw()));

    if (before.length !== n || cw()[sid].zoneCount !== n) {
        if (before.length > n) {
            // mergeLastZonesOfSection folds the last zone into the one before, repeatedly: every
            // removed zone's widgets end up in zone n.
            const into = before[n - 1];
            res.mergedZones = before.slice(n).map(z => ({
                zoneId: z,
                zoneName: cw()[z]?.widgetName,
                into,
                movedWidgets: (cw()[z]?.children || []).map(c => cw()[c]?.widgetName || c),
            }));
        }
        const ref = cw();
        store.dispatch({ type: "ANVIL_SECTION_ZONES_UPDATE", payload: { sectionWidgetId: sid, zoneCount: n } });
        const ok = await waitFor(() => cw() !== ref && zoneOrder().length === n && cw()[sid]?.zoneCount === n, 8000);
        if (!ok) {
            delete res.mergedZones;
            return { ...res, persisted: false, error: `the editor did not change ${sec0.widgetName} to ${n} zone(s); see get_logs` };
        }
        const added = zoneOrder().filter(z => !beforeIds.has(z));
        if (added.length) res.addedZones = added.map(z => ({ zoneId: z, zoneName: cw()[z]?.widgetName }));
        // New zones can come out with a name already in use (the editor names a batch against
        // the names that existed before it). They are brand new, so rename them by id.
        const renamed = [];
        for (const z of added) {
            const w = cw()[z];
            const others = new Set();
            for (const x of Object.values(cw())) if (x && x.widgetId !== z && x.widgetName) others.add(x.widgetName);
            for (const a of st().entities.actions || []) if (a?.config?.name) others.add(a.config.name);
            for (const j of st().entities.jsActions || []) if (j?.config?.name) others.add(j.config.name);
            if (!w || !others.has(w.widgetName)) continue;
            let to = null;
            for (let k = 1; !to; k++) if (!others.has("Zone" + k)) to = "Zone" + k;
            store.dispatch({ type: "BATCH_UPDATE_WIDGET_PROPERTY", payload: { widgetId: z, updates: { modify: { widgetName: to } } } });
            renamed.push({ widgetId: z, from: w.widgetName, to });
        }
        if (renamed.length) {
            res.renamedDuplicates = renamed;
            for (const a of res.addedZones) a.zoneName = cw()[a.zoneId]?.widgetName;
        }
    }

    const order = zoneOrder();
    const zonesDistributed = {};
    order.forEach((z, i) => { zonesDistributed[z] = WIDTHS[i]; });
    const sectionLayoutId = cw()[sid].layout[0].layoutId;
    const ref = cw();
    const spread = () => order.every((z, i) => cw()[z]?.flexGrow === WIDTHS[i]
        && (cw()[sid]?.spaceDistributed || {})[z] === WIDTHS[i]);
    // Already at these widths (e.g. the even split after a zone-count change): the editor
    // would write nothing, so there is no state change to wait for.
    let ok = spread();
    if (!ok) {
        store.dispatch({ type: "ANVIL_SPACE_DISTRIBUTION_UPDATE", payload: { sectionLayoutId, zonesDistributed } });
        ok = await waitFor(() => cw() !== ref && spread(), 8000);
    }
    res.zones = order.map(z => ({
        zoneId: z,
        zoneName: cw()[z]?.widgetName,
        width: cw()[z]?.flexGrow ?? (cw()[sid]?.spaceDistributed || {})[z] ?? null,
    }));
    if (!ok) return { ...res, persisted: false, error: "the editor did not apply the zone widths; see get_logs" };

    const expectNames = Object.fromEntries(order.map(z => [z, cw()[z]?.widgetName]));
    // Widgets of merged zones must sit inside the zone they were merged into.
    const kept = (res.mergedZones || []).length ? { zone: res.mergedZones[0].into, ids: cw()[res.mergedZones[0].into]?.children || [] } : null;
    const check = dsl => {
        if (kept && !kept.ids.every(id => findNode(findNode(dsl, kept.zone), id))) return false;
        const s = findNode(dsl, sid);
        if (!s || s.zoneCount !== n) return false;
        const listed = (((s.layout || [])[0] || {}).layout || []).filter(e => e && !e.layoutId).map(e => e.widgetId);
        if (JSON.stringify(listed) !== JSON.stringify(order)) return false;
        return order.every((z, i) => {
            const zn = findNode(s, z);
            return zn && zn.flexGrow === WIDTHS[i] && (s.spaceDistributed || {})[z] === WIDTHS[i]
                && zn.widgetName === expectNames[z];
        });
    };
    const { confirmed, fetchError } = await __anvilConfirm(pageId, [check], { saveIdleMs: SAVE_IDLE_MS, confirmMs: CONFIRM_MS });
    res.persisted = confirmed[0];
    if (!res.persisted) {
        res.error = "save not confirmed: the server's copy of the page does not show these zones and widths"
            + (fetchError ? ` (re-reading the page failed: ${fetchError})` : "")
            + "; check get_logs, then refresh_page and re-read before retrying";
    }
    return res;
})()
