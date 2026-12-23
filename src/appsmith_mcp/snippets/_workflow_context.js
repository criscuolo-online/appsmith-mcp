// The id of the workflow open in the editor, or null. The store can keep the last workflow's id
// after the editor goes back to an app, so the URL decides: workflow editor URLs start /workflow/.
const workflowEditorId = st => {
    let path = "";
    try { path = new URL(String(window.location.href)).pathname; } catch (e) {}
    return path.startsWith("/workflow/") ? (st && st.ui && st.ui.editor && st.ui.editor.currentWorkflowId) || null : null;
};
