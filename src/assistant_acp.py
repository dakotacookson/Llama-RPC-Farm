"""Transport-agnostic ACP (Agent Client Protocol v1) JSON-RPC client.

This module speaks ACP v1 over a caller-supplied ``send(frame)`` coroutine. It
owns no sockets, subprocesses, credentials, or network I/O: the farm's host
tunnel provides the wire, feeds inbound frames through :meth:`AcpSession.handle_frame`,
and this module only speaks ACP. The anti-ban policy in ``docs/harness-backends.md``
holds by construction -- we pass the agent's own permission option IDs through
unchanged and never relay or share credentials.

Pinned to protocol version 1. The client advertises **no** ``fs``/``terminal``
capabilities so agents use their own tools instead of calling back into us for
filesystem or terminal access.
"""

from __future__ import annotations

import asyncio
import inspect

PROTOCOL_VERSION = 1
_METHOD_NOT_FOUND = -32601


class AcpError(Exception):
    """A JSON-RPC error returned by the agent, or a local transport failure."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self):
        if self.code is None:
            return str(self.message)
        return f"{self.message} (code {self.code})"


def _content_text(content):
    """Extract plain text from an ACP content block, list of blocks, or string."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        text = content.get("text")
        if isinstance(text, str):
            return text
        # Defensive: a wrapper block like {"type": "content", "content": {...}}
        if "content" in content:
            return _content_text(content.get("content"))
        return ""
    if isinstance(content, list):
        return "".join(_content_text(part) for part in content)
    return ""


def _extract_output(update):
    """Pull a tool call's output out of the many shapes agents use."""
    raw = update.get("rawOutput")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        if "output" in raw:
            return raw.get("output")
        if "content" in raw:
            return raw.get("content")
        return raw
    content = update.get("content")
    if content is not None:
        text = _content_text(content)
        return text if text else content
    if "output" in update:
        return update.get("output")
    return None


def map_session_update(update):
    """Normalize one ACP ``session/update`` update dict into farm events.

    Returns a list so a single wire update may fan out to zero or more events.
    Unknown variants fall back to ``{"type": "unknown", "update": ...}`` so no
    agent can make the bridge raise.
    """
    if not isinstance(update, dict):
        return [{"type": "unknown", "update": update}]

    kind = update.get("sessionUpdate") or update.get("type")
    events = []

    if kind in ("agent_message", "agent_message_chunk",
                "user_message", "user_message_chunk"):
        # Only agent text is surfaced; user echoes carry no new information.
        if kind in ("user_message", "user_message_chunk"):
            return [{"type": "unknown", "update": update}]
        text = _content_text(update.get("content"))
        if text:
            events.append({"type": "text", "text": text})
        else:
            events.append({"type": "unknown", "update": update})
        return events

    if kind in ("agent_thought", "agent_thought_chunk"):
        text = _content_text(update.get("content"))
        if text:
            events.append({"type": "thought", "text": text})
        else:
            events.append({"type": "unknown", "update": update})
        return events

    if kind == "tool_call":
        events.append({
            "type": "tool_call",
            "id": update.get("toolCallId") or update.get("tool_call_id") or update.get("id"),
            "name": update.get("title") or update.get("name") or update.get("kind"),
            "arguments": update.get("rawInput", update.get("arguments", update.get("input"))),
            "status": update.get("status"),
        })
        return events

    if kind == "tool_call_update":
        events.append({
            "type": "tool_update",
            "id": update.get("toolCallId") or update.get("tool_call_id") or update.get("id"),
            "status": update.get("status"),
            "output": _extract_output(update),
            "title": update.get("title"),
            "arguments": update.get("rawInput"),
        })
        return events

    if kind == "plan":
        events.append({"type": "plan", "entries": update.get("entries") or []})
        return events

    if kind == "usage_update":
        meta = update.get("_meta") if isinstance(update.get("_meta"), dict) else {}
        ev = {"type": "usage", "used": update.get("used"),
              "size": update.get("size")}
        model = meta.get("_claude/model") or meta.get("model")
        if model:
            ev["model"] = model
        quota = meta.get("quota")
        if isinstance(quota, dict):
            count = quota.get("token_count")
            counts = {}
            if isinstance(count, dict):
                for key in ("totalTokens", "inputTokens", "cachedInputTokens",
                            "cachedWriteTokens", "outputTokens",
                            "reasoningOutputTokens"):
                    if count.get(key) is not None:
                        counts[key] = count.get(key)
            rows = []
            for row in (quota.get("model_usage") or []):
                if not isinstance(row, dict):
                    continue
                name = str(row.get("model") or "").strip()[:160]
                if not name:
                    continue
                one = row.get("token_count")
                rows.append({
                    "model": name,
                    "token_count": one if isinstance(one, dict) else {},
                })
                if len(rows) >= 20:
                    break
            ev["quota"] = {"token_count": counts, "model_usage": rows}
        limits = meta.get("rate_limits")
        if isinstance(limits, dict):
            ev["rate_limits"] = limits
        limit = (meta.get("_claude/rateLimit") or meta.get("rate_limit"))
        if isinstance(limit, dict):
            ev["rate_limit"] = limit
        cost = update.get("cost")
        if isinstance(cost, dict):
            ev["cost"] = {
                "amount": cost.get("amount"),
                "currency": cost.get("currency"),
            }
        kiro = meta.get("kiro") if isinstance(meta.get("kiro"), dict) else meta
        if isinstance(kiro, dict):
            info = {}
            pct = kiro.get("contextUsagePercentage")
            if pct is None:
                pct = kiro.get("context_usage_percentage")
            if pct is not None:
                info["context_usage_percentage"] = pct
            duration = kiro.get("turnDurationMs")
            if duration is None:
                duration = kiro.get("turn_duration_ms")
            if duration is not None:
                info["turn_duration_ms"] = duration
            model = kiro.get("modelId") or kiro.get("model")
            if model:
                info["model"] = str(model)[:160]
            metering = kiro.get("meteringUsage")
            if metering is None:
                metering = kiro.get("metering_usage")
            if isinstance(metering, list):
                rows = []
                for item in metering[:10]:
                    if not isinstance(item, dict):
                        continue
                    rows.append({
                        "value": item.get("value"),
                        "unit": str(item.get("unit") or "")[:40],
                        "unit_plural": str(item.get("unitPlural")
                                         or item.get("unit_plural") or "")[:40],
                    })
                if rows:
                    info["metering_usage"] = rows
            if info:
                ev["kiro"] = info
        events.append(ev)
        return events

    return [{"type": "unknown", "update": update}]


