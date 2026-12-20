// Pure logic for the terminal view — no DOM, no xterm — so it is unit-tested under
// `node --test` (tests/js/). terminal.js wires these into the page.

// ── keys ────────────────────────────────────────────────────────────────────────
// A keyboard event → a normalized combo in the console's format (apps/web keybindings/
// combo.ts): "mod" is the platform primary (⌘ on mac, Ctrl elsewhere), the other platform
// modifier is kept as "ctrl" (mac) / "meta" (else). "" for a bare modifier press.
const MODIFIERS = new Set(["Shift", "Control", "Alt", "Meta", "CapsLock", "Dead"]);

export function comboOf(e, isMac) {
  if (MODIFIERS.has(e.key)) return "";
  const parts = [];
  if (isMac ? e.metaKey : e.ctrlKey) parts.push("mod");
  if (isMac ? e.ctrlKey : e.metaKey) parts.push(isMac ? "ctrl" : "meta");
  if (e.altKey) parts.push("alt");
  if (e.shiftKey) parts.push("shift");
  parts.push(e.key === " " ? "space" : String(e.key).toLowerCase());
  return parts.join("+");
}

// Terminal chords handled INSIDE the frame. They mirror the console's chat conventions
// (⌘T new tab, ⌘K clear, ⌘1-9 / Ctrl+Tab switch) — those are chat-scoped in the host, so
// they can't collide. Off-mac, Ctrl+<letter> belongs to the shell, so the terminal's own
// chords take Ctrl+Shift (the Linux-terminal convention).
const MAC_KEYS = {
  "mod+c": "copy",
  "mod+v": "paste",
  "mod+a": "selectAll",
  "mod+k": "clear",
  "mod+f": "find",
  "mod+g": "findNext",
  "mod+shift+g": "findPrev",
  "mod+t": "newTab",
  "mod+w": "closeTab",
  "mod+shift+]": "nextTab",
  "mod+shift+[": "prevTab",
  "mod+shift+}": "nextTab", // shift+] reports "}" on US layouts
  "mod+shift+{": "prevTab",
  "mod+=": "zoomIn",
  "mod++": "zoomIn",
  "mod+shift+=": "zoomIn",
  "mod+shift++": "zoomIn",
  "mod+-": "zoomOut",
  "mod+0": "zoomReset",
  "mod+d": "splitRight",
  "mod+shift+d": "splitDown",
  "mod+shift+enter": "focusMode",
  "mod+]": "focusNextPane",
  "mod+[": "focusPrevPane",
  "mod+alt+arrowright": "focusNextPane",
  "mod+alt+arrowdown": "focusNextPane",
  "mod+alt+arrowleft": "focusPrevPane",
  "mod+alt+arrowup": "focusPrevPane",
};
const OTHER_KEYS = {
  "mod+shift+c": "copy",
  "mod+shift+v": "paste",
  "mod+shift+a": "selectAll",
  "mod+shift+f": "find",
  "mod+shift+g": "findNext",
  "mod+shift+t": "newTab",
  "mod+shift+w": "closeTab",
  "mod+pagedown": "nextTab",
  "mod+pageup": "prevTab",
  "mod+=": "zoomIn",
  "mod++": "zoomIn",
  "mod+-": "zoomOut",
  "mod+0": "zoomReset",
  // Terminator's convention: E splits side by side, O stacks.
  "mod+shift+e": "splitRight",
  "mod+shift+o": "splitDown",
  "mod+shift+enter": "focusMode",
  "mod+alt+arrowright": "focusNextPane",
  "mod+alt+arrowdown": "focusNextPane",
  "mod+alt+arrowleft": "focusPrevPane",
  "mod+alt+arrowup": "focusPrevPane",
};
const SHARED_KEYS = { "ctrl+tab": "nextTab", "ctrl+shift+tab": "prevTab" };

/** What a keydown means to the terminal:
 *   { action, arg? }   — a terminal chord, handled in the frame
 *   { forward: combo } — not ours, but a console chord: hand it to the host
 *   null               — ordinary input: let xterm send it to the shell
 * `ctrl+tab` is written in the host's format, where on mac "ctrl" is the literal key. */
