// A query that starts a workflow or resumes a waiting run (workflow plugin; request types as in
// defaults.WORKFLOW_QUERY_REQUEST_TYPES) runs only when called, so that each run goes through
// execute_queries and its read-only check: a Run behaviour other than MANUAL is refused for it.
const workflowAutoRunRefusal = (cfg, behaviour) => {
    if (!cfg || !behaviour || String(behaviour).toUpperCase() === "MANUAL") return null;
    const plugins = window.__store.getState().entities?.plugins?.list || [];
    const pkg = cfg.pluginPackageName || (plugins.find(p => p.id === cfg.pluginId) || {}).packageName;
    if (String(pkg || "").toLowerCase() !== "workflow-plugin") return null;
    const kind = cfg.actionConfiguration?.formData?.requestType?.data;
    if (kind === "GET_REQUESTS" || kind === "GET_APPROVAL_REQUESTS") return null;  // reads only
    return `${cfg.name} runs a workflow (${kind || "unknown request"}), so its Run behaviour must stay MANUAL: `
        + "each run goes through execute_queries and its read-only check";
};
