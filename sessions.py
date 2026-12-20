"""Persistent terminal sessions — a shell outlives the WebSocket that opened it.

Before v0.5.0 a PTY lived exactly as long as its WebSocket, so anything that dropped
the socket — switching rail views, a reload, a network blip — killed the shell and
whatever was running in it. Now the ``SessionManager`` owns the PTYs:

- Each ``Session`` runs its OWN output pump (independent of any socket) into a bounded
  replay buffer, so output produced while nobody is watching is kept.
- A WebSocket *attaches* to a session (new, or an existing one by id). Attaching
  replays the buffer, then streams live. One viewer at a time — a second attach takes
  the session over and the first socket is told it was detached.
- A socket dropping only *detaches*. The shell keeps running; after
  ``keep_alive`` seconds with no viewer it is reaped. ``keep_alive=0`` restores the
  old behaviour (kill on disconnect).
- An explicit close (the tab's ×) kills the shell at once.

Ordering: a viewer is an ``asyncio.Queue`` drained by the socket's writer task.
``attach`` enqueues the replay and installs the queue in one synchronous step, and
the pump only ever enqueues, so replay-then-live can never interleave or drop output.
"""

from __future__ import annotations

import asyncio
import codecs
import concurrent.futures
import logging
import secrets
import time
from collections import deque
from contextlib import contextmanager

from .pty_session import display_path, open_session
from .textutil import alt_screen_after

log = logging.getLogger("protoagent.plugins.terminal")

DEFAULT_BUFFER_CHARS = 256 * 1024  # replay buffer per session (decoded text)
HIGH_WATER = 4  # frames queued for a viewer before the pump stops reading the PTY
REDRAW_NUDGE = 0.05  # seconds between the two halves of a resume redraw nudge


class Viewer(asyncio.Queue):
    """One attachment. Wake the PTY pump as soon as the writer makes room.
    Binary viewers also bound bytes sent but not yet parsed by xterm."""

    WINDOW = 128 * 1024
    FRAME = 32 * 1024

    def __init__(self, *, binary=False):
        super().__init__()
        self.binary = binary
        self.released = False
        self._room = asyncio.Event()
        self._credit = asyncio.Event()
        self._acked = self._sent = 0

    def release(self):
        self.released = True
        self._room.set()
        self._credit.set()

    def get_nowait(self):
        item = super().get_nowait()
        self._room.set()
        return item

    async def wait_for_room(self):
        while not self.released and self.qsize() >= HIGH_WATER:
            self._room.clear()
            await self._room.wait()

    def acknowledge(self, total):
        if type(total) is int and self._acked < total <= self._sent:
            self._acked = total
            self._credit.set()

    async def frames(self, data):
        """Split even a large replay into frames within this socket's credit."""
        start = 0
        while start < len(data) and not self.released:
            available = self.WINDOW - (self._sent - self._acked)
            if not available:
                self._credit.clear()
                await self._credit.wait()
                continue
            frame = data[start : start + min(available, self.FRAME)]
            self._sent += len(frame)
            start += len(frame)
            yield frame


class SessionLimitError(Exception):
    """Too many live sessions — refuse to spawn another shell."""