export function keyAction(e, isMac) {
  const combo = comboOf(e, isMac);
  if (!combo) return null;
  const table = isMac ? MAC_KEYS : OTHER_KEYS;
  // "ctrl+tab" in the tables means the physical Ctrl key: on mac that's the "ctrl" segment,
  // elsewhere Ctrl is "mod".
  const physical = isMac ? combo : combo.replace(/^mod\+/, "ctrl+");
  if (SHARED_KEYS[physical]) return { action: SHARED_KEYS[physical] };
  if (table[combo]) return { action: table[combo] };
  // ⌘1-9 / Ctrl+1-9 pick a tab. (Not Alt+digit off-mac: that's readline's digit-argument.)
  const tab = /^mod\+([1-9])$/.exec(combo);
  if (tab) return { action: "selectTab", arg: Number(tab[1]) - 1 };
  // Console chords. On mac every ⌘ combo is fair game (the shell never sees ⌘). Elsewhere
  // only Ctrl+Shift+… and Ctrl+, — plain Ctrl+<key> is the shell's (Ctrl-C, Ctrl-R, …).
  if (isMac ? combo.startsWith("mod+") : combo.startsWith("mod+shift+") || combo === "mod+,") {
    return { forward: combo };
  }
  return null;
}

// ── colour ──────────────────────────────────────────────────────────────────────
// Colours arrive as [r, g, b] (0-255) — terminal.js resolves the --pl-* tokens through a
// canvas pixel, which handles every CSS colour syntax (hex, rgb, oklch, color-mix…).
export const hex = (c) => "#" + c.map((v) => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, "0")).join("");
export const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);

