(async () => {
    const store = window.__store;
    const payload = {
        applicationName: APP_NAME,
        workspaceId: WORKSPACE_ID,
        icon: ICON,
        color: COLOR,
    };
    const out = { dispatched: true, workspaceId: WORKSPACE_ID, name: APP_NAME };

    // Fixed layout: unchanged behaviour, dispatch and return at once.
    if (!LAYOUT_SYSTEM_TYPE) {
        store.dispatch({ type: "CREATE_APPLICATION_INIT", payload });
        return out;
    }

    // Responsive: the caller needs to know which app was created and its layout system.
    // Refuse a name that is already taken in the workspace: the saga rejects it, and a match
    // by name could then confirm the wrong app.
    try {
        const r = await fetch(`/api/v1/applications/home?workspaceId=${encodeURIComponent(WORKSPACE_ID)}`,
            { credentials: "include", headers: { "Accept": "application/json" } });
        const j = await r.json();
        if ((j.data || []).some(a => a && a.name === APP_NAME)) {
            return { dispatched: false, workspaceId: WORKSPACE_ID, name: APP_NAME, nameTaken: true };
        }
    } catch (e) { /* the saga still checks the names it knows */ }

    const apps = () => store.getState().ui.applications || {};
    const before = new Set((apps().applicationList || []).map(a => a && a.id));
    const errorBefore = apps().createApplicationError;
    // createApplicationSaga forwards `layoutSystemType` to the create API (as `positioningType`).
    payload.layoutSystemType = LAYOUT_SYSTEM_TYPE;
    store.dispatch({ type: "CREATE_APPLICATION_INIT", payload });

    // CREATE_APPLICATION_SUCCESS appends the API's created app to `applicationList`: that entry,
    // new since the dispatch, is the app this call created. Its layout comes from the entry, or
    // from the editor once it opens that same id.
    // Then the editor must hold that app (URL and store agree, __editorApp): until it does, the
    // next tool would read the layout of whatever the store still holds. Waited for up to
    // EDITOR_WAIT_MS more; if it does not, `editorUrl` lets the caller open the app itself.
    const positioningOf = a => ((a && a.applicationDetail) || {}).appPositioning?.type;
    const onCreated = () => { const e = __editorApp(); return !!(created && e.matches && e.appId === created.id); };
    const deadline = Date.now() + CONFIRM_TIMEOUT_MS;
    let created = null, positioning = null, editorDeadline = null;
    while (Date.now() < deadline) {
        const s = apps();
        if (!created) {
            created = (s.applicationList || []).find(a => a && a.id && !before.has(a.id) && a.name === APP_NAME) || null;
            if (!created && s.createApplicationError && s.createApplicationError !== errorBefore) {
                return { ...out, confirmed: false, createError: String(s.createApplicationError) };
            }
        }
        if (created && !positioning) {
            const current = s.currentApplication;
            positioning = positioningOf(created) || (current && current.id === created.id ? positioningOf(current) : null);
            if (positioning) editorDeadline = Date.now() + EDITOR_WAIT_MS;
        }
        if (positioning && (onCreated() || Date.now() >= editorDeadline)) break;
        await new Promise(r => setTimeout(r, 250));
    }
    if (!created) return { ...out, confirmed: false };
    const editorLoaded = onCreated();
    let editorUrl = null;
    if (!editorLoaded) {
        // The created entry usually carries slug + pages; otherwise ask the workspace's app list.
        let a = created;
        if (!(a.slug && (a.pages || []).length)) {
            try {
                const r = await fetch(`/api/v1/applications/home?workspaceId=${encodeURIComponent(WORKSPACE_ID)}`,
                    { credentials: "include", headers: { "Accept": "application/json" } });
                const j = await r.json();
                a = (Array.isArray(j.data) ? j.data : []).find(x => x && x.id === created.id) || a;
            } catch (e) { /* no URL then */ }
        }
        const p = (a.pages || []).find(x => x && x.isDefault) || (a.pages || [])[0];
        const pid = p && (p.baseId || p.id);
        if (a.slug && pid) editorUrl = `${new URL(window.location.href).origin}/app/${a.slug}/${p.slug || "page1"}-${pid}/edit`;
    }
    return {
        ...out,
        confirmed: !!positioning,
        appId: created.id,
        layoutSystem: positioning === "ANVIL" || positioning === "AUTO" ? positioning : positioning ? "FIXED" : null,
        editorLoaded,
        editorUrl,
    };
})()
