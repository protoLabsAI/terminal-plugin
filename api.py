"""Terminal HTTP + WebSocket — the view page and the PTY bridge.

ONE router on the PUBLIC ``/plugins/terminal`` prefix (the page is an iframe load that
can't carry a bearer). The WebSocket verifies the operator bearer ITSELF against the
host's configured token (``auth.token`` / ``A2A_AUTH_TOKEN``) — a browser WS can't set an
Authorization header. When the host has no bearer set (loopback dev) the WS is open on
the bound interface and a warning fires.

AUTH is the FIRST message, not the URL: a ``?token=`` rides in access logs, browser
history and proxies (the view bridge's own rule is "never a token in the URL"). The
socket is accepted, then must send ``{type:"auth", ticket|token, session?, cols?, rows?}``
within ``AUTH_TIMEOUT`` seconds or it is closed with 4001.

TICKETS are the primary credential. The view first calls ``POST
/api/plugins/terminal/ticket`` — a plain HTTP route under the host's GATED
``/api/plugins/*`` prefix, so the host's operator-bearer middleware authenticates it —
and presents the single-use, ~30 s ticket it gets back. That is what makes the terminal
work on a fleet MEMBER reached through the desktop hub: the hub authenticates the HTTP
call and swaps the operator bearer for the fleet service token the member expects
(ADR 0089), whereas an in-band operator ``token`` would reach the member unswapped and
never match its (fleet) bearer. The ``token`` path stays for direct connections and
older views.

SESSIONS outlive the socket (see ``sessions.py``): ``auth.session`` reattaches to a
live shell (replaying its buffered output); none/unknown spawns a new one. A dropped
socket only detaches; ``{type:"close"}`` kills the shell.

Control frames are JSON. An auth request with output="binary-v1" opts into UTF-8
binary output and cumulative {type:"ack", bytes} for this connection. An optional
offset is the session byte cursor already held by this xterm. The connected frame
gives the starting offset and continued=true when its existing state is usable.
The optional launch ID lets a remounted view recover a shell created before the
original view received its session ID. It never replaces authentication.

Frame types and fields (legacy clients still receive JSON data):
  client → server: {auth, ticket|token, session?, launch?, output?, offset?, cols?, rows?, cwd_from?}
                   {ack, bytes} · {input, data} · {resize, cols, rows} · {ping} · {focus} · {close}
  server → client: {connected, session, shell, cwd, resumed, output?, offset?, continued?, name, origin, label, notice?}
                   binary UTF-8 bytes or {data, data} · {exit, exitCode, error?}
                   {detached, reason} · {error, message} · {pong}
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from fastapi import Request, WebSocket  # module-level so route annotations resolve

from .procinfo import cwd_of
from .pty_session import display_path, resolve_cwd
from .sessions import HIGH_WATER, MANAGER, SessionLimitError, Viewer
from .view import PAGE

log = logging.getLogger("protoagent.plugins.terminal")

AUTH_TIMEOUT = 10.0  # seconds a fresh socket has to send its auth frame

# Config defaults — mirror protoagent.plugin.yaml's ``config:`` block.
DEFAULTS = {
    "shell": "",
    "cwd": "",
    "scrollback": 5000,
    "scroll_sensitivity": 2,
    "fast_scroll_sensitivity": 5,
    "font_size": 13,
    "keep_alive_minutes": 30,
    "max_sessions": 12,
    "login_shell": True,
    "font_family": "",
    "cursor_style": "block",
    "option_as_meta": False,
    "copy_on_select": False,
    "agent_access": "run",
}
AGENT_ACCESS = ("off", "read", "run")
CURSOR_STYLES = ("block", "bar", "underline")

# Static files served locally (offline — no CDN), WHITELISTED by name → (dir, media type):
# the vendored xterm bundles + the view's own ES modules. No path ever reaches the disk
# unless it is a key here, so traversal shapes simply 404.
_ROOT = Path(__file__).resolve().parent
_JS = "text/javascript"
_STATIC = {
    "xterm.js": (_ROOT / "vendor", _JS),
    "xterm.css": (_ROOT / "vendor", "text/css"),
    "addon-fit.js": (_ROOT / "vendor", _JS),
    "addon-web-links.js": (_ROOT / "vendor", _JS),
    "addon-canvas.js": (_ROOT / "vendor", _JS),
    "addon-webgl.js": (_ROOT / "vendor", _JS),
    "addon-search.js": (_ROOT / "vendor", _JS),
    "addon-unicode11.js": (_ROOT / "vendor", _JS),
    "terminal.js": (_ROOT / "web", _JS),
    "logic.js": (_ROOT / "web", _JS),
    "layout.js": (_ROOT / "web", _JS),
}


def expected_token() -> str:
    """The operator bearer a WS must match — the host's configured token. Lazy host
    import so the suite stays host-free; falls back to the ``A2A_AUTH_TOKEN`` env."""
    tok = ""
    try:
        from runtime.state import STATE

        if STATE.graph_config is not None:
            tok = getattr(STATE.graph_config, "auth_token", "") or ""
    except Exception:  # noqa: BLE001 — no host (tests) → fall through to the env
        tok = ""
    return (tok or os.environ.get("A2A_AUTH_TOKEN", "")).strip()


def verify_token(expected: str, provided: str) -> bool:
    """May this WS connect? No host token configured ⇒ open (loopback dev). Otherwise
    the provided ``?token=`` must match the operator bearer (constant-time compare)."""
    if not expected:
        return True
    return bool(provided) and hmac.compare_digest(expected, provided)


# ── single-use WS tickets ────────────────────────────────────────────────────────
# Minted only by the gated HTTP route, so holding one proves the caller cleared the
# host's operator gate. In-process, short-lived, burned on first use — a ticket that
# leaks anywhere is near-worthless. Never logged.
TICKET_TTL = 30.0


@dataclass(frozen=True)
class _Ticket:
    expires: float
    device_id: str | None


_tickets: dict[str, _Ticket] = {}


def _prune_tickets(now: float) -> None:
    for k in [k for k, record in _tickets.items() if record.expires <= now]:
        _tickets.pop(k, None)


def mint_ticket(device_id: str | None = None) -> str:
    """Issue a random single-use ticket, good for ``TICKET_TTL`` seconds."""
    now = time.monotonic()
    _prune_tickets(now)
    t = secrets.token_urlsafe(32)
    _tickets[t] = _Ticket(now + TICKET_TTL, device_id)
    return t


def _consume_ticket(ticket: str) -> _Ticket | None:
    """Atomically burn a ticket and return its trusted identity only while valid."""
    if not ticket or not isinstance(ticket, str):
        return None
    now = time.monotonic()
    record = _tickets.pop(ticket, None)
    _prune_tickets(now)
    return record if record is not None and record.expires > now else None


def consume_ticket(ticket: str) -> bool:
    """Validate + burn a ticket. False if missing, unknown, replayed or expired."""
    return _consume_ticket(ticket) is not None


def authorized(hello: dict | None, ws: WebSocket | None = None) -> bool:
    """Consume a ticket and bind its minter, or use the existing operator fallback."""
    if hello is None:
        return False
    ticket = hello.get("ticket")
    record = _consume_ticket(str(ticket)) if ticket else None
    if record is not None:
        if record.device_id and ws is not None:
            from a2a_impl.socket_guard import bind_device

            bind_device(ws, record.device_id)
        return True
    return verify_token(expected_token(), str(hello.get("token") or ""))


def scrub_keys() -> list[str]:
    """Host secrets to strip from the child shell's env so they don't leak into it."""
    agent = os.environ.get("AGENT_NAME", "protoagent").upper()
    return [f"{agent}_API_KEY", "A2A_AUTH_TOKEN", "WORKSTATION_API_KEY", "WORKSPACE_API_KEY", "WORKSTACEAN_API_KEY"]


def _num(value, default, lo, hi, *, allow_float=False):
    try:
        n = float(value) if allow_float else int(value)
        if allow_float and not math.isfinite(n):
            return default
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def access_level(value) -> str:
    """The agent's access. Unset means the default; anything unrecognised means "off".

    ``agent_access: off`` without quotes is the YAML boolean False, and protoAgent up to
    0.274.1 also saved it that way from Settings. This used to fall back to "run", so turning
    access off left the agent able to run commands."""
    if value is None or value == "":
        return DEFAULTS["agent_access"]
    level = str(value).strip().lower()
    return level if level in AGENT_ACCESS else "off"


def resolve(cfg: dict | None) -> dict:
    """The effective config: defaults, overlaid with the set (non-blank) values, with
    the numbers clamped to sane ranges."""
    raw = {**DEFAULTS, **{k: v for k, v in (cfg or {}).items() if v not in (None, "")}}
    return {
        "shell": str(raw["shell"] or ""),
        "cwd": str(raw["cwd"] or ""),
        "scrollback": _num(raw["scrollback"], DEFAULTS["scrollback"], 100, 200_000),
        "scroll_sensitivity": _num(
            raw["scroll_sensitivity"], DEFAULTS["scroll_sensitivity"], 0.25, 10, allow_float=True
        ),
        "fast_scroll_sensitivity": _num(
            raw["fast_scroll_sensitivity"], DEFAULTS["fast_scroll_sensitivity"], 1, 20, allow_float=True
        ),
        "font_size": _num(raw["font_size"], DEFAULTS["font_size"], 8, 32),
        "keep_alive_minutes": _num(raw["keep_alive_minutes"], DEFAULTS["keep_alive_minutes"], 0, 7 * 24 * 60),
        "max_sessions": _num(raw["max_sessions"], DEFAULTS["max_sessions"], 1, 64),
        "login_shell": _bool(raw["login_shell"]),
        "font_family": str(raw["font_family"] or "").strip(),
        "cursor_style": raw["cursor_style"] if raw["cursor_style"] in CURSOR_STYLES else DEFAULTS["cursor_style"],
        "option_as_meta": _bool(raw["option_as_meta"]),
        "copy_on_select": _bool(raw["copy_on_select"]),
        "agent_access": access_level(raw["agent_access"]),
    }


def _bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def render_page(cfg: dict) -> str:
    """The view page with the client-side config baked in, so a Settings change shows up
    on the next view load."""
    client = {
        "fontSize": cfg["font_size"],
        "scrollback": cfg["scrollback"],
        "scrollSensitivity": cfg["scroll_sensitivity"],
        "fastScrollSensitivity": cfg["fast_scroll_sensitivity"],
        "fontFamily": cfg["font_family"],
        "cursorStyle": cfg["cursor_style"],
        "optionAsMeta": cfg["option_as_meta"],
        "copyOnSelect": cfg["copy_on_select"],
        # Where a new tab's shell will start, as its label from the first frame — so a new
        # tab reads "~" at once instead of flashing "Terminal N" until the shell titles it.
        "startDir": display_path(resolve_cwd(cfg["cwd"])[0]),
    }
    # json.dumps output is safe inside <script> once "</" can't close the tag.
    return PAGE.replace("__TERMINAL_CONFIG__", json.dumps(client).replace("</", "<\\/"))


def build_router(cfg):
    """The public router. ``cfg`` is the config dict, or a zero-arg callable returning
    it (``registry.live_config``) so Settings edits apply without a restart."""
    from fastapi import APIRouter, HTTPException
    from fastapi.responses import FileResponse, HTMLResponse

    router = APIRouter()
    current = cfg if callable(cfg) else (lambda: cfg)

    def conf() -> dict:
        try:
            return resolve(current())
        except Exception:  # noqa: BLE001 — a broken config read must not take the terminal down
            log.warning("[terminal] reading config failed; using defaults", exc_info=True)
            return resolve({})

    @router.get("/view", response_class=HTMLResponse)
    async def _view():
        return HTMLResponse(render_page(conf()), headers={"Cache-Control": "no-store"})

    @router.get("/static/{name}")
    async def _static(name: str):
        # Whitelisted by name — no path traversal. `no-cache` = revalidate every load
        # (cheap: FileResponse sends ETag/Last-Modified), so a plugin upgrade never runs
        # stale JS against a new server.
        entry = _STATIC.get(name)
        if entry is None or not (entry[0] / name).is_file():
            raise HTTPException(404)
        return FileResponse(entry[0] / name, media_type=entry[1], headers={"Cache-Control": "no-cache"})

    @router.websocket("/ws")
    async def _ws(ws: WebSocket):
        await ws.accept()
        hello = await _receive_auth(ws)
        if not authorized(hello, ws):
            await _safe_send(ws, {"type": "error", "message": "unauthorized"})
            await _safe_close(ws, code=4001)  # bad/missing/replayed ticket or operator bearer
            return
        if not expected_token():
            log.warning(
                "[terminal] WS connected with NO operator bearer set — the shell is open on "
                "the bound interface; set auth.token / A2A_AUTH_TOKEN before exposing it"
            )
        await _bridge(ws, hello, conf)

    return router


def build_api_router():
    """The GATED router — mount under ``/api/plugins/terminal``. The host's operator-bearer
    middleware covers every ``/api/plugins/*`` HTTP route, so only an authenticated
    console (or, on a fleet member, the hub forwarding with the fleet token) reaches it:
    the single-use WS-ticket mint, and the session list a view that loads after a tool
    opened a tab uses to adopt that tab."""
    from fastapi import APIRouter
    from fastapi.responses import JSONResponse

    router = APIRouter()

    @router.post("/ticket")
    async def _ticket(request: Request):
        from a2a_impl.socket_guard import request_device_id

        return JSONResponse(
            {"ticket": mint_ticket(request_device_id(request)), "ttl": TICKET_TTL},
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/sessions")
    async def _sessions():
        return {
            "sessions": [
                {
                    "id": s.id,
                    "name": s.name,
                    "origin": s.origin,
                    "pending_adopt": s.pending_adopt,
                    "attached": s.attached,
                }
                for s in MANAGER.list()
            ]
        }

    return router


async def _receive_auth(ws) -> dict | None:
    """The socket's first frame, if it is a well-formed auth frame in time."""
    try:
        msg = json.loads(await asyncio.wait_for(ws.receive_text(), AUTH_TIMEOUT))
    except Exception:  # noqa: BLE001 — timeout, disconnect, junk → unauthenticated
        return None
    return msg if isinstance(msg, dict) and msg.get("type") == "auth" else None


async def _bridge(ws, hello: dict, conf) -> None:
    """Attach a WebSocket to a session (existing by id, else a fresh shell) for the
    socket's lifetime. Disconnecting detaches; ``{type:"close"}`` kills the shell."""
    from fastapi import WebSocketDisconnect

    cfg = conf()
    requested = str(hello.get("session") or "")
    launch = hello.get("launch")
    if requested or not isinstance(launch, str) or len(launch) != 40 or not launch.startswith("pending:"):
        launch = ""
    cwd = cfg["cwd"]
    here = ""
    sess = MANAGER.get(requested)
    if sess is not None and sess.pty.pid:
        here = await asyncio.to_thread(cwd_of, sess.pty.pid)
    elif sess is None:
        # New tabs and splits inherit the source shell's live working directory.
        source = MANAGER.get(str(hello.get("cwd_from") or ""))
        if source is not None and source.pty.pid:
            parent_cwd = await asyncio.to_thread(cwd_of, source.pty.pid)
            if parent_cwd and os.path.isdir(parent_cwd):
                cwd = parent_cwd
    # Resolve after all awaits. The reaper may have removed the old shell, or
    # another socket may have completed the same launch before its view vanished.
    sess = MANAGER.get(requested)
    if launch:
        sess = next((s for s in MANAGER.list() if s.launch == launch), None)
    resumed = sess is not None
    if sess is None:
        here = ""
        try:
            sess = MANAGER.create(
                shell=cfg["shell"],
                cwd=cwd,
                login=cfg["login_shell"],
                cols=_num(hello.get("cols"), 80, 1, 1000),
                rows=_num(hello.get("rows"), 24, 1, 1000),
                scrub_env=scrub_keys(),
                max_sessions=cfg["max_sessions"],
            )
            sess.launch = launch
        except SessionLimitError as exc:
            await _safe_send(ws, {"type": "error", "message": str(exc)})
            await _safe_close(ws)
            return
        except Exception as exc:  # noqa: BLE001
            await _safe_send(ws, {"type": "exit", "exitCode": 1, "error": f"failed to start shell: {exc}"})
            await _safe_close(ws)
            return

    MANAGER.ensure_reaper(lambda: conf()["keep_alive_minutes"] * 60)
    queue = Viewer(binary=hello.get("output") == "binary-v1")
    sess.attach(queue, resumed=resumed, label=display_path(here) if here else "", offset=hello.get("offset"))
    writer = asyncio.create_task(_write_out(ws, queue))
    killed = False
    try:
        while not writer.done():
            msg = json.loads(await ws.receive_text())
            if queue.released or not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if kind == "input":
                data = msg.get("data")
                if isinstance(data, str):  # anything else is a malformed frame — ignore it
                    sess.write(data)
            elif kind == "ack":
                queue.acknowledge(msg.get("bytes"))
            elif kind == "resize":
                sess.resize(_num(msg.get("cols"), 80, 1, 1000), _num(msg.get("rows"), 24, 1, 1000))
            elif kind == "ping" and queue.qsize() < HIGH_WATER:
                queue.put_nowait({"type": "pong"})
            elif kind == "focus":
                # The view is showing this tab — "active" for the agent's terminal_read.
                sess.focused_at = time.monotonic()
            elif kind == "close":
                killed = True
                break
    except (WebSocketDisconnect, json.JSONDecodeError, RuntimeError):
        pass
    except Exception:  # noqa: BLE001
        log.warning("[terminal] WS bridge error", exc_info=True)
    finally:
        writer.cancel()
        try:
            await writer  # let it finish unwinding before the shell (and its fd) go away
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        still_ours = sess.detach(queue)
        # Re-read keep-alive NOW, not at connect: a Settings change made while this tab
        # was open must govern what its disconnect does.
        if still_ours and (killed or sess.expired(time.monotonic(), conf()["keep_alive_minutes"] * 60)):
            await MANAGER.close(sess.id)
        await _safe_close(ws)


async def _write_out(ws, queue: Viewer) -> None:
    """Drain a viewer queue onto its socket. Ends (closing the socket) after an
    ``exit`` or ``detached`` frame — the session is over or moved elsewhere."""
    while True:
        msg = await queue.get()
        try:
            if queue.released and msg["type"] != "detached":
                continue
            if queue.binary and msg["type"] == "data":
                async for frame in queue.frames(msg["data"]):
                    await ws.send_bytes(frame)
            else:
                await ws.send_text(json.dumps(msg))
        except Exception:  # noqa: BLE001 — socket gone; the receive loop sees the disconnect
            return
        if msg.get("type") in ("exit", "detached"):
            await _safe_close(ws)
            return


async def _safe_send(ws, obj: dict) -> None:
    try:
        await ws.send_text(json.dumps(obj))
    except Exception:  # noqa: BLE001
        pass


async def _safe_close(ws, code: int = 1000) -> None:
    try:
        await ws.close(code=code)
    except Exception:  # noqa: BLE001
        pass
