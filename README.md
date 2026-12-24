# Terminal — a full terminal in the protoAgent console

A **protoAgent plugin** that drops a real terminal into the console: an
[xterm.js](https://xtermjs.org) view wired to a live **PTY shell** over a WebSocket.
It's **themed from the protoAgent design system** — the terminal reads the console's
`--pl-*` tokens and re-themes live, so it always matches your console.

Install into any protoAgent agent from this git URL — it's not tied to one agent.

## What it does

- A left-rail **Terminal** view (ADR 0026) — an xterm.js page (fit + clickable-links
  addons) served by the plugin, connected to a shell over a WebSocket.
- **Tabs and split panes** — several tabs in one view (+ to add, × to close,
  double-click to rename inline), and any tab can be split side by side or stacked, as
  deep as you like (⌘D / ⌘⇧D). On macOS and Linux, new tabs (⌘T, Ctrl+Shift+T,
  or +) and splits open in the focused shell's current directory. If that directory
  is unavailable, Terminal uses your configured starting directory. The layout is
  remembered across reloads, with every pane reattached to its shell.
- **Dismiss and resume** — switch views or collapse the dock. The console releases
  the terminal iframe and its sockets. Reopen Terminal within **30 minutes** to
  reattach to the same shells, including running jobs and their working directories.
  A reload or reopen restores the saved tabs and splits and replays up to 262,144
  characters per shell. A brief network drop preserves the existing screen and
  requests just the missed bytes when available. **Closing a pane or tab with ×
  ends its shells.** Opening the same terminal in another window takes it over.
  Press any key in the first window to take it back.
- **Focus pane** — use the expand icon or ⌘⇧Enter (Ctrl+Shift+Enter off Mac) to
  hide the tab strip and other panes. Repeat the shortcut, use the context menu or
  hover over the top-right corner to restore your layout. Hover a tab for the
  shell and starting directory. Connection messages appear only when needed.
- **Settings** — shell, starting directory, font size, scrollback, scroll speed
  (`scroll_sensitivity`), fast scroll speed (`fast_scroll_sensitivity`, Alt+wheel),
  keep-alive and the shell limit are editable in **Settings ▸ Plugins ▸ Terminal**, and apply without a
  restart (font/scrollback on the next view load, shell/cwd to the next new shell).
  A new shell starts in your **home folder** unless you set a starting directory
  (`~/code` and `$VARS` expand; a folder that does not exist falls back to home, with
  a one-line notice in the terminal).
- A **real PTY** on the backend — stdlib `pty` (no pip deps), so it's a genuine
  interactive shell: TUIs, colour, resize, `Ctrl-C`, the works. The view negotiates
  UTF-8 binary output with parser acknowledgements. Older clients still receive JSON
  data frames. See the [performance audit](PERFORMANCE.md).
- **protoAgent theming** — the xterm theme (background/foreground/cursor/selection +
  the 16 ANSI colours) is built from the console's `--pl-*` tokens on the DS-kit
  handshake and re-applied on every live re-theme.
- **Fast, crisp rendering** — the WebGL renderer (canvas when WebGL is unavailable,
  reports a major performance caveat or loses its context) with `customGlyphs` draws
  block/box-drawing glyphs as exact cell-filling shapes, so block art (e.g. the Claude Code splash) renders flush.
  Emoji and CJK get correct widths (Unicode 11 tables).
- **Behaves like your usual terminal** — shells start as **login shells**, so
  `~/.zprofile` / `~/.bash_profile` run and PATH (Homebrew, pyenv, nvm…) matches
  Terminal/iTerm even when protoAgent was launched from the desktop app. A UTF-8
  locale is supplied when the server has none. Full-screen apps (vim, htop, Claude Code)
  repaint when you reattach. A flood of output (`yes`, a huge `cat`) is flow-controlled
  instead of buffering without limit.
- **Console-native** — find in scrollback (⌘F), the console's own right-click menu
  (copy, paste, select all, find, clear, tabs), and console shortcuts like the ⌘⇧K
  palette keep working while the terminal has focus. Tabs follow the running program's
  title (shown as the cwd's tail) until you rename them.

## The agent and your terminal

The agent can work **with** your terminal, in plain sight — four tools, gated by the
**Agent access** setting (`run` by default; `read` or `off` to restrict it):

| Tool | What it does |
|---|---|
| `terminal_list` | the open tabs: cwd, what's running, which one you're looking at |
| `terminal_read` | a tab's recent output as plain text — "what's this error in my terminal?" reads the tab you're looking at |
| `terminal_run` | runs a command **visibly** in its own **Agent** tab (created on demand, reused), waits for the prompt to return, and hands back the output. Long-running commands (dev servers, watchers) keep running in the tab |
| `terminal_open` | opens a tab for you — optionally in a directory, with a name — and brings the Terminal view up |

Guardrails: `terminal_run` never types into a tab where a program holds the foreground
(vim, a build, a REPL) — it would feed keystrokes into that program. It only uses one of
*your* tabs when you ask it to (`session="active"` or an id), and it never switches your
console view. If a tab stops accepting input (a stuck program that isn't reading its
keyboard), `terminal_run` gives up typing after 10 seconds and says so — terminal I/O
never runs on the server's event loop, so a wedged tab can't freeze the agent. A command
it sends can change files outside protoAgent's per-turn undo journal, so `terminal_run`
marks that turn as only partly undoable (on cores that have the journal). The agent already has a hidden shell; this is the visible one — what it
runs, you can watch, scroll back through, and take over. Whatever it reads goes to your
model gateway, like any other tool result.

## Keyboard

| | macOS | Linux / Windows |
|---|---|---|
| Copy / paste | ⌘C / ⌘V | Ctrl+Shift+C / Ctrl+Shift+V |
| Select all | ⌘A | Ctrl+Shift+A |
| Find (Enter / Shift+Enter: next / previous) | ⌘F, then ⌘G / ⌘⇧G | Ctrl+Shift+F, then Ctrl+Shift+G |
| Clear | ⌘K | right-click ▸ Clear (Ctrl+L in the shell) |
| New tab | ⌘T | Ctrl+Shift+T |
| Next / previous tab | Ctrl+Tab / Ctrl+Shift+Tab, ⌘⇧] / ⌘⇧[ | Ctrl+Tab / Ctrl+Shift+Tab, Ctrl+PgDn / Ctrl+PgUp |
| Go to tab 1–9 | ⌘1 … ⌘9 (⌘9 = last) | Ctrl+1 … Ctrl+9 |
| Font size bigger / smaller / reset | ⌘= / ⌘- / ⌘0 | Ctrl+= / Ctrl+- / Ctrl+0 |
| Split right / split down | ⌘D / ⌘⇧D | Ctrl+Shift+E / Ctrl+Shift+O |
| Next / previous pane | ⌘] / ⌘[, ⌘⌥ arrows | Ctrl+Alt arrows |
| Focus pane / restore layout | ⌘⇧Enter | Ctrl+Shift+Enter |
| Close pane (the tab, if it's the last) | ⌘W | Ctrl+Shift+W |

Everything else goes to the shell, except console shortcuts: on macOS any other ⌘ chord
(⌘⇧K palette, ⌘, Settings…); elsewhere Ctrl+Shift chords and Ctrl+, — plain Ctrl+<key>
(Ctrl-C, Ctrl-R, Ctrl-D…) always reaches the shell. (In a regular browser tab, the
browser keeps ⌘T/⌘W/⌘N for itself; the desktop app passes them through.) Middle-click a
tab to close it; double-click to rename it.

## Keeping a session while the view is closed

Set **Settings ▸ Plugins ▸ Terminal ▸ Keep detached shells (minutes)** to a value
from 1 to 10,080 (seven days). The default is 30. Zero ends the shell on disconnect,
including when switching away. The server checks for expired sessions every 30
seconds. A targeted agent read or run keeps a detached session alive until the
call ends, then restarts the idle countdown. Listing tabs and passive output
do not extend it. Even at zero, a tool-created tab gets 30 seconds to attach
after its last use before the next cleanup can remove it. If you disconnect
during a tool call at zero, cleanup runs on the first tick after the call ends.
Quitting the server ends all shells. If a shell exits, press any key in its
pane for a new one.

While detached, each shell and its jobs still consume resources and count toward
the session limit (12 by default). The server keeps a bounded output history and
drains new output. The view stores layout, titles and session IDs in local storage
for the same browser and agent. Clearing that storage loses the automatic mapping.
A fresh view rebuilds from the server history, so older scrollback, selections
and open searches may be gone.

## Security — read this before enabling

A terminal is **interactive shell access on the host**.

**Your agent can use it too.** By default it can read your tabs and run commands in its own
**Agent** tab as you, with no approval step. Change **Settings ▸ Plugins ▸ Terminal ▸ Agent
access** to **read** (look only) or **off**. Before v0.11.2, **off** could leave the agent with
full access; update if you rely on it.

This plugin:

- **Enabled by default** — once installed it's on. That's safe because the WebSocket
  is bearer-gated (below) and protoAgent only binds a non-loopback interface when a
  token is set, so an un-gated shell stays on your computer unless you override that with
  `PROTOAGENT_ALLOW_OPEN=1`. Disable it explicitly
  (`plugins.disabled: [terminal]`) if you don't want a terminal.
- **Gates the WebSocket on the operator bearer, via a single-use ticket.** Before each
  connect the page calls `POST /api/plugins/terminal/ticket` — an ordinary HTTP route on
  the host's bearer-gated `/api/plugins/*` prefix — and sends the ticket it gets back as
  the socket's **first frame** (`{type:"auth", ticket}`). Tickets are random, live ~30s,
  and are burned on first use. This is what makes the terminal work on a **fleet
  member** reached through the hub: the hub authenticates the ticket request and
  forwards it with the fleet service token the member expects, whereas the operator's
  own bearer never matches a member's. A direct connection may still send
  `{type:"auth", token}`, verified against the host's configured token (`auth.token` /
  `A2A_AUTH_TOKEN`). A socket that doesn't authenticate within 10s is closed. (A
  browser WebSocket can't send an Authorization header; credentials are deliberately
  kept out of the URL, where they would land in access logs and history.)
- **Exempts only the static xterm assets** (`public_paths: /plugins/terminal/static/`)
  so they load on a token-gated deployment; they're vendored, non-secret files.
- **Caps live shells** (`max_sessions`, default 12) and ends detached shells after
  `keep_alive_minutes`; every shell is ended when the server shuts down.
- **When the host has no bearer set** (loopback dev), the WebSocket is open on the
  bound interface and logs a warning. **Only enable this on a token-gated or
  loopback-only deployment.**
- Scrubs the operator/agent secrets (`<AGENT>_API_KEY`, `A2A_AUTH_TOKEN`, …) from the
  child shell's environment.

## Requirements

- **protoAgent ≥ 0.210.0** (console views, WebSocket-through-the-fleet-proxy #883, live
  config, device-bound socket tickets, key forwarding and plugin context menus).
- **Linux/macOS** — stdlib PTY, no pip deps.
- **Windows** — via `pywinpty` (`python -m server plugin install-deps terminal`),
  validated in CI on a real `cmd.exe` through the whole WebSocket bridge. POSIX-only
  features that don't apply on Windows: login shells, the agent's "a program holds the
  foreground" guard (so `terminal_run` there waits on output going quiet), and the
  cwd/program shown by `terminal_list`.
- xterm.js + addons are **vendored** (`vendor/`) and served locally by the plugin —
  **works offline / airgapped**, no CDN.

## Install — no restart needed

Easiest: the console **Plugins** panel — paste the git URL, install. It's enabled by
default, its router **hot-mounts** (#822), and the **Terminal** rail icon appears from
runtime-status without a console rebuild (#853). No restart.

Or from the CLI against a running server:

```bash
python -m server plugin install https://github.com/protoLabsAI/terminal-plugin
# then pick it up live: hit "Sync" in the console Plugins panel, or have the agent call
# reload_plugins (plugin-devkit). It hot-mounts — no restart.
```

Optional config in `config/langgraph-config.yaml` (all have sane defaults):

```yaml
# enabled by default; to turn it OFF: plugins: { disabled: [terminal] }
terminal:
  shell: ""                 # blank → $SHELL, then /bin/bash
  cwd: ""                   # blank → your home folder; ~ and $VARS expand
  scrollback: 5000
  scroll_sensitivity: 2     # wheel notch multiplier, 0.25–10
  fast_scroll_sensitivity: 5 # Alt+wheel multiplier, 1–20
  font_size: 13
  keep_alive_minutes: 30    # detached shells live this long; 0 = end on disconnect
  max_sessions: 12
  login_shell: true         # read ~/.zprofile etc, like Terminal/iTerm
  font_family: ""           # blank → the console's mono font
  cursor_style: block       # block | bar | underline
  option_as_meta: false     # macOS: Option sends Meta (Option+B/F word jumps)
  copy_on_select: false
  agent_access: run         # off | read | run — see "The agent and your terminal"
```

(Or edit them in **Settings ▸ Plugins ▸ Terminal**.)

Then open the **Terminal** rail icon. (Make sure the host has an operator bearer set —
`auth.token` or `A2A_AUTH_TOKEN` — before binding a non-loopback interface.)

## Layout

| File | What |
|---|---|
| `pty_session.py` | the PTY shell session: POSIX (stdlib `pty`) + Windows (`pywinpty`) behind `open_session()` |
| `sessions.py` | the session manager: shells that outlive their socket — replay buffer, attach/takeover, keep-alive reaper |
| `api.py` | the routers: the public `/view` page (config baked in), `/static/*` assets and the bearer-gated `/ws` attach bridge; the gated `/api/plugins/terminal/sessions` list |
| `tools.py` | the agent tools (`terminal_list/read/run/open`), gated by `agent_access` |
| `textutil.py` | raw terminal output → plain text (ANSI stripped, `\r` redraws collapsed) |
| `procinfo.py` | a process's command name + cwd (Linux `/proc`, macOS `ps`/`lsof`) |
| `view.py` | the page shell — markup, styles, and the bootstrap that loads the kit, xterm and the app |
| `web/terminal.js` | the view app — tabs, sessions/reconnect, keys, find, context menu, theme |
| `web/logic.js` | pure view logic (key map, token → ANSI palette, labels) — `node --test tests/js/*.test.mjs` |
| `web/layout.js` | pure split-pane layout trees (split, close + collapse, resize, persist) |
| `scripts/terminal_bench.py` | POSIX throughput and parser response benchmark |
| `vendor/` | the vendored xterm.js 5.5 + addons + css (served offline; versions in `vendor/VERSIONS.md`) |
| `__init__.py` | `register()` — mounts the router (on live config) + a shutdown hook that ends every shell |

## Roadmap

Next: driven by real use — file an issue with what gets in your way. PRs welcome.

Enabled by default once installed (the WS bearer gate is the protection) — disable
with `plugins.disabled: [terminal]`.
