// A query / JS object by id, or by name on the OPEN page: the store holds every page's, and pages
// can repeat a name. Needs `store`. Returns { config } or { elsewhere: [pageId, ...] }.
const findEntity = (list, ref) => {
    const s = store.getState();
    const page = s.ui.editor?.currentModuleId ? null : s.entities.pageList?.currentPageId;
    const configs = (list || []).map(x => x && x.config).filter(Boolean);
    const byId = configs.find(c => c.id === ref);
    if (byId) return { config: byId };
    const named = configs.filter(c => c.name === ref);
    const here = named.find(c => !page || !c.pageId || c.pageId === page);
    return here ? { config: here } : { elsewhere: named.map(c => c.pageId) };
};
const notHere = (what, ref, found) => found.elsewhere.length
    ? `${what} ${ref} is not on the open page, only on ${found.elsewhere.join(", ")} — switch_page there first`
    : `${what} ${ref} not found`;
