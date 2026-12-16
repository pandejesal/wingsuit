"""Freefall MCP tools. The app is the only live input backend."""

import asyncio
import hmac
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.types import ImageContent, TextContent
from starlette.responses import Response
from pydantic import BaseModel, Field

from ..config import load_config
from ..server import Session, socket_path

Mode = Literal["dry-run", "background", "drive", "guide"]


def _localize_decider_if_key_missing(cfg) -> None:
    """MCP-path decider rewrite (cli.py serve_notes / _vendor_has_key
    precedent): when the configured decider's vendor key is missing, fall
    back to the offline ``local`` checker and say so on stderr (stdout is
    the MCP pipe). Guarded: any failure leaves cfg untouched."""
    try:
        decider = getattr(cfg, "decider", None)
        if not decider or decider == "local":
            return
        from ..cli import _vendor_has_key

        if _vendor_has_key(cfg, decider):
            return
        cfg.decider = "local"
        print(
            f"freefall mcp: safety checker {decider} has no key, "
            "using the offline 'local' checker",
            file=sys.stderr,
            flush=True,
        )
    except Exception:
        return


class LocalHTTP(FastMCP):
    def streamable_http_app(self):
        token = os.environ.get("FREEFALL_MCP_TOKEN", "")
        if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("Set FREEFALL_MCP_TOKEN to a random token (32+ printable ASCII characters, no spaces)")
        expected = ("Bearer " + token).encode()
        app = super().streamable_http_app()

        def authenticate(next_app):
            async def handle(scope, receive, send):
                if scope["type"] == "http":
                    values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
                    if len(values) != 1 or not hmac.compare_digest(values[0], expected):
                        return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
                await next_app(scope, receive, send)
            return handle

        app.add_middleware(authenticate)
        return app


class Decision(BaseModel):
    name: str
    kind: Literal["predicate", "choice", "score"]
    instructions: str
    options: list[str] | None = None
    levels: int | None = Field(None, ge=2, le=10)


class Bridge:
    # Bound on the brain's reply to one control request. Must outlast a
    # single app confirmation wait (60s, server/dispatch.py) and matches
    # the Node desktop bridge's per-call timeout — a stale endpoint that
    # accepts the connection but never replies must not hang forever.
    response_timeout_s = 120.0

    def __init__(self):
        self.local = None

    async def close(self):
        if self.local:
            await self.local.close()
            self.local = None

    @staticmethod
    async def _open_windows(path):
        """(reader, writer, token) for the brain's loopback control port, or
        None when no brain is running (missing, stale or malformed endpoint)."""
        try:
            endpoint = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(endpoint, dict):
                return None
            port, token = endpoint["port"], endpoint["token"]
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                return None
            if not isinstance(token, str):
                return None
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port, limit=16 << 20), 5
            )
        except (OSError, ValueError, KeyError, TypeError, TimeoutError):
            return None
        return reader, writer, token

    async def call(self, op, **args):
        path = socket_path(int(os.getenv("FREEFALL_PORT", "8765")))
        conn = None
        if sys.platform == "win32":
            conn = await self._open_windows(path)
        else:
            try:
                reader, writer = await asyncio.open_unix_connection(path, limit=16 << 20)
                conn = reader, writer, None
            except (FileNotFoundError, ConnectionRefusedError):
                pass
        if conn is not None:
            reader, writer, token = conn
            request = dict(op=op, **args)
            if token is not None:
                request["token"] = token
            response = None
            try:
                writer.write(json.dumps(request).encode() + b"\n")
                await writer.drain()
                response = json.loads(
                    await asyncio.wait_for(reader.readline(), self.response_timeout_s)
                )
            except TimeoutError:
                # Stale endpoint: connected but never replied. Fall back to
                # the local session below instead of hanging unbounded.
                print(
                    f"freefall bridge: no reply from brain endpoint for {op!r} "
                    f"within {self.response_timeout_s:g}s; using local session",
                    file=sys.stderr,
                    flush=True,
                )
            finally:
                writer.close()
            if response is not None:
                if token is not None and response.get("error") == "unauthorized":
                    # Endpoint file from an older run: use the local session.
                    # Log to stderr only — stdout is the MCP pipe.
                    print(
                        f"freefall bridge: brain endpoint unauthorized for {op!r}; "
                        "using local session",
                        file=sys.stderr,
                        flush=True,
                    )
                    response = {}
                elif isinstance(response, dict) and response.get("offline"):
                    print(
                        f"freefall bridge: brain offline for {op!r}; using local session",
                        file=sys.stderr,
                        flush=True,
                    )
                if "error" in response:
                    raise ValueError(response["error"])
                if "value" in response:
                    await self.close()
                    return response["value"]
        if not self.local:
            # Honor FREEFALL_CONFIG (the CLI --config flag sets it for the
            # MCP build): pass the explicit path only when set, so default
            # config discovery is unchanged when it is not.
            config_path = os.environ.get("FREEFALL_CONFIG")
            cfg = load_config(config_path) if config_path else load_config()
            # build() itself never loads config (the local Session is lazy,
            # created here), so the decider rewrite lives at this sole
            # MCP-path load_config site.
            _localize_decider_if_key_missing(cfg)
            self.local = Session(cfg)
        return await self.local.call(op, **args)


