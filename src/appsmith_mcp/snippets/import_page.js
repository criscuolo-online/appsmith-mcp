(async () => {
    const store = window.__store;
    const s = store.getState();
    const appId = s.ui.applications?.currentApplication?.id;
    const pid = PAGE_ID || s.entities.pageList.currentPageId;
    if (!appId || !pid) return { error: "no application/page open" };

    // The layoutId belongs to the page being written, not to whatever page is open.
    const pageUrl = `/api/v1/pages/${pid}?applicationId=${appId}`;
    const meta = await fetch(pageUrl, {
        credentials: "include", headers: { Accept: "application/json" },
    }).then(r => r.json());
    const layoutId = meta.data?.layouts?.[0]?.id;
    if (!layoutId) return { error: "could not resolve the layout id for page " + pid };

    const sleep = ms => new Promise(r => setTimeout(r, ms));
    // An editor save still pending from the previous write (its save is debounced ~500ms) can
    // land after the PUT and put the old tree back (seen live right after delete_widgets). Wait
    // until the editor has been quiet for a second, at most 8 s.
    const saving = () => {
        const ls = store.getState().ui?.editor?.loadingStates || {};
        return !!(ls.saving || ls.savingEntity);
    };
    for (let quietSince = Date.now(), t0 = Date.now(); Date.now() - t0 < 8000;) {
        if (saving()) quietSince = Date.now();
        else if (Date.now() - quietSince >= 1000) break;
        await sleep(100);
    }

    const ids = n => {
        const acc = [];
        (function walk(w) { if (!w) return; acc.push(w.widgetId); (w.children || []).forEach(walk); })(n);
        return acc.sort().join(",");
    };
    const want = ids(DSL);
    const put = async () => {
        const r = await fetch(`/api/v1/layouts/${layoutId}/pages/${pid}?applicationId=${appId}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            credentials: "include",
            body: JSON.stringify({ dsl: DSL }),
        });
        if (r.status < 200 || r.status >= 300) {
            let detail = null;
            try { detail = (await r.text()).slice(0, 300); } catch (e) {}
            return { error: `HTTP ${r.status}`, detail };
        }
        return null;
    };
    // Read the page back after a moment: the server must hold exactly the imported widgets.
    const sticks = async () => {
        await sleep(1500);
        const back = await fetch(pageUrl, { credentials: "include", headers: { Accept: "application/json" } })
            .then(r => r.json()).catch(() => null);
        return ids(back?.data?.layouts?.[0]?.dsl) === want;
    };

    let failed = await put();
    if (failed) return failed;
    let verified = await sticks(), rewrites = 0;
    if (!verified) {
        rewrites = 1;
        failed = await put();
        if (failed) return failed;
        verified = await sticks();
    }
    const count = want.split(",").length;
    const res = { restored: true, pageId: pid, layoutId, widgetCount: count, verified, rewrites,
                  note: "reload the page (refresh_page) to rebuild the editor from the restored DSL" };
    if (!verified) {
        res.error = "the server's copy of the page was overwritten after the import, twice (an "
            + "editor save of the old tree): it does not hold the snapshot. Open another page, "
            + "import into this one with page_id, then switch back.";
    }
    return res;
})()
