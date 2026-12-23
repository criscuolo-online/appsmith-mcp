// Wait for the page to finish loading. Needs `store`. Just after a reload the page shows a grey
// skeleton: measuring or capturing it would take the loading state for the result. Settled = the
// artboard is up, no query is in flight and no skeleton is left. Bounded (6 s): a stuck query
// still returns, by name, so the caller knows to wait rather than to "fix" the page.
const pendingQueries = () => (store.getState().entities.actions || [])
    .filter(a => a && a.isLoading).map(a => a.config && a.config.name).filter(Boolean);
const settlePage = async () => {
    const loaded = () => document.querySelector(".t--canvas-artboard, [data-testid='t--canvas-artboard']")
        && !pendingQueries().length
        && !document.querySelectorAll(".bp3-skeleton, .t--widget-skeleton, [class*='skeleton']").length;
    for (let i = 0; i < 24; i++) {
        if (loaded()) return true;
        await new Promise(r => setTimeout(r, 250));
    }
    return false;
};
