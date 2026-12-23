(async () => {
    // Constants: EDITS ([{target_id, old, new, replace_all?}]), SAVE_WAIT_MS.
    const store = window.__store;
    /*@include _workflow_context*/
    /*@include _js_save*/
    // In a workflow, Main.executeWorkflow is the entry point: an edit must not remove it.
    const state = store.getState();
    const workflow = (state.entities.workflows || {})[workflowEditorId(state)] || {};
    const out = [];
    const work = new Map();  // target id -> { body, results }: edits of one object build on each other
    for (const e of EDITS) {
        const r = { target_id: e.target_id };
        out.push(r);
        if (!e.old) { r.error = "`old` is empty"; continue; }
        const col = jsObject(e.target_id);
        if (!col) { r.error = "js object not found"; continue; }
        const elsewhere = jsOtherPage(col);
        if (elsewhere) { r.error = elsewhere; continue; }
        const source = work.get(e.target_id)?.body ?? col.config.body;
        if (typeof source !== "string") { r.error = "target code is not a string"; continue; }

        // The saved code may use CRLF while `old` was typed with LF (or the reverse).
        let from = e.old, to = String(e.new ?? "");
        if (!source.includes(from)) {
            const eol = source.includes("\r\n") ? "\r\n" : "\n";
            [from, to] = [from, to].map(t => t.replace(/\r?\n/g, eol));
        }
        const parts = source.split(from);
        const count = parts.length - 1;
        if (count === 0) { r.error = "`old` not found in target code"; continue; }
        if (count > 1 && !e.replace_all) {
            r.error = `\`old\` matches ${count} times; pass replace_all to replace every occurrence`;
            continue;
        }
        const body = parts.join(to);
        if (workflow.mainJsObjectId === e.target_id && !/\bexecuteWorkflow\s*(\(|:)/.test(body)) {
            r.error = "Main must define executeWorkflow(data): it is the workflow's entry point";
            continue;
        }
        r.name = col.config.name;
        r.replacements = count;
        const item = work.get(e.target_id) || { results: [] };
        item.body = body;
        item.results.push(r);
        work.set(e.target_id, item);
    }
    for (const [id, item] of work) {
        const saved = await saveJsBody(id, item.body, null);
        for (const r of item.results) Object.assign(r, saved);
    }
    return out;
})()
