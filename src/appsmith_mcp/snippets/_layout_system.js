// Shared layout-system helper. Raw JS *expression* (a function) injected into a snippet's outer
// scope via run_snippet(js_helpers={"__layoutSystem": ...}); call `__layoutSystem()`.
// Returns the app's positioning type: "FIXED" (default) | "AUTO" | "ANVIL".
() => {
    const t = window.__store.getState().ui?.applications?.currentApplication
        ?.applicationDetail?.appPositioning?.type;
    return t === "ANVIL" || t === "AUTO" ? t : "FIXED";
}
