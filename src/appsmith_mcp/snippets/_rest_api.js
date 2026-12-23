const api = async (method, url, body, extraHeaders) => {
    const r = await fetch(url, {
        method, credentials: "include",
        headers: { "Content-Type": "application/json", "Accept": "application/json", "X-XSRF-TOKEN": xsrf, ...(extraHeaders || {}) },
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    const ok = r.status < 300 && j && j.responseMeta && j.responseMeta.success !== false;
    return { ok, status: r.status, data: j && j.data, error: (j && j.responseMeta && j.responseMeta.error && j.responseMeta.error.message) || (ok ? null : `HTTP ${r.status}`) };
};