def build(bridge=None, host="127.0.0.1", port=8766, *, http=False):
    bridge = bridge or Bridge()

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            await bridge.close()

    # Resolve the SDK lifespan forward reference before settings validation.
    Settings.model_rebuild()
    server = LocalHTTP if http else FastMCP
    m = server(
        "freefall",
        host=host,
        port=port,
        stateless_http=http,
        lifespan=None if http else lifespan,
    )

    @m.tool()
    async def freefall_observe():
        """Return the latest JPEG, frame sequence, mode, label and task states."""
        data = await bridge.call("observe")
        jpeg = data.pop("jpeg")
        return [
            TextContent(type="text", text=json.dumps(data)),
            ImageContent(type="image", data=jpeg, mimeType="image/jpeg"),
        ]

    @m.tool()
    async def freefall_run_task(
        text: str,
        mode: Mode | None = None,
        provider: str | None = None,
        decider: str | None = None,
    ) -> dict:
        """Start a task in `mode`, or in the app's current mode (Background by default; dry-run
        without the app). Poll freefall_task_status with task_id. Drive needs explicit app consent."""
        return await bridge.call(
            "run_task", text=text, mode=mode, provider=provider, decider=decider
        )

    @m.tool()
    async def freefall_task_status(id: int) -> dict:
        """Look up one task by numeric ID, including notes and completion state."""
        return await bridge.call("task_status", id=id)

    @m.tool()
    async def freefall_tasks() -> list[dict]:
        """List this session's active, queued, done and stopped tasks."""
        return await bridge.call("tasks")

    @m.tool()
    async def freefall_act(
        lines: list[str],
        confirmed: list[int] | None = None,
        expected_seq: int | None = None,
    ) -> list[str]:
        """Run validated command lines in order through safety in the current mode. Coordinates are JPEG pixels.
        `confirmed` holds 0-based line indices the caller pre-confirmed (T1:
        those lines skip the confirm ask; unconfirmed confirm-lines deny).
        `expected_seq` refuses the batch when the newest frame seq differs.
        """
        kwargs = {}
        if confirmed is not None:
            kwargs["confirmed"] = confirmed
        if expected_seq is not None:
            kwargs["expected_seq"] = expected_seq
        try:
            return await bridge.call("act", lines=lines, **kwargs)
        except ValueError as exc:
            # T1 stale-frame / line-cap refusals become structured error
            # text in the usual per-line list shape instead of a tool
            # exception; every other ValueError propagates unchanged.
            msg = str(exc)
            if "stale frame" in msg or "too many lines" in msg:
                return [f"(error: {msg})"]
            raise

    @m.tool()
    async def freefall_point(instruction: str) -> list[str]:
        """Hand one short mouse step, e.g. 'Click the "Apply" button', to the pointer lane (Dexter).
        Its clicks, moves and scrolls run through safety in the current mode. Needs FREEFALL_POINTER
        and a client capturing one target app."""
        quoted = instruction.replace("\\", "\\\\").replace('"', '\\"')
        return await bridge.call("act", lines=[f'point "{quoted}"'])

    @m.tool()
    async def freefall_decide(questions: list[Decision]) -> list[dict]:
        """Ask predicate, choice (options) or score (levels) questions about the screen without acting."""
        return await bridge.call(
            "decide", questions=[q.model_dump() for q in questions]
        )

    @m.tool()
    async def freefall_stop() -> dict:
        """Cancel the current task and pending commands. A fresh frame is required to resume."""
        return await bridge.call("stop")

    @m.tool()
    async def freefall_set_mode(mode: Mode) -> dict:
        """Select a supported input mode while idle. Only the app can grant drive consent."""
        return await bridge.call("set_mode", mode=mode)

    return m


def run(http):
    if not http:
        return build().run()
    host, port = http.rsplit(":", 1)
    if host != "127.0.0.1":
        raise ValueError("MCP HTTP requires 127.0.0.1")

    async def serve_http():
        # A shared local brain must survive individual stateless HTTP requests.
        bridge = Bridge()
        try:
            await build(bridge, host, int(port), http=True).run_streamable_http_async()
        finally:
            await bridge.close()

    asyncio.run(serve_http())
