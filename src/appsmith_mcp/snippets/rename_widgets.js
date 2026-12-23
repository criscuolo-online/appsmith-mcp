(async () => {
    const store = window.__store;
    const cw = () => store.getState().entities.canvasWidgets || {};
    const nameOf = id => (cw()[id] || {}).widgetName;
    // Every entity shares one namespace: widgets, and the open page's queries and JS objects.
    const taken = (name, exceptId) => {
        const s = store.getState();
        const page = s.ui.editor?.currentModuleId ? null : s.entities.pageList?.currentPageId;
        const here = e => e && e.config && e.config.name === name && (!page || !e.config.pageId || e.config.pageId === page);
        return Object.values(cw()).some(w => w && w.widgetId !== exceptId && w.widgetName === name)
            || (s.entities.actions || []).some(here) || (s.entities.jsActions || []).some(here);
    };
    const out = [];
    for (const u of UPDATES) {
        const r = { widgetId: u.widget_id, requestedName: u.new_name };
        out.push(r);
        const oldName = nameOf(u.widget_id);
        if (oldName === undefined) { r.error = "not found"; continue; }
        if (oldName === u.new_name) { r.appliedName = oldName; r.unchanged = true; continue; }
        if (taken(u.new_name, u.widget_id)) { r.error = `${u.new_name} is already used by another widget, query or JS object`; continue; }
        const twins = Object.values(cw()).filter(w => w && w.widgetId !== u.widget_id && w.widgetName === oldName);
        if (twins.length) {
            // The rename endpoint works by name, so it would rename the twins too. Write this
            // widget's own name instead; nobody can tell which twin a reference meant.
            store.dispatch({ type: "BATCH_UPDATE_WIDGET_PROPERTY",
                payload: { widgetId: u.widget_id, updates: { modify: { widgetName: u.new_name } } } });
            r.warning = `${twins.map(w => w.widgetId).join(", ")} also had the name ${oldName}: only this widget was renamed and references to ${oldName} were left as they are`;
        } else {
            // UPDATE_WIDGET_NAME_INIT validates the name, rewrites the references and saves on the
            // server. Its saga is takeLatest (a second dispatch cancels the first), so one at a time.
            store.dispatch({ type: "UPDATE_WIDGET_NAME_INIT", payload: { id: u.widget_id, newName: u.new_name } });
            for (const end = Date.now() + WAIT_MS; Date.now() < end && nameOf(u.widget_id) !== u.new_name;) {
                await new Promise(res => setTimeout(res, 50));
            }
        }
        r.appliedName = nameOf(u.widget_id) ?? null;
        if (r.appliedName !== u.new_name) r.error = "rename not applied: the name may be a reserved word or invalid (see get_logs)";
    }
    const renamed = out.filter(r => !r.error && !r.unchanged);
    if (renamed.length) {
        const p = await __persistLayout({});
        for (const r of renamed) {
            if (p.persisted) r.persisted = true;
            else r.error = p.error || ("save failed: HTTP " + p.status);
        }
    }
    return out;
})()
