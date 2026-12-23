(async () => {
    // Workflow operations through the endpoints the workflow editor uses (docs/workflows-probe-findings.md).
    // OP: list | get | create | rename | delete. ARGS: per-op input. Run from any editor page.
    const state = window.__store && window.__store.getState();
    /*@include _xsrf*/
    /*@include _rest_api*/
    /*@include _redact_action*/
    /*@include _workflow_context*/
    const flags = { ...(state?.ui?.users?.featureFlag?.data || {}), ...(state?.ui?.users?.featureFlag?.overriddenFlags || {}) };
    if (flags.release_workflows_enabled === false) {
        return { error: "Workflows are not available on this Appsmith instance", unavailable: true };
    }
    const contextWorkspace = () => state?.ui?.applications?.currentApplication?.workspaceId
        || (state?.entities?.packages || {})[state?.ui?.editor?.currentPackageId]?.workspaceId
        || (state?.entities?.workflows || {})[workflowEditorId(state)]?.workspaceId
        || null;
    const workspaceId = () => ARGS.workspace_id || contextWorkspace() || state?.ui?.selectedWorkspace?.workspace?.id;
    const base = "/api/v1/workflows";
    // Never copy the workflow object whole: it may carry the webhook URL, whose key is a credential.
    const summary = w => ({
        id: w.id, name: w.name, workspaceId: w.workspaceId,
        deployed: !!(w.lastDeployedAt || w.isPublished || w.publishedAt),
        webhookEnabled: !!(w.tokenGenerated || w.isTokenGenerated || w.webhookEnabled),
    });
    // Without the feature flag, an instance without Workflows answers the list endpoint 403/404.
    const UNAVAILABLE = { error: "Workflows are not available on this Appsmith instance", unavailable: true };
    const isUnavailable = r => flags.release_workflows_enabled !== true && (r.status === 403 || r.status === 404);
    const listIn = async ws => {
        const r = await api("GET", `${base}?workspaceId=${encodeURIComponent(ws)}`);
        return r.ok ? { ok: true, list: Array.isArray(r.data) ? r.data : [] } : r;
    };
    const fetchOne = async id => api("GET", `${base}/${id}`);

    if (OP === "editor_url") {
        return { url: `${new URL(String(window.location.href)).origin}/workflow/${ARGS.workflow_id}` };
    }

    if (OP === "list") {
        const ws = workspaceId();
        if (!ws) return { error: "no workspace: pass workspace_id (list_workspaces)" };
        const r = await listIn(ws);
        if (isUnavailable(r)) return UNAVAILABLE;
        return r.ok ? r.list.map(summary) : { error: r.error, status: r.status };
    }

    if (OP === "get") {
        const w = await fetchOne(ARGS.workflow_id);
        if (!w.ok) return { error: w.error, status: w.status };
        const [acts, cols] = await Promise.all([
            api("GET", `/api/v1/actions?workflowId=${ARGS.workflow_id}`),
            api("GET", `/api/v1/collections/actions?workflowId=${ARGS.workflow_id}`),
        ]);
        const plugins = state?.entities?.plugins?.list || [];
        const pkg = id => plugins.find(p => p.id === id)?.packageName;
        // An answer that is not a list is unreadable too: the read-only check must not see "no queries".
        const listed = r => r.ok && Array.isArray(r.data);
        const unread = [[acts, "queries"], [cols, "JS objects"]].filter(([r]) => !listed(r))
            .map(([r, what]) => `${what}: ${r.error || "not a list"}`);
        // updatedAt (queries only: JS has no change time): when each query last changed.
        return {
            ...summary(w.data),
            mainJsObjectId: w.data.mainJsObjectId || null,
            lastDeployedAt: w.data.lastDeployedAt || null,
            modifiedAt: w.data.modifiedAt || null,
            jsObjects: (listed(cols) ? cols.data : []).map(c => ({ id: c.id, name: c.name, body: c.body })),
            queries: (listed(acts) ? acts.data : []).map(a => ({
                id: a.id, name: a.name, pluginId: a.pluginId, pluginType: a.pluginType,
                pluginPackageName: a.pluginPackageName || pkg(a.pluginId),
                datasourceId: a.datasource && a.datasource.id, datasourceName: a.datasource && a.datasource.name,
                actionConfiguration: redactLiteralHeaders(a.actionConfiguration),
                updatedAt: a.updatedAt || null,
            })),
            ...(unread.length ? { warning: `could not read all entities (${unread.join("; ")})` } : {}),
        };
    }

    if (OP === "create") {
        const ws = workspaceId();
        if (!ws) return { error: "no workspace: pass workspace_id (list_workspaces)" };
        const r = await api("POST", `${base}?workspaceId=${encodeURIComponent(ws)}`, { name: ARGS.name });
        if (!r.ok) return { error: r.error, status: r.status };
        const again = await listIn(ws);
        const found = again.ok && again.list.find(w => w.id === r.data.id);
        return { ...summary(r.data), mainJsObjectId: r.data.mainJsObjectId || null, persisted: !!found };
    }

    if (OP === "rename") {
        const w = await fetchOne(ARGS.workflow_id);
        if (!w.ok) return { error: w.error, status: w.status };
        const r = await api("PUT", `${base}/${ARGS.workflow_id}`, { ...w.data, name: ARGS.name });
        if (!r.ok) return { error: r.error, status: r.status };
        const again = await fetchOne(ARGS.workflow_id);
        return { id: ARGS.workflow_id, name: again.ok ? again.data.name : null,
                 persisted: !!(again.ok && again.data.name === ARGS.name) };
    }

    if (OP === "deploy") {
        // A workflow deployed before keeps its old lastDeployedAt: only a new value confirms this deploy.
        const before = await fetchOne(ARGS.workflow_id);
        if (!before.ok) return { error: before.error, status: before.status };
        const r = await api("POST", `${base}/publish/${ARGS.workflow_id}`);
        if (!r.ok) return { error: r.error, status: r.status };
        const again = await fetchOne(ARGS.workflow_id);
        const at = again.ok ? again.data.lastDeployedAt || null : null;
        return { id: ARGS.workflow_id, deployed: !!at, lastDeployedAt: at,
                 persisted: !!at && at !== (before.data.lastDeployedAt || null) };
    }

    // ---- the deployed version. The export holds each query's draft (unpublishedAction) and deployed
    // (publishedAction) version, and each JS object's (unpublished/publishedCollection): change times
    // do not show JS edits or deleted queries (docs/workflows-probe-findings.md (i)).
    const exported = async id => {
        const r = await fetch(`${base}/export/${id}`, { credentials: "include", headers: { "Accept": "application/json" } });
        let j = null;
        try { j = await r.json(); } catch (e) {}
        const d = j && j.responseMeta && j.data ? j.data : j;
        if (r.status >= 300 || !d || !Array.isArray(d.actionList) || !Array.isArray(d.actionCollectionList)) {
            return { error: (j && j.responseMeta && j.responseMeta.error && j.responseMeta.error.message) || `HTTP ${r.status}, no export` };
        }
        return { data: d };
    };
    const gone = side => !side || !!side.deletedAt;
    const stable = v => Array.isArray(v) ? `[${v.map(stable).join(",")}]`
        : v && typeof v === "object" ? `{${Object.keys(v).sort().map(k => `${JSON.stringify(k)}:${stable(v[k])}`).join(",")}}`
        : JSON.stringify(v === undefined ? null : v);

    // The queries the deployed version runs (JS is not assessed: it reaches data only through queries).
    if (OP === "deployed") {
        const e = await exported(ARGS.workflow_id);
        if (e.error) return { error: e.error };
        return { queries: e.data.actionList
            .filter(a => String(a.pluginType || "").toUpperCase() !== "JS" && !gone(a.publishedAction))
            .map(a => ({ id: a.id, name: a.publishedAction.name, pluginType: a.pluginType,
                         pluginPackageName: a.pluginId, actionConfiguration: a.publishedAction.actionConfiguration })) };
    }

    // What differs between the draft and the deployed version (names), after a deploy.
    if (OP === "deploy_check") {
        const e = await exported(ARGS.workflow_id);
        if (e.error) return { error: e.error };
        const differs = [];
        for (const a of e.data.actionList) {
            const u = a.unpublishedAction, p = a.publishedAction;
            const same = gone(u) && gone(p) || !gone(u) && !gone(p) && u.name === p.name
                && stable(u.actionConfiguration) === stable(p.actionConfiguration);
            if (!same && String(a.pluginType || "").toUpperCase() !== "JS") differs.push((u || p || {}).name || a.id);
        }
        for (const c of e.data.actionCollectionList) {
            const u = c.unpublishedCollection, p = c.publishedCollection;
            const same = gone(u) && gone(p) || !gone(u) && !gone(p) && u.name === p.name && u.body === p.body;
            if (!same) differs.push((u || p || {}).name || c.id);
        }
        return { differs };
    }

    // The webhook URL carries the API key, which Appsmith shows once: it is returned only here,
    // only when a key was just made, and built the way the workflow settings pane builds it.
    if (OP === "webhook") {
        const id = ARGS.workflow_id;
        const w = await fetchOne(id);
        if (!w.ok) return { error: w.error, status: w.status };
        const wasOn = summary(w.data).webhookEnabled;
        const deployedNote = summary(w.data).deployed ? null
            : "The webhook runs the deployed version: deploy_workflow before calling it.";
        let key = null;
        if (ARGS.enabled && (!wasOn || ARGS.regenerate)) {
            const r = await api("POST", `/api/v1/api-key/workflow/${id}`);
            if (!r.ok) return { error: r.error, status: r.status };
            key = typeof r.data === "string" ? r.data : null;
        } else if (!ARGS.enabled && wasOn) {
            const r = await api("DELETE", `${base}/token/${id}`);
            if (!r.ok) return { error: r.error, status: r.status };
        }
        const again = await fetchOne(id);
        const isOn = again.ok && summary(again.data).webhookEnabled;
        const out = { id, webhookEnabled: isOn, persisted: isOn === !!ARGS.enabled };
        if (key) out.url = `https://${new URL(String(window.location.href)).host}/api/v1/workflows/trigger/${id}?api-key=${key}`;
        const notes = [];
        if (ARGS.enabled && wasOn && !ARGS.regenerate) {
            notes.push("The webhook was already on; its URL is shown only when the key is made. Pass regenerate=true for a new URL (the old one stops working).");
        }
        if (ARGS.enabled && deployedNote) notes.push(deployedNote);
        if (notes.length) out.note = notes.join(" ");
        return out;
    }

    // ---- runs: EDIT runs the saved draft (the editor's Run button), PUBLISHED the deployed version.
    const MODES = ["EDIT", "PUBLISHED"];
    const STEP_STATUS = ["scheduled", "started", "completed", "failed", "timed_out", "console"];
    const runStatus = s => (typeof s === "string" && s ? s.replace(/^WORKFLOW_EXECUTION_STATUS_/, "").toLowerCase() : "pending");
    const stepStatus = s => (typeof s === "number" ? STEP_STATUS[s] || String(s) : String(s || "").toLowerCase());
    const text = v => (typeof v === "string" ? v : JSON.stringify(v));
    const runsIn = async (mode, wfId = ARGS.workflow_id) => {
        const r = await api("GET", `${base}/${wfId}/runs?workflow-mode=${mode}`);
        return r.ok && r.data && Array.isArray(r.data.runs) ? r.data.runs : [];
    };
    const modeOf = async runId => {
        for (const mode of MODES) if ((await runsIn(mode)).some(r => r.workflowRunId === runId)) return mode;
        return null;
    };
    const activitiesOf = async (runId, mode, wfId = ARGS.workflow_id) =>
        api("GET", `${base}/${wfId}/runs/${runId}/activities?workflow-mode=${mode}`);
    const runDetail = async (runId, mode) => {
        const r = await activitiesOf(runId, mode);
        if (!r.ok) return { runId, mode, error: r.error, status: "unknown" };
        const acts = Array.isArray(r.data && r.data.activities) ? r.data.activities : [];
        const status = runStatus(r.data && r.data.workflowStatus);
        const steps = acts.map(a => ({ status: stepStatus(a.status), at: a.eventTime || null, description: a.description || "" }));
        const logs = acts.filter(a => stepStatus(a.status) === "console")
            .flatMap(a => (Array.isArray(a.result) ? a.result : a.result === undefined ? [] : [a.result]).map(text));
        const last = [...acts].reverse().find(a => stepStatus(a.status) !== "console");
        const out = { runId, mode, status, startedAt: acts.length ? acts[0].eventTime || null : null,
                      endedAt: status !== "running" && status !== "pending" && last ? last.eventTime || null : null,
                      steps, logs };
        if (status === "completed" && last && "result" in last) out.result = last.result;
        if (["failed", "timed_out", "terminated", "canceled"].includes(status) && last) {
            out.error = last.result !== undefined ? text(last.result) : last.description || status;
        }
        return out;
    };

    // Appsmith may accept the run with an empty 200 (no run id): that is a started run, not an error.
    if (OP === "run_start") {
        const r = await fetch(`${base}/trigger/${ARGS.workflow_id}?workflow-mode=${ARGS.mode}`, {
            method: "POST", credentials: "include",
            headers: { "Content-Type": "application/json", "Accept": "application/json", "X-XSRF-TOKEN": xsrf },
            body: JSON.stringify(ARGS.data || {}) });
        let j = null;
        try { j = await r.json(); } catch (e) {}
        if (r.status >= 300 || (j && j.responseMeta && j.responseMeta.success === false)) {
            return { error: (j && j.responseMeta && j.responseMeta.error && j.responseMeta.error.message) || `HTTP ${r.status}`, status: r.status };
        }
        return { started: true, workflowRunId: (j && j.data && j.data.workflowRunId) || null };
    }

    if (OP === "run") {
        const mode = ARGS.mode || await modeOf(ARGS.run_id);
        if (!mode) return { runId: ARGS.run_id, error: "run not found in this workflow's test or deployed runs" };
        return runDetail(ARGS.run_id, mode);
    }

    if (OP === "runs") {
        const all = [];
        for (const mode of MODES) {
            for (const r of await runsIn(mode)) {
                all.push({ runId: r.workflowRunId, status: runStatus(r.status), mode,
                           startedAt: r.startTime || null, endedAt: r.endTime || r.closeTime || null });
            }
        }
        return all.sort((a, b) => String(b.startedAt || "").localeCompare(String(a.startedAt || "")));
    }

    if (OP === "terminate") {
        const mode = await modeOf(ARGS.run_id);
        if (!mode) return { runId: ARGS.run_id, terminated: false, error: "run not found in this workflow's test or deployed runs" };
        const r = await api("POST", `${base}/${ARGS.workflow_id}/terminate/${ARGS.run_id}`, {}, { "workflow-mode": mode });
        if (!r.ok) return { runId: ARGS.run_id, terminated: false, error: r.error };
        const d = await runDetail(ARGS.run_id, mode);
        return { runId: ARGS.run_id, terminated: d.status === "terminated", status: d.status };
    }

    // ---- approval requests: a run waiting on assignRequest ends its activities with a result whose
    // postRunAction is "Resolution" and whose response is the request. Only open runs can wait.
    const pendingIn = async wfId => {
        const out = [];
        for (const mode of MODES) {
            for (const run of await runsIn(mode, wfId)) {
                if (runStatus(run.status) !== "running") continue;
                const d = await activitiesOf(run.workflowRunId, mode, wfId);
                const acts = d.ok && d.data && Array.isArray(d.data.activities) ? d.data.activities : [];
                const last = acts[acts.length - 1];
                const res = last && last.result;
                if (!res || !res.postRunAction || res.postRunAction.name !== "Resolution" || !res.response) continue;
                const q = res.response;
                // runStartedAt: the run goes on with the code it started with (server.py compares it).
                out.push({ requestId: q.id, workflowId: wfId, runId: run.workflowRunId, mode,
                           requestName: q.requestName || q.name || null,
                           resolutions: Array.isArray(q.allowedResolutions) ? q.allowedResolutions : [],
                           message: q.message || q.description || null, metadata: q.metadata || null,
                           createdAt: q.createdAt || last.eventTime || null, runStartedAt: run.startTime || null });
            }
        }
        return out;
    };
    const requestWorkflows = async () => {
        if (ARGS.workflow_id) return { ids: [ARGS.workflow_id] };
        const ws = workspaceId();
        if (!ws) return { error: "no workspace: pass workspace_id (list_workspaces)" };
        const r = await api("GET", `${base}?workspaceId=${encodeURIComponent(ws)}&requireApprovalRequest=true`);
        if (isUnavailable(r)) return UNAVAILABLE;
        if (!r.ok || !Array.isArray(r.data)) return { error: `could not list the workflows: ${r.error || "not a list"}`, status: r.status };
        return { ids: r.data.map(w => w.id) };
    };

    if (OP === "requests") {
        const wfs = await requestWorkflows();
        if (!wfs.ids) return wfs;
        const all = [];
        for (const id of wfs.ids) all.push(...await pendingIn(id));
        return all;
    }

    // Resolving resumes the run: server.py checks the request and the read-only policy first.
    if (OP === "resolve") {
        const body = { actionId: "", baseActionId: "", requestId: ARGS.request_id, workflowId: ARGS.workflow_id,
                       allowedResolutions: ARGS.resolutions, resolution: ARGS.resolution,
                       resolutionMetadata: ARGS.payload ?? null, viewMode: false };
        const r = await api("PUT", `${base}/approvalRequest/resolve`, body);
        if (!r.ok) return { requestId: ARGS.request_id, resolution: ARGS.resolution, resolved: false, error: r.error };
        const still = (await pendingIn(ARGS.workflow_id)).some(q => q.requestId === ARGS.request_id);
        return { requestId: ARGS.request_id, resolution: ARGS.resolution, resolved: true, persisted: !still };
    }

    // ---- schedules: workflow.schedules maps a schedule id to {name, state ACTIVE|INACTIVE,
    // scheduleSpec: {cronExpressions: [cron], timeZoneName}, triggerData: {appsmithMessage}}.
    const schedulesOf = w => Object.entries((w && w.schedules) || {}).map(([id, s]) => {
        let data = s.triggerData ? s.triggerData.appsmithMessage : null;
        try { data = typeof data === "string" && data ? JSON.parse(data) : data; } catch (e) {}
        return { scheduleId: id, name: s.name || null, enabled: s.state === "ACTIVE",
                 cron: ((s.scheduleSpec || {}).cronExpressions || [])[0] || null,
                 timezone: (s.scheduleSpec || {}).timeZoneName || null, data: data ?? null };
    });

    if (OP === "schedules") {
        const w = await fetchOne(ARGS.workflow_id);
        return w.ok ? schedulesOf(w.data) : { error: w.error, status: w.status };
    }

    if (OP === "schedule_save") {
        const id = ARGS.workflow_id;
        const before = await fetchOne(id);
        if (!before.ok) return { error: before.error, status: before.status };
        const had = new Set(schedulesOf(before.data).map(s => s.scheduleId));
        if (ARGS.schedule_id && !had.has(ARGS.schedule_id)) return { error: `schedule ${ARGS.schedule_id} not found` };
        const body = { scheduleSpec: { cronExpressions: [ARGS.cron], timeZoneName: ARGS.timezone },
                       triggerData: { appsmithMessage: ARGS.message }, name: ARGS.name || "Untitled schedule 1",
                       state: ARGS.enabled ? "ACTIVE" : "INACTIVE" };
        const r = ARGS.schedule_id ? await api("PUT", `${base}/${id}/schedules/${ARGS.schedule_id}`, body)
            : await api("POST", `${base}/${id}/schedules`, body);
        if (!r.ok) return { error: r.error, status: r.status };
        const again = await fetchOne(id);
        const list = again.ok ? schedulesOf(again.data) : [];
        const s = ARGS.schedule_id ? list.find(x => x.scheduleId === ARGS.schedule_id) : list.find(x => !had.has(x.scheduleId));
        if (!s) return { persisted: false, warning: "the schedule was not found when read back" };
        return { ...s, persisted: s.cron === ARGS.cron && s.enabled === !!ARGS.enabled };
    }

    if (OP === "schedule_state") {
        const id = ARGS.workflow_id;
        const before = await fetchOne(id);
        if (!before.ok) return { error: before.error, status: before.status };
        if (!schedulesOf(before.data).some(s => s.scheduleId === ARGS.schedule_id)) return { error: `schedule ${ARGS.schedule_id} not found` };
        const r = await api("PUT", `${base}/${id}/schedules/${ARGS.schedule_id}/changeState`, { state: ARGS.enabled ? "ACTIVE" : "INACTIVE" });
        if (!r.ok) return { error: r.error, status: r.status };
        const again = await fetchOne(id);
        const s = again.ok && schedulesOf(again.data).find(x => x.scheduleId === ARGS.schedule_id);
        return { scheduleId: ARGS.schedule_id, enabled: !!(s && s.enabled), persisted: !!s && s.enabled === !!ARGS.enabled };
    }

    // ---- export / import: the export is the file the editor downloads (not wrapped in responseMeta).
    if (OP === "export") {
        const r = await fetch(`${base}/export/${ARGS.workflow_id}`, { credentials: "include", headers: { "Accept": "application/json" } });
        let j = null;
        try { j = await r.json(); } catch (e) {}
        if (r.status >= 300 || !j) return { error: (j && j.responseMeta && j.responseMeta.error && j.responseMeta.error.message) || `HTTP ${r.status}` };
        // Besides credential headers, any key named like a secret (the webhook key is "token") goes.
        const SECRET_KEY = /^(token|api[-_]?key|secret|password|webhook[-_]?url)$/i;
        const redactSecrets = v => Array.isArray(v) ? v.map(redactSecrets)
            : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) =>
                [k, SECRET_KEY.test(k) && x != null && typeof x !== "boolean" ? "[REDACTED]" : redactSecrets(x)]))
            : v;
        return redactSecrets(redactLiteralHeaders(j.responseMeta && j.data ? j.data : j));
    }

    if (OP === "import") {
        const ws = workspaceId();
        if (!ws) return { error: "no workspace: pass workspace_id (list_workspaces)" };
        const form = new FormData();
        form.append("file", new Blob([ARGS.file], { type: "application/json" }), "workflow.json");
        const qs = ARGS.target_workflow_id ? `?workflowId=${encodeURIComponent(ARGS.target_workflow_id)}` : "";
        const r = await fetch(`${base}/import/${encodeURIComponent(ws)}${qs}`, {
            method: "POST", credentials: "include", headers: { "X-XSRF-TOKEN": xsrf }, body: form });
        let j = null;
        try { j = await r.json(); } catch (e) {}
        if (r.status >= 300 || !j || !j.responseMeta || j.responseMeta.success === false) {
            return { error: (j && j.responseMeta && j.responseMeta.error && j.responseMeta.error.message) || `HTTP ${r.status}` };
        }
        const w = (j.data && j.data.workflow) || {};
        return { id: w.id || null, name: w.name || null, mainJsObjectId: w.mainJsObjectId || null,
                 isPartialImport: !!(j.data && j.data.isPartialImport),
                 unconfiguredDatasources: ((j.data && j.data.unConfiguredDatasourceList) || []).map(d => d.name || d.id) };
    }

    // ---- approval page: Appsmith adds a page to an app that lists and resolves the requests.
    if (OP === "approval_page") {
        const app = ARGS.application_id || state?.ui?.applications?.currentApplication?.id;
        if (!app) return { error: "no app: open one or pass application_id" };
        const ws = workspaceId();
        const r = await api("POST", `${base}/createResolutionPage`, { workspaceId: ws, workflowId: ARGS.workflow_id, applicationId: app });
        if (!r.ok) return { error: r.error, status: r.status };
        const page = r.data || {};
        const again = page.id ? await api("GET", `/api/v1/pages/${page.id}`) : { ok: false };
        return { pageId: page.id || null, pageName: page.name || null, applicationId: app, persisted: !!again.ok };
    }

    // Deletion is irreversible; server.py previews first and only sends CONFIRM once asked to.
    if (OP === "delete") {
        const out = [];
        for (const id of ARGS.ids || []) {
            const w = await fetchOne(id);
            if (!w.ok) { out.push({ id, error: w.error, deleted: false }); continue; }
            if (!CONFIRM) { out.push({ id, name: w.data.name }); continue; }
            const r = await api("DELETE", `${base}/${id}`);
            if (!r.ok) { out.push({ id, name: w.data.name, deleted: false, error: r.error }); continue; }
            const again = await listIn(w.data.workspaceId);
            out.push({ id, name: w.data.name, deleted: true, persisted: !!(again.ok && !again.list.some(x => x.id === id)) });
        }
        return out;
    }

    return { error: `unknown op ${OP}` };
})()