class Session:
    """One live shell + its replay buffer + (at most) one attached viewer."""

    def __init__(
        self,
        sid: str,
        pty,
        *,
        buffer_chars: int = DEFAULT_BUFFER_CHARS,
        name: str = "",
        origin: str = "operator",
        pending_adopt: bool = False,
    ):
        self.id = sid
        self.launch = ""  # view's creation request ID, retained only with this session
        self.pty = pty
        self.name = name  # a tab name the SERVER chose (agent tabs); "" = the view names it
        self.origin = origin  # "operator" (a view's + / ⌘T) or "agent" (a tool opened it)
        # Opened by a tool while no view held it: the next view to load (or the live one,
        # via the session_opened event) should add a tab for it. Cleared on first attach.
        self.pending_adopt = pending_adopt
        self._tool_users = 0
        self.focused_at = 0.0  # monotonic time a view last showed this tab (0 = never)
        self.emitted = 0  # total chars ever emitted — a cursor for "output since X"
        self._emitted_bytes = 0  # UTF-8 cursor for incremental socket resumption
        self._escape_tail = ""
        self._redraw_timer: asyncio.TimerHandle | None = None
        self.alt_screen = False  # a full-screen program (vim, less, htop) is up
        self.detached_at: float | None = time.monotonic()  # no viewer yet
        self.exit_code: int | None = None
        self.exited = False
        self._buffer: deque[str] = deque()
        self._head = 0  # consumed prefix of the leftmost chunk
        self._buffered = 0
        self._buffer_chars = max(1024, int(buffer_chars))
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._viewer: Viewer | None = None
        self._pump: asyncio.Task | None = None
        self._redraw_pending = False
        # busy_probe() runs foreground_pgid() (tcgetpgrp) here, NOT on the loop's shared
        # default executor. tcgetpgrp can block when the line discipline is held; on a
        # dedicated single-worker pool a wedged probe strands only THIS session's one
        # thread, where asyncio.to_thread would leak a shared-pool worker on every ~0.6s
        # probe until the pool is exhausted and other tabs' probes — plus the host's own
        # to_thread/DNS — starve (same reasoning as PtySession._reads). Lazy; closed in
        # aclose().
        self._probes: concurrent.futures.ThreadPoolExecutor | None = None

    @property
    def shell(self) -> str:
        return self.pty.shell

    @property
    def cwd(self) -> str:
        return self.pty.cwd

    @property
    def attached(self) -> bool:
        return self._viewer is not None

    # ── output ───────────────────────────────────────────────────────────────────
    def start_pump(self, on_exit) -> None:
        self._pump = asyncio.create_task(self._run_pump(on_exit))

    async def _run_pump(self, on_exit) -> None:
        # Shell output → buffer + the attached viewer, until EOF (the child exited).
        try:
            while True:
                chunk = await self.pty.read()
                if not chunk:
                    break
                # Incremental decode: a multi-byte char split across two reads must not
                # turn into two U+FFFD replacement glyphs.
                self._emit(self._decoder.decode(chunk))
                del chunk  # the next read may wait for the rest of the session
                # Flow control: while the viewer is behind, stop reading. The PTY buffer
                # fills and the program blocks on write — what a real terminal does —
                # instead of an unbounded queue growing under `yes` or a huge `cat`.
                if self._viewer is not None:
                    await self._viewer.wait_for_room()
            self._emit(self._decoder.decode(b"", final=True))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a read failure ends the session like EOF
            log.debug("[terminal] session %s read failed", self.id, exc_info=True)
        code = self.pty.poll()
        self.exit_code = code if code is not None else 0
        self.exited = True
        self._send({"type": "exit", "exitCode": self.exit_code})
        on_exit(self)

    def _emit(self, text: str) -> None:
        if not text:
            return
        self.emitted += len(text)
        encoded = text.encode("utf-8")
        self._emitted_bytes += len(encoded)
        # The longest switch is eight characters. A read can split it anywhere.
        scan = self._escape_tail + text
        if "\x1b[?" in scan:
            self.alt_screen = alt_screen_after(scan, self.alt_screen)
        self._escape_tail = scan[-7:] if "\x1b" in scan[-7:] else ""
        # Coalesce tiny echoes so a long-lived shell cannot retain a deque
        # node and a separate Python string per keystroke.
        if self._buffer and len(self._buffer[-1]) + len(text) <= 1024:
            self._buffer[-1] += text
        else:
            self._buffer.append(text)
        self._buffered += len(text)
        while self._buffered > self._buffer_chars:
            # Keep the exact tail. Discarding whole reads can lose almost the
            # entire history after a large burst followed by a single keystroke.
            remove = min(self._buffered - self._buffer_chars, len(self._buffer[0]) - self._head)
            self._head += remove
            self._buffered -= remove
            if self._head == len(self._buffer[0]):
                self._buffer.popleft()
                self._head = 0
        if self._viewer is not None:
            self._send({"type": "data", "data": encoded if self._viewer.binary else text})

    def _history(self) -> str:
        return "".join(self._buffer)[self._head :]

    def replay(self) -> str:
        """The buffered output. When the buffer has wrapped, start at a line boundary so
        the replay doesn't open mid-escape-sequence."""
        text = self._history()
        if self.emitted > self._buffered:
            nl = text.find("\n")
            if 0 <= nl < len(text) - 1:
                text = text[nl + 1 :]
        return text

    def text_since(self, pos: int) -> tuple[str, bool]:
        """Output emitted after cursor ``pos`` (an earlier ``emitted``), and whether all of
        it is still buffered (False = the start scrolled out of the replay buffer)."""
        want = max(0, self.emitted - pos)
        text = self._history()
        return (text[-want:] if want else ""), want <= len(text)

    def busy(self) -> int | None:
        """The foreground process group when a program other than the shell holds the
        terminal (vim, a build, a REPL), else None. None too when it can't be told."""
        fg = self.pty.foreground_pgid() if hasattr(self.pty, "foreground_pgid") else None
        return fg if fg and self.pty.pid and fg != self.pty.pid else None

    async def busy_probe(self, timeout: float = 0.5) -> tuple[int | None, bool]:
        """Like ``busy()``, but OFF the event loop and bounded. ``foreground_pgid`` reads
        the PTY line discipline (``tcgetpgrp``), which can block when the discipline is
        held — on the loop that would stall every coroutine, so ``terminal_run``'s wait
        could never reach its deadline (terminal-plugin#21). Probe on this session's OWN
        worker thread with a hard ``timeout`` instead.

        Returns ``(fg_pgid, known)``: ``(pgid, True)`` a program other than the shell holds
        the terminal; ``(None, True)`` the shell is at its prompt; ``(None, False)`` the
        state couldn't be read in time — callers treat an unknown state as busy and never
        type blind into the tab.

        The probe runs on a dedicated single-worker executor, NOT ``asyncio.to_thread``
        (the loop's shared default pool). A ``tcgetpgrp`` that never returns then strands
        only this session's one probe thread: ``_wait_for_prompt`` starts a fresh probe
        roughly every 0.6s for up to 300s, so on ``to_thread`` a wedged tab would leak a
        shared-pool worker each time until the pool is exhausted and every other tab's
        probe — plus the host's own ``to_thread`` / DNS calls — starves (the same reasoning
        as ``PtySession._reads``). A later probe fired while that one thread is still wedged
        just queues and times out as ``unknown`` here, which is exactly right: a tab whose
        state we can't read is treated as busy."""
        probe = getattr(self.pty, "foreground_pgid", None)
        if probe is None:  # Windows / no job control — the shell always holds the terminal
            return None, True
        if self._probes is None:
            self._probes = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix=f"terminal-probe-{self.id}")
        loop = asyncio.get_running_loop()
        try:
            fg = await asyncio.wait_for(loop.run_in_executor(self._probes, probe), timeout)
        except Exception:  # noqa: BLE001 — a timeout or a tcgetpgrp error: state unknown
            return None, False
        busy = fg if fg and self.pty.pid and fg != self.pty.pid else None
        return busy, True

    def _send(self, msg: dict) -> None:
        if self._viewer is not None:
            self._viewer.put_nowait(msg)

    # ── viewers ──────────────────────────────────────────────────────────────────
    def attach(self, queue: Viewer, *, resumed: bool, label: str = "", offset: int | None = None) -> None:
        """Make ``queue`` THE viewer: kick any previous one, enqueue ``connected`` +
        the replay, then live output. Synchronous — nothing can interleave."""
        if self._viewer is not None and self._viewer is not queue:
            self._viewer.release()
            self._viewer.put_nowait({"type": "detached", "reason": "attached elsewhere"})
        self._viewer = queue
        self.detached_at = None
        self.pending_adopt = False
        # A reattaching viewer replays raw output, which can't faithfully rebuild a
        # full-screen app's screen (the alt-screen switch may be long gone from the
        # buffer). Ask the program to repaint on the viewer's first resize — only when a
        # full-screen program is up: at a plain prompt the replay is already right, and
        # an extra SIGWINCH just makes zsh reprint its prompt (a stray "%" per reload).
        self._redraw_pending = resumed and self.alt_screen
        connected = {
            "type": "connected",
            "session": self.id,
            "shell": self.shell,
            "cwd": self.cwd,
            "resumed": resumed,
            "name": self.name,
            "origin": self.origin,
            # What to call the tab until the shell titles itself: the (live) cwd, ~-relative.
            "label": label or display_path(self.cwd),
        }
        # An existing xterm already has its scrollback, selection and parser state.
        # Only a fresh view or a gap larger than our retained history needs a reset.
        if queue.binary:
            connected["output"] = "binary-v1"
            gap = self._emitted_bytes - offset if resumed and type(offset) is int else -1
            retained = self._history().encode("utf-8") if gap > 0 else b""
            if 0 <= gap <= len(retained):
                connected["continued"] = True
                backlog = retained[-gap:] if gap else b""
                self._redraw_pending = False
            else:
                backlog = self.replay().encode("utf-8")
            connected["offset"] = self._emitted_bytes - len(backlog)
        else:
            backlog = self.replay()
        notice = getattr(self.pty, "cwd_notice", "")
        if notice and not resumed:  # e.g. the configured starting directory is missing
            connected["notice"] = notice
        queue.put_nowait(connected)
        if backlog:
            queue.put_nowait({"type": "data", "data": backlog})
        if self.exited:
            queue.put_nowait({"type": "exit", "exitCode": self.exit_code})

    def detach(self, queue: Viewer) -> bool:
        """Drop ``queue`` if it is still the viewer. False when a takeover already
        replaced it — the session belongs to someone else now, so leave it be."""
        if self._viewer is not queue:
            return False
        queue.release()
        self._viewer = None
        self.detached_at = time.monotonic()
        return True

    @contextmanager
    def tool_use(self):
        """Keep the session alive through a targeted tool call, even if the view
        disappears mid-call. Count overlapping reads and runs independently."""
        self._tool_users += 1
        try:
            yield
        finally:
            self._tool_users -= 1
            if not self.attached:
                self.detached_at = time.monotonic()

    def expired(self, now: float, keep_alive: float) -> bool:
        if self.attached or self._tool_users or self.detached_at is None:
            return False
        # Zero means close on disconnect. A tool-created tab awaiting its
        # FIRST connection still needs a bounded window for the view to load.
        ttl = 30.0 if self.pending_adopt and keep_alive == 0 else keep_alive
        return now - self.detached_at >= ttl

    # ── input ────────────────────────────────────────────────────────────────────
    def write(self, data) -> None:
        """Keystrokes from a viewer — queued, never blocks the loop."""
        self.pty.write(data)

    async def send(self, data, timeout: float = 10.0) -> int:
        """Type ``data`` and wait until the shell has taken all of it; raises
        ``PtyWriteTimeout`` when it stops accepting input (see pty_session)."""
        return await self.pty.send(data, timeout)

    def resize(self, cols: int, rows: int) -> None:
        if self._redraw_timer:
            self._redraw_timer.cancel()
            self._redraw_timer = None
        if self._redraw_pending and rows > 1:
            # Two size changes → SIGWINCH even when the final size equals the old one, so
            # vim/htop/less/TUI agents redraw their whole screen for the new viewer.
            self._redraw_pending = False
            self.pty.resize(cols, rows - 1)
            self._redraw_timer = asyncio.get_running_loop().call_later(REDRAW_NUDGE, self.pty.resize, cols, rows)
            return
        self._redraw_pending = False
        self.pty.resize(cols, rows)

    async def aclose(self) -> None:
        if self._redraw_timer:
            self._redraw_timer.cancel()
        if self._pump is not None and not self._pump.done():
            self._pump.cancel()
            try:
                await self._pump
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self.pty.aclose()
        if self._probes is not None:
            # The master fd is closed now, so a probe wedged in tcgetpgrp unblocks (EBADF);
            # drop the pool without waiting so teardown never blocks on a probe thread.
            self._probes.shutdown(wait=False, cancel_futures=True)
            self._probes = None


