// Secrets never leave the browser: values under a credential-like key, bearer tokens, JWTs and
// passwords inside URLs are replaced by [REDACTED]. A `{ key: "Authorization", value: ... }` row
// counts as that key. Empty values and booleans are no secret and tell whether one is set.
const REDACTED = "[REDACTED]";
const SENSITIVE_KEY = /(token|password|passwd|pwd|secret|credentials?|apikey|privatekey|secretkey|servicerolekey|authorization|cookie)$/;
const isSensitiveKey = key => SENSITIVE_KEY.test(String(key || "").toLowerCase().replace(/[^a-z0-9]/g, ""));
const isBlank = value => value == null || typeof value === "boolean" || value === "";
const redactText = text => /^\s*bearer\s+[^\s{]{16,}\s*$/i.test(text) || /^\s*eyJ[\w-]+\.[\w-]+\.[\w-]*\s*$/.test(text) ? REDACTED
    : text.replace(/(:\/\/[^\s/:@]*:)[^\s/@]+@/g, `$1${REDACTED}@`);
const redact = (value, keyHint = "") => {
    if (isSensitiveKey(keyHint)) return isBlank(value) ? value : REDACTED;
    if (typeof value === "string") return redactText(value);
    if (Array.isArray(value)) return value.map(item => redact(item));
    if (!value || typeof value !== "object") return value;
    const row = typeof value.key === "string" && isSensitiveKey(value.key);
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, row && k === "value" ? REDACTED : redact(v, k)]));
};
// For a query's saved configuration: a `{{binding}}` holds no secret and is what the reader needs
// to see, so only literal text is replaced. Any other text stays exactly as saved: the read-only
// policy judges this copy, and a rewritten body could hide a statement from it.
const redactAction = (value, keyHint = "") => {
    if (typeof value === "string") return isSensitiveKey(keyHint) && value.trim() && !/\{\{[\s\S]*\}\}/.test(value) ? REDACTED : value;
    if (Array.isArray(value)) return value.map(item => redactAction(item));
    if (!value || typeof value !== "object") return value;
    const row = typeof value.key === "string";
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, redactAction(v, row && k === "value" ? value.key : k)]));
};
