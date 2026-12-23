// Shared helper: which app the address bar's editor URL names, and whether the store holds it.
// Raw JS *expression* (a function) injected via run_snippet(js_helpers={"__editorApp": ...});
// call `__editorApp()`. Pure read of `location` and the store.
//
// Returns { editorUrl: false, url } off an app editor URL (dashboard, viewer, package editor),
// else { editorUrl: true, url, urlApp, urlPageId, loaded, matches, appId, appSlug }:
//   - urlApp:    what the URL names, for messages: the app id (/applications/<id>/pages/<page>/edit),
//                the app slug (/app/<slug>/<page-slug>-<pageId>/edit), or "<customSlug>-<pageId>"
//                (/app/<customSlug>-<pageId>/edit);
//   - urlPageId: the (base) page id the URL ends with;
//   - loaded:    the store has a current application and the editor is initialised;
//   - matches:   loaded, the store's page list belongs to that application and holds the URL's
//                page (by pageId or basePageId), and, on the legacy form, the app id agrees.
// The page id is what identifies the app: the URL slug is regenerated on rename while the
// store's currentApplication.slug stays old, and customSlug is a PAGE field, never the app's.
// After create_app or deleting the open app the URL can move on while the store still holds
// the old app (and its page list), or none: `matches` is then false.
() => {
    let url = "", path = "";
    try { url = String(window.location.href); path = new URL(url).pathname; } catch (e) { return { editorUrl: false, url }; }
    const dec = x => { try { return decodeURIComponent(x); } catch (e) { return x; } };
    const tailId = seg => { const i = seg.lastIndexOf("-"); return i < 0 ? seg : seg.slice(i + 1); };
    let m, want = null;
    if ((m = path.match(/^\/applications\/([^/]+)\/pages\/([^/]+)\/edit(?:\/|$)/))) {
        want = { id: dec(m[1]), label: dec(m[1]), page: dec(m[2]) };
    } else if ((m = path.match(/^\/app\/([^/]+)\/([^/]+)\/edit(?:\/|$)/))) {
        want = { label: dec(m[1]), page: tailId(dec(m[2])) };
    } else if ((m = path.match(/^\/app\/([^/]+)\/edit(?:\/|$)/))) {
        want = { label: dec(m[1]), page: tailId(dec(m[1])) };
    }
    if (!want) return { editorUrl: false, url };
    const s = window.__store.getState();
    const app = s.ui?.applications?.currentApplication;
    const loaded = !!(app && app.id) && s.ui?.editor?.initialized !== false;
    let matches = false;
    if (loaded) {
        const isApp = id => !!id && (id === app.id || id === app.baseId);
        const list = s.entities?.pageList || {};
        const ownerOk = !list.applicationId || isApp(list.applicationId);
        const pageOk = (list.pages || []).some(p => p && (p.pageId === want.page || p.basePageId === want.page));
        const idOk = want.id === undefined || isApp(want.id);
        matches = ownerOk && pageOk && idOk;
    }
    return {
        editorUrl: true, url,
        urlApp: want.label, urlPageId: want.page,
        loaded, matches,
        appId: loaded ? app.id : null,
        appSlug: loaded ? (app.slug ?? null) : null,
    };
}