export function luminance([r, g, b]) {
  const lin = (v) => {
    v /= 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

export function contrast(a, b) {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}

// Nudge `c` toward the foreground until it reads against `bg` (≥ min contrast) — status
// tokens tuned for badges can be too dim as text on the terminal background.
export function legible(c, bg, fg, min = 3) {
  let out = c;
  for (let t = 0.1; contrast(out, bg) < min && t <= 1; t += 0.1) out = mix(c, fg, t);
  return out;
}

/** The xterm theme from the console's tokens. Every ANSI colour derives from a token, so a
 *  theme family (light or dark) carries all 16 — nothing is a hardcoded hex. `tok` holds
 *  [r,g,b] for: bg, fg, fgMuted, fgSubtle, bgRaised, accent, error, success, warning, info.
 *  Cyan has no token of its own: it's the midpoint of info (blue) and success (green). */
export function buildTheme(tok) {
  const { bg, fg } = tok;
  const dark = luminance(bg) < 0.5;
  // Brights move AWAY from the background: lighter on dark themes, deeper on light ones.
  const brighten = (c) => mix(c, dark ? [255, 255, 255] : [0, 0, 0], 0.28);
  const base = {
    red: tok.error,
    green: tok.success,
    yellow: tok.warning,
    blue: tok.info,
    magenta: tok.accent,
    cyan: mix(tok.info, tok.success, 0.5),
  };
  const theme = {
    background: hex(bg),
    foreground: hex(fg),
    cursor: hex(tok.accent),
    cursorAccent: hex(bg),
    selectionBackground: hex(mix(bg, tok.accent, 0.35)),
    selectionInactiveBackground: hex(mix(bg, tok.accent, 0.18)),
    black: hex(dark ? tok.bgRaised : tok.fg),
    white: hex(dark ? tok.fgMuted : tok.bgRaised),
    brightBlack: hex(tok.fgSubtle),
    brightWhite: hex(dark ? fg : mix(fg, [0, 0, 0], 0.3)),
  };
  for (const [name, c] of Object.entries(base)) {
    const color = legible(c, bg, fg);
    theme[name] = hex(color);
    theme["bright" + name[0].toUpperCase() + name.slice(1)] = hex(legible(brighten(color), bg, fg));
  }
  return theme;
}

// ── tabs ────────────────────────────────────────────────────────────────────────
/** A tab's label: the operator's name wins; else the title the shell/program set (OSC 0/2
 *  — "vim foo.py", "~/dev"); else the default "Terminal N". Shells usually title
 *  themselves "user@host: /long/cwd" — the user@host part is the same on every tab, so
 *  it's dropped, and a long title keeps its END (the cwd's leaf) rather than its start. */
export function tabLabel({ customName, title, name }, max = 28) {
  if (customName) return clip(customName.trim(), max, false);
  const t = String(title || "").trim().replace(/^[^\s@:]+@[^\s:]+:\s*/, "");
  if (t) return clip(t, max, true);
  return clip(String(name || "").trim(), max, false);
}
const clip = (s, max, keepEnd) =>
  s.length <= max ? s : keepEnd ? "…" + s.slice(s.length - (max - 1)) : s.slice(0, max - 1) + "…";

/** Clamp a font size to the range Settings allows. */
export const clampFont = (n, fallback = 13) => {
  const v = Math.round(Number(n));
  return Number.isFinite(v) ? Math.max(8, Math.min(32, v)) : fallback;
};

// ── auth frame ──────────────────────────────────────────────────────────────────
// The credential the socket's first frame carries, or null when the view must NOT send one.
// A ticket is always preferred: it is single-use and was minted over the host's gated HTTP
// route (through the fleet hub, that route is re-authenticated for the member). The raw
// operator token is only a fallback for a DIRECT connection. Behind the fleet proxy
// (BASE = /agents/<slug>) it is the HUB's credential: a member can't verify it, and on a
// REMOTE member it would hand the hub's token to another machine (ADR 0113 D6), since the
// hub cannot rewrite what travels inside a socket. So there: no ticket, no credential.
export function authCredential({ ticket, base, token }) {
  if (ticket) return { ticket };
  if (/^\/agents\/[^/]+/.test(base || "")) return null;
  return { token: token || "" };
}

// ── deferred renderer upgrade ───────────────────────────────────────────────────
// Creating a WebGL context and compiling its shaders is one long synchronous block inside
// the vendored addon (hundreds of ms on a cold GPU cache or software GL). The view is a
// same-origin iframe, so that block freezes the whole console. Panes therefore open on the
// cheap canvas renderer and are upgraded to WebGL later, ONE pane per scheduled turn, and
// only once a pane is laid out (a hidden tab's panes wait until it is shown).
//
//   schedule(fn) — run fn on a later turn, after a paint (rAF+timeout / requestIdleCallback)
//   ready(item)  — true when the item can be upgraded now (visible, laid out)
//   alive(item)  — false once the item is gone (closed); it is dropped from the queue
//   upgrade(item)
//
// add() and kick() never upgrade synchronously; kick() is cheap and safe to call often (on
// every fit) — it schedules at most one turn at a time, and only when a queued item is ready.
export function createUpgradeQueue({ schedule, ready, alive = () => true, upgrade }) {
  const items = [];
  let pending = false;
  const prune = () => { for (let i = items.length - 1; i >= 0; i--) if (!alive(items[i])) items.splice(i, 1); };
  function turn() {
    pending = false;
    prune();
    const i = items.findIndex((x) => ready(x));
    if (i < 0) return;   // nothing visible yet — a later kick() resumes
    const [item] = items.splice(i, 1);
    try { upgrade(item); } finally { kick(); }
  }
  function kick() {
    if (pending) return;
    prune();
    if (!items.some((x) => ready(x))) return;
    pending = true;
    schedule(turn);
  }
  return {
    add(item) { if (!items.includes(item)) items.push(item); kick(); },
    kick,
    get size() { prune(); return items.length; },
  };
}

// One counter per socket, independent of the session cursor. Acknowledge
// cumulative bytes after xterm parses them, including in a background tab
// where requestAnimationFrame may not run. Stay well below the 128 KiB window.
export function createOutputSink(write, acknowledge) {
  let received = 0, checkpoint = 0;
  return (chunk) => {
    received += chunk.byteLength;
    if (received - checkpoint < 32 * 1024) return write(chunk);
    const bytes = checkpoint = received;
    write(chunk, () => acknowledge(bytes));
  };
}

// The server owns shell lifetime. The host must be free to unmount a dismissed view.
export const terminalSubscription = () => ({
  type: "protoagent:subscribe", patterns: ["terminal.#"], background: false,
});

// Let the server read the shell's live cwd. If a second tab opens before the
// first handshake finishes, follow the same source session as the pending one.
export function cwdSource(pane, session = "", saved = {}) {
  // Only an interrupted launch needs a saved source. An existing shell keeps
  // its own directory, independent of which tab happens to restore first.
  if (typeof session === "string" && session.startsWith("pending:") && typeof saved[session] === "string") {
    return saved[session];
  }
  return session ? null : pane?.sessionId || pane?.cwdFrom || null;
}
