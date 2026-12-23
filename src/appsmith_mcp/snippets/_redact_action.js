// Replaces literal values of credential headers (Authorization, API keys) with [REDACTED];
// `{{bindings}}` are kept, since they hold no secret.
const sensitiveHeaders = new Set(["authorization", "proxy-authorization", "apikey", "x-api-key"]);
const redactLiteralHeaders = value => {
    if (Array.isArray(value)) return value.map(redactLiteralHeaders);
    if (!value || typeof value !== "object") return value;
    const isSensitiveHeader = typeof value.key === "string"
        && sensitiveHeaders.has(value.key.trim().toLowerCase());
    const out = {};
    for (const [key, child] of Object.entries(value)) {
        out[key] = isSensitiveHeader
            && key === "value"
            && typeof child === "string"
            && child.trim()
            && !(child.includes("{{") && child.includes("}}"))
            ? "[REDACTED]"
            : redactLiteralHeaders(child);
    }
    return out;
};