class SessionManager:
    """The registry of live sessions (one per server process)."""

    def __init__(self):
        self._sessions: dict[str, Session] = {}
        self._reaper: asyncio.Task | None = None

    def __len__(self) -> int:
        return len(self._sessions)

    def list(self) -> list[Session]:
        """Live sessions, oldest first."""
        return [s for s in self._sessions.values() if not s.exited]

    def active(self) -> Session | None:
        """The tab the operator looked at most recently (a view reports focus)."""
        live = [s for s in self.list() if s.focused_at]
        return max(live, key=lambda s: s.focused_at) if live else None

    def agent_session(self) -> Session | None:
        """The agent's own reusable tab, if it's still open."""
        mine = [s for s in self.list() if s.origin == "agent"]
        return mine[-1] if mine else None

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        s = self._sessions.get(sid)
        return None if s is None or s.exited else s

    def create(
        self,
        *,
        shell: str = "",
        cwd: str = "",
        cols: int = 80,
        rows: int = 24,
        scrub_env: list[str] | None = None,
        login: bool = False,
        max_sessions: int = 0,
        buffer_chars: int = DEFAULT_BUFFER_CHARS,
        name: str = "",
        origin: str = "operator",
        pending_adopt: bool = False,
    ) -> Session:
        """Spawn a shell and start its pump. Raises ``SessionLimitError`` past
        ``max_sessions`` (0 = unlimited) and whatever the PTY raises on spawn."""
        if max_sessions and len(self._sessions) >= max_sessions:
            raise SessionLimitError(f"session limit reached ({max_sessions}) — close a terminal first")
        pty = open_session(shell=shell, cwd=cwd, cols=cols, rows=rows, scrub_env=scrub_env, login=login)
        pty.start()
        sid = secrets.token_urlsafe(12)
        sess = Session(sid, pty, buffer_chars=buffer_chars, name=name, origin=origin, pending_adopt=pending_adopt)
        self._sessions[sid] = sess
        sess.start_pump(self._forget)
        return sess

    def _forget(self, sess: Session) -> None:
        # The shell exited on its own: drop it from the registry (its attached viewer
        # already got the exit frame) and reap the PTY in the background.
        if self._sessions.get(sess.id) is sess:
            del self._sessions[sess.id]
        asyncio.get_running_loop().create_task(sess.aclose())

    async def close(self, sid: str) -> None:
        sess = self._sessions.pop(sid, None)
        if sess is not None:
            await sess.aclose()

    async def close_all(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        for sid in list(self._sessions):
            await self.close(sid)

    async def reap_detached(self, keep_alive: float) -> int:
        """Close every session that has had no viewer for longer than ``keep_alive``
        seconds. Returns how many were reaped."""
        now = time.monotonic()
        count = 0
        for sess in list(self._sessions.values()):
            # An earlier close can await process shutdown for seconds. Recheck
            # ownership immediately before each close so a reattach always wins.
            if self.get(sess.id) is not sess or not sess.expired(now, keep_alive):
                continue
            log.info("[terminal] reaping detached session %s", sess.id)
            await self.close(sess.id)
            count += 1
        return count

    def ensure_reaper(self, keep_alive_fn, interval: float = 30.0) -> None:
        """Start the periodic reaper on the running loop (idempotent). ``keep_alive_fn``
        is read each tick so a Settings change applies without a restart."""
        if self._reaper is not None and not self._reaper.done():
            return

        async def _loop():
            while self._sessions:
                await asyncio.sleep(interval)
                try:
                    await self.reap_detached(keep_alive_fn())
                except Exception:  # noqa: BLE001
                    log.warning("[terminal] reaper tick failed", exc_info=True)

        self._reaper = asyncio.get_running_loop().create_task(_loop())


MANAGER = SessionManager()