class AcpSession:
    """JSON-RPC client for one ACP agent session (protocol v1)."""

    def __init__(self, send, *, on_event=None, client_name="llama-rpc-farm",
                 client_version="1.0"):
        self._send = send
        self._on_event = on_event
        self._client_name = client_name
        self._client_version = client_version
        self._next_id = 0
        self._pending = {}
        self._permission_handler = None
        self._closed = False
        self._agent_capabilities = {}

    # -- public surface -----------------------------------------------------

    def set_permission_handler(self, fn):
        """Install ``fn(request_dict) -> awaitable[option_id | None]``."""
        self._permission_handler = fn

    async def initialize(self):
        """Negotiate protocol v1; return the agent's capabilities (or {})."""
        result = await self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {
                # Advertise no fs/terminal: the agent uses its own tools and we
                # never answer fs/* or terminal/* requests (they get -32601).
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
            },
            "clientInfo": {
                "name": self._client_name,
                "version": self._client_version,
            },
        })
        if isinstance(result, dict):
            caps = result.get("agentCapabilities")
            self._agent_capabilities = caps if isinstance(caps, dict) else {}
        else:
            self._agent_capabilities = {}
        return self._agent_capabilities

    async def new_session_full(self, cwd, mcp_servers=None, meta=None):
        """Create a session and return the full ``session/new`` result."""
        params = {"cwd": cwd, "mcpServers": list(mcp_servers or [])}
        if isinstance(meta, dict):
            params["_meta"] = meta
        result = await self._request("session/new", params)
        if not isinstance(result, dict):
            raise AcpError("session/new returned no result")
        return result

    async def new_session(self, cwd, mcp_servers=None, meta=None):
        """Create a session and return its ``sessionId``."""
        result = await self.new_session_full(cwd, mcp_servers, meta=meta)
        sid = result.get("sessionId")
        if sid:
            return sid
        raise AcpError("session/new returned no sessionId")

    async def set_mode(self, session_id, mode_id):
        """Set the session permission mode (e.g. ``default`` / ``bypassPermissions``)."""
        return await self._request("session/set_mode", {
            "sessionId": session_id,
            "modeId": mode_id,
        })

    async def set_config_option(self, session_id, config_id, value):
        """Set one session config option (e.g. the model). Returns the result."""
        return await self._request("session/set_config_option", {
            "sessionId": session_id,
            "configId": config_id,
            "value": value,
        })

    async def load_session(self, session_id, cwd, mcp_servers=None):
        """Resume an existing session; return its id (or None if not returned)."""
        result = await self._request("session/load", {
            "sessionId": session_id,
            "cwd": cwd,
            "mcpServers": list(mcp_servers or []),
        })
        if isinstance(result, dict):
            return result.get("sessionId") or session_id
        return session_id if result is not None else None

    async def set_model(self, session_id, model_id):
        """Legacy ACP model selection (Kiro v2 and similar)."""
        await self._request("session/set_model", {
            "sessionId": session_id, "modelId": str(model_id)})

    async def prompt(self, session_id, text, *, idempotency_key="", images=None):
        """Send a turn; resolves when the matching prompt response arrives.

        ``images`` is a list of ``{mimeType, data}`` base64 blocks. Claude's
        ACP adapter maps them to native Messages API image blocks.
        """
        content = [{"type": "text", "text": text}]
        for im in images or []:
            if not isinstance(im, dict):
                continue
            data = str(im.get("data") or "")
            mime = str(im.get("mimeType") or im.get("mime_type") or "")
            if data and mime:
                content.append({"type": "image", "mimeType": mime,
                                "data": data})
        params = {"sessionId": session_id, "prompt": content}
        if idempotency_key:
            params["_meta"] = {"idempotencyKey": idempotency_key}
        result = await self._request("session/prompt", params)
        if isinstance(result, dict):
            meta = result.get("_meta")
            if isinstance(meta, dict):
                for event in map_session_update({
                    "sessionUpdate": "usage_update",
                    "used": None, "size": None, "_meta": meta,
                }):
                    await self._emit(event)

    async def cancel(self, session_id):
        """Ask the agent to cancel a running turn; resolves on response/failure."""
        await self._request("session/cancel", {"sessionId": session_id})

    async def respond_permission(self, request_id, option_id):
        """Answer an agent ``session/request_permission`` request."""
        if option_id is None:
            result = {"outcome": {"outcome": "cancelled"}}
        else:
            result = {"outcome": {"outcome": "selected", "optionId": option_id}}
        await self._send({"jsonrpc": "2.0", "id": request_id, "result": result})

    async def close(self):
        """Close the session, failing every still-pending request with AcpError."""
        self._closed = True
        pending = list(self._pending.values())
        self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(AcpError("ACP session closed", None))

    # -- inbound frames -----------------------------------------------------

    async def handle_frame(self, frame):
        """Route one inbound JSON-RPC frame: result, error, notification, request."""
        if not isinstance(frame, dict):
            return

        method = frame.get("method")
        if method is not None:
            if "id" in frame and frame.get("id") is not None:
                await self._handle_request(frame)
            else:
                await self._handle_notification(frame)
            return

        if "id" in frame:
            self._resolve_response(frame)

    # -- internals ----------------------------------------------------------

    def _new_id(self):
        self._next_id += 1
        return self._next_id

    async def _request(self, method, params):
        if self._closed:
            raise AcpError("ACP session closed", None)
        req_id = self._new_id()
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._send({
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": params,
            })
        except Exception:
            self._pending.pop(req_id, None)
            if not fut.done():
                fut.cancel()
            raise
        try:
            return await fut
        finally:
            self._pending.pop(req_id, None)

    def _resolve_response(self, frame):
        req_id = frame.get("id")
        fut = self._pending.get(req_id)
        if fut is None or fut.done():
            return
        if "error" in frame and frame.get("error") is not None:
            err = frame.get("error") or {}
            if isinstance(err, dict):
                message = err.get("message") or "ACP request failed"
                code = err.get("code")
            else:
                message = str(err)
                code = None
            fut.set_exception(AcpError(message, code))
            return
        fut.set_result(frame.get("result"))

    async def _handle_notification(self, frame):
        method = frame.get("method")
        if method != "session/update":
            return
        params = frame.get("params")
        if not isinstance(params, dict):
            return
        update = params.get("update", params)
        for event in map_session_update(update):
            await self._emit(event)

    async def _handle_request(self, frame):
        method = frame.get("method") or ""
        req_id = frame.get("id")
        params = frame.get("params") or {}

        if method == "session/request_permission":
            option_id = None
            handler = self._permission_handler
            if handler is not None:
                try:
                    outcome = handler(params)
                    if inspect.isawaitable(outcome):
                        outcome = await outcome
                    if outcome is not None:
                        option_id = outcome
                except Exception:
                    # A failing approval surface must fail closed, not crash the
                    # frame reader. Cancelling the permission is the safe answer.
                    option_id = None
            await self.respond_permission(req_id, option_id)
            return

        # fs/*, terminal/*, and anything else: we advertised no such capability.
        await self._send({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": _METHOD_NOT_FOUND,
                "message": f"Method not found: {method}",
            },
        })

    async def _emit(self, event):
        if self._on_event is None:
            return
        try:
            result = self._on_event(event)
            if inspect.isawaitable(result):
                await result
        except Exception:
            # Event delivery must never break frame processing.
            pass
