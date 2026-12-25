"""A small MCP client (streamable HTTP, JSON-RPC over POST).

Reused from the Week 2 harness (delivery-harness/harness/world.py): the POST, the SSE parsing and
the service envelope. New here: no tool-name or field-name guessing, no hidden retries, and every
error says whether the call may have taken effect (`outcome_unknown`). The connection is kept open:
a new TLS handshake to Sim Hours took 0.4 to 3 s, a request on an open connection about 0.2 s.

Only relay.py (the inbox) and gateway.py (the world) may import this module; a test checks that."""

from __future__ import annotations

import http.client
import itertools
import json
from urllib.parse import urlsplit

from . import VERSION

PROTOCOL = "2025-06-18"
_ids = itertools.count(1)


class McpError(Exception):
    def __init__(self, msg: str, *, status: int | None = None, outcome_unknown: bool = False):
        super().__init__(msg)
        self.status = status
        self.outcome_unknown = outcome_unknown  # True: the server may have done the work anyway

    @property
    def retryable(self) -> bool:
        return self.outcome_unknown or self.status in (429, 502, 503, 504)


class McpClient:
    def __init__(self, url: str, token: str, timeout: float = 30.0, resend: bool = False):
        """`resend`: on a dropped reused connection, open a new one and send again at once. Only for
        a server where a repeat is harmless (the relay). The world gets one attempt per call."""
        self.url, self.token, self.timeout, self._resend = url, token, timeout, resend
        self._session: str | None = None
        self._initialized = False
        self._conn: http.client.HTTPConnection | None = None

    def _drop_connection(self) -> None:
        if self._conn:
            self._conn.close()
        self._conn = None

    def _request(self, body: bytes, headers: dict) -> tuple[int, str, str]:
        """(status, content type, body). A client belongs to one thread."""
        reused = self._conn is not None
        url = urlsplit(self.url)
        try:
            if self._conn is None:
                cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
                self._conn = cls(url.hostname, url.port, timeout=self.timeout)
            self._conn.request("POST", url.path + (f"?{url.query}" if url.query else ""), body, headers)
            r = self._conn.getresponse()
            raw = r.read().decode(errors="replace")
        except (OSError, http.client.HTTPException) as e:
            self._drop_connection()
            if reused and self._resend and not isinstance(e, TimeoutError):
                return self._request(body, headers)  # the server had closed the idle connection
            raise McpError(f"network: {type(e).__name__}", outcome_unknown=True) from None
        self._session = r.headers.get("Mcp-Session-Id") or self._session
        return r.status, r.headers.get("Content-Type", ""), raw

    def _post(self, payload: dict) -> dict | None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
            "MCP-Protocol-Version": PROTOCOL,
        }
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        status, ctype, raw = self._request(json.dumps(payload).encode(), headers)
        if status >= 300:
            raise McpError(f"HTTP {status}", status=status, outcome_unknown=status >= 500)
        if not raw.strip():
            return None
        try:
            if "text/event-stream" not in ctype:
                return json.loads(raw)
            msg = None
            for line in raw.splitlines():
                if line.startswith("data:"):
                    msg = json.loads(line[5:].strip())
            return msg
        except ValueError:
            raise McpError("unreadable answer", outcome_unknown=True) from None

    def _rpc(self, method: str, params: dict) -> dict:
        resp = self._post({"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params})
        if not isinstance(resp, dict) or ("result" not in resp and "error" not in resp):
            raise McpError(f"{method}: empty answer", outcome_unknown=True)
        if "error" in resp:
            err = resp["error"] if isinstance(resp["error"], dict) else {}
            # Week 2: a blank JSON-RPC error came from an overloaded server, so it proves nothing
            raise McpError(f"{method}: {err.get('code')} {str(err.get('message', ''))[:200]}",
                           outcome_unknown=not err.get("message"))
        return resp["result"] or {}

    def initialize(self) -> None:
        if self._initialized:
            return
        self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                 "clientInfo": {"name": "operator-agent", "version": VERSION}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    def list_tools(self) -> list[dict]:
        self.initialize()
        tools, cursor = [], None
        while True:
            res = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools += res.get("tools", [])
            cursor = res.get("nextCursor")
            if not cursor:
                return tools

    def call(self, name: str, args: dict) -> dict:
        """One attempt. The caller decides about retries."""
        try:
            self.initialize()
        except McpError as e:
            raise McpError(str(e), status=e.status) from None  # the tool itself was never called
        res = self._rpc("tools/call", {"name": name, "arguments": args})
        out = _parse(res)
        status, inner = _error_status(out), _unwrap(out)
        # Some tools answer {"error": "<code>"} with no status, inside a good envelope. It must never
        # pass for a success. These two codes may come after the work was done (a lost answer).
        codes = {e for e in (out.get("error"), inner.get("error")) if isinstance(e, str)}
        if codes & {"service_unavailable", "internal_error"} and (status or 0) < 500:
            status = 503
        if res.get("isError") or status or out.get("error") or inner.get("error") or inner.get("ok") is False:
            raise McpError(f"{name}: {json.dumps(out)[:300]}", status=status,
                           outcome_unknown=status is not None and status >= 500)
        return inner


def _parse(res: dict) -> dict:
    if isinstance(res.get("structuredContent"), dict):
        return res["structuredContent"]
    text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
    try:
        out = json.loads(text)
    except ValueError:
        return {"text": text}
    return out if isinstance(out, dict) else {"value": out}


def _is_envelope(out: dict) -> bool:
    """Sim Hours wraps service answers as {ok, data: {status, response, ...}, error}."""
    return "ok" in out and ("data" in out or "error" in out)


def _error_status(out: dict) -> int | None:
    """The HTTP-like error status inside an answer, or None when it is a success."""
    inner = out.get("data") if _is_envelope(out) and isinstance(out.get("data"), dict) else out
    st = inner.get("status")
    if type(st) is int and st >= 400:
        return st
    if _is_envelope(out) and (out["ok"] is False or (out.get("error") and not out.get("data"))):
        err = out.get("error")
        st = err.get("status") if isinstance(err, dict) else None
        return st if type(st) is int and st >= 400 else 400
    return None


def _unwrap(out: dict) -> dict:
    if not _is_envelope(out):
        return out
    data = out.get("data")
    data = data.get("response", data) if isinstance(data, dict) else data
    return data if isinstance(data, dict) else {"value": data}
