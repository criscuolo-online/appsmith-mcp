import asyncio
import json

import websockets

from appsmith_mcp.config import BIDI_WS_URL
from appsmith_mcp.snippets import SAVE_WAIT_JS

# How long one command may take before the tool gives up on it, in seconds.
DEFAULT_TIMEOUT = 60


def build_snippet_script(snippet, json_constants=None, js_helpers=None, wait_for_save=False):
    """Compose the page-context expression for a snippet: JSON constants and raw JS helpers
    become scoped consts, optionally chained through SAVE_WAIT_JS."""
    prelude = "".join(
        f"const {name} = {json.dumps(value)};\n"
        for name, value in (json_constants or {}).items()
    )
    prelude += "".join(
        f"const {name} = ({code});\n"
        for name, code in (js_helpers or {}).items()
    )
    if wait_for_save:
        body = f"return await ({SAVE_WAIT_JS})(await ({snippet}));"
    else:
        body = f"return {snippet};"
    return f"(async () => {{\n{prelude}{body}\n}})()"


class BiDiClient:
    def __init__(self):
        self.ws = None
        self.context_id = None
        self.session_id = None
        self.next_id = 1
        self.lock = asyncio.Lock()

    async def connect(self) -> bool:
        """Attach to the Appsmith tab. Returns whether it attached now (a page to bootstrap) rather
        than being attached already."""
        if self.ws is not None and self.session_id is not None:
            if self.context_id is not None:
                return False
            await self._attach()
            return True
        try:
            self.ws = await websockets.connect(BIDI_WS_URL, max_size=None)
        except OSError as e:
            self.ws = None
            # Connection refused (WinError 1225 / ECONNREFUSED): no Firefox listening on the BiDi
            # port. Turn the cryptic OS error into an actionable instruction instead of failing raw.
            raise RuntimeError(
                f"Can't reach the Firefox BiDi bridge at {BIDI_WS_URL} — no Firefox is listening on "
                f"that port. Launch it, e.g. `./launch.sh <port> <profile>` (default port 9222; this "
                f"instance uses APPSMITH_BIDI_PORT if set) or `python login.py <.env file>` to relaunch "
                f"and log in, then open the Appsmith editor and retry. (Underlying error: {e})"
            ) from e
        try:
            result = await self._send("session.new", {"capabilities": {"alwaysMatch": {}}})
        except RuntimeError as e:
            # Firefox allows only ONE active BiDi session. If a previous MCP process was killed
            # without cleanly ending its session (the atexit session.end doesn't reliably run on
            # a Windows kill), the slot leaks and session.new fails here — and we can't end the
            # orphan from this connection. Turn the cryptic BiDi error into actionable guidance.
            if "Maximum number of active sessions" in str(e) or "session not created" in str(e):
                await self.close()
                raise RuntimeError(
                    "Firefox already has an active BiDi session from a previous MCP run "
                    "(only one is allowed). Close and relaunch Firefox — e.g. "
                    "./launch.sh <port> <profile> or `python login.py <.env file>` — then retry. "
                    "It can also be held by another Claude Code session running its own appsmith-mcp."
                ) from e
            raise
        self.session_id = result.get("sessionId")
        await self._attach()
        return True

    async def _attach(self):
        tree = await self._send("browsingContext.getTree", {})
        self.context_id = self._pick_editor_context(tree.get("contexts", []))

    @staticmethod
    def _pick_editor_context(contexts):
        """Choose the tab actually showing Appsmith rather than blindly taking contexts[0], so a
        stray/extra tab can't hijack the session. Prefers an editor tab, then the dashboard/app,
        then any real page, falling back to the first context."""
        if not contexts:
            raise RuntimeError("No browsing contexts (tabs) available in Firefox")

        def score(ctx):
            url = ctx.get("url") or ""
            if "/edit" in url:
                return 3
            if "/applications" in url or "/app/" in url:
                return 2
            if url and url != "about:blank":
                return 1
            return 0

        return max(contexts, key=score)["context"]

    async def close(self):
        """End the BiDi session and drop the socket. Closing the socket alone can leave Firefox
        holding the session, and since it only allows one, every later connection then fails with
        "Maximum number of active sessions"."""
        ws, session_id = self.ws, self.session_id
        steps = ([self._send("session.end", {})] if ws is not None and session_id is not None else []) \
            + ([ws.close()] if ws is not None else [])
        for step in steps:
            try:
                await asyncio.wait_for(step, timeout=3)
            except Exception:
                pass  # the browser may be gone already
        self._forget()

    reset = close

    def _forget(self):
        self.ws = None
        self.session_id = None
        self.context_id = None
        self.next_id = 1

    async def navigate(self, url):
        await self._send("browsingContext.navigate", {
            "context": self.context_id,
            "url": url,
            "wait": "complete",
        })

    async def reload(self):
        await self._send("browsingContext.reload", {
            "context": self.context_id,
            "wait": "complete",
        })

    async def get_url(self):
        """Return the URL currently loaded in the attached browsing context."""
        tree = await self._send("browsingContext.getTree", {"root": self.context_id})
        return tree["contexts"][0].get("url")

    async def run_snippet(self, snippet, json_constants=None, js_helpers=None, wait_for_save=False,
                          timeout=DEFAULT_TIMEOUT):
        """Run a fixed JS snippet. `json_constants` is a dict of name->python value;
        each value is JSON-serialized and injected as scoped consts. `js_helpers`
        is a dict of name->raw-JS-expression (e.g. a shared function); each is
        injected as a scoped const *without* JSON-encoding, so the snippet's IIFE
        can close over and call it. When `wait_for_save` is set, the result is
        passed through SAVE_WAIT_JS, which resolves once the page save-cycle has
        settled so a follow-up call can't race a rollback. Both `json_constants`
        and `js_helpers` are fixed code authored in this repo — never accept
        snippets from tool input."""
        return await self._evaluate(build_snippet_script(snippet, json_constants, js_helpers, wait_for_save), timeout)

    async def capture_screenshot(self, clip=None, origin=None):
        """Return a base64-encoded PNG of the attached browsing context. Reuses the single
        existing BiDi session (Firefox allows only one active session). `origin="document"`
        captures the whole scrollable page instead of the viewport; `clip={"type":"box",
        "x","y","width","height"}` restricts capture to a region (viewport coords)."""
        params = {"context": self.context_id}
        if origin:
            params["origin"] = origin
        if clip:
            params["clip"] = clip
        try:
            result = await self._send("browsingContext.captureScreenshot", params)
        except RuntimeError as exc:
            # Old Firefox builds reject `origin`/`clip`. A plain capture would show something
            # else than what was asked for, so say it instead.
            if "invalid argument" not in str(exc) or len(params) == 1:
                raise
            raise RuntimeError(
                "Firefox refused to capture only that area or the whole page; capture the visible "
                f"part instead (capture_screenshot with scroll_to, or no arguments). ({exc})"
            ) from exc
        return result.get("data")

    async def _send(self, method, params, timeout=DEFAULT_TIMEOUT):
        async with self.lock:
            if self.ws is None:
                raise ConnectionError("not connected to Firefox")
            cmd_id = self.next_id
            self.next_id += 1
            try:
                await self.ws.send(json.dumps({"id": cmd_id, "method": method, "params": params}))
                while True:
                    # Bound the wait so a hung script.evaluate (e.g. an infinite loop in a
                    # snippet, or a navigation mid-eval) can't block the server forever —
                    # ensure_ready's reconnect path can then recover.
                    msg = json.loads(await asyncio.wait_for(self.ws.recv(), timeout=timeout))
                    if msg.get("id") == cmd_id:
                        if msg.get("type") == "error":
                            if msg.get("error") == "no such frame":
                                # The attached tab was closed: the next call attaches to another one.
                                self.context_id = None
                            raise RuntimeError(f"BiDi error: {msg}")
                        return msg.get("result", {})
            except asyncio.TimeoutError as exc:
                raise TimeoutError(
                    f"the Appsmith editor did not answer `{method}` within {timeout:.0f}s. A write may still "
                    "be landing: re-read the state before retrying."
                ) from exc
            except websockets.ConnectionClosed as exc:
                # The browser went away mid-command; distinguish this from an Appsmith-side
                # failure so the caller knows the write may have half-landed. Drop the dead
                # socket so the next ensure_ready() reconnects instead of reusing it forever.
                self._forget()
                raise ConnectionError(
                    f"the Firefox connection dropped while running `{method}` — the browser "
                    "was closed or crashed. Any batch in flight may have been applied "
                    "partially; re-read state before retrying."
                ) from exc

    async def _evaluate(self, expression, timeout=DEFAULT_TIMEOUT):
        result = await self._send("script.evaluate", {
            "expression": expression,
            "target": {"context": self.context_id},
            "awaitPromise": True,
            "resultOwnership": "none",
        }, timeout)
        if result.get("type") == "exception":
            raise RuntimeError(f"JS exception: {result.get('exceptionDetails')}")
        return self._unwrap_remote_value(result.get("result"))

    @staticmethod
    def _unwrap_remote_value(remote_value, seen=None):
        """Convert a BiDi RemoteValue dict into a plain Python value. An object met more than once
        in the result comes whole only the first time; after that Firefox sends just the
        `internalId` both share, which `seen` resolves (None for an object inside itself)."""
        if remote_value is None:
            return None
        seen = {} if seen is None else seen
        t = remote_value.get("type")
        internal_id = remote_value.get("internalId")
        if t in ("array", "object") and internal_id:
            if "value" not in remote_value:
                original = seen.get(internal_id)
                return BiDiClient._unwrap_remote_value({"type": t, "value": original}, seen) if original is not None else None
            children = BiDiClient._unwrap_remote_value({"type": t, "value": remote_value["value"]}, seen)
            seen[internal_id] = remote_value["value"]
            return children
        if t in ("string", "number", "boolean"):
            return remote_value.get("value")
        if t == "null":
            return None
        if t == "undefined":
            return None
        if t == "array":
            return [BiDiClient._unwrap_remote_value(x, seen) for x in remote_value.get("value", [])]
        if t == "object":
            return {
                BiDiClient._unwrap_remote_value(k, seen) if isinstance(k, dict) else k: BiDiClient._unwrap_remote_value(val, seen)
                for k, val in remote_value.get("value", [])
            }
        return remote_value
