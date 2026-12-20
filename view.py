"""The terminal console view — the page served at ``/plugins/terminal/view``.

Four rules (ADR 0026/0042): served on the PUBLIC path · the WebSocket is the gated
channel (the operator bearer rides its FIRST frame, never the URL) · slug-aware base
(works on the host window AND through the fleet proxy) · links the DS plugin-kit.

This module is only the page SHELL — markup, styles, and a bootstrap that loads the DS
kit, the VENDORED xterm bundles (offline, no CDN) and then the app. The app itself is
plain ES modules under ``web/`` (served from ``/plugins/terminal/static/``):
``web/terminal.js`` (tabs, split panes, sessions, keys, find, menu, theme), plus the
pure, ``node --test``-tested ``web/logic.js`` (keys, theme, labels) and ``web/layout.js``
(split-pane trees). No build step.

``PAGE`` is a template: api.render_page fills ``__TERMINAL_CONFIG__`` with the
client-side config on every load, so a Settings change applies on the next view load.
"""

from __future__ import annotations

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Terminal</title>
<script>
  // Server-rendered client config — api.render_page fills it.
  var TERMINAL_CONFIG = __TERMINAL_CONFIG__;
  // RULE 3 — slug-aware base ("" on host, "/agents/<slug>" through the fleet proxy).
  var BASE = location.pathname.split("/plugins/")[0];
  // Stylesheets, BASE-prefixed: the VENDORED xterm css (offline) + the DS kit css (rule 4).
  (function(){
    ["/plugins/terminal/static/xterm.css", "/_ds/plugin-kit.css"].forEach(function(p){
      var l=document.createElement("link"); l.rel="stylesheet"; l.href=BASE+p; document.head.appendChild(l);
    });
  })();
</script>
<style>
  *{box-sizing:border-box}
  html,body{margin:0;height:100%;background:var(--pl-color-bg,#0a0a0c);color:var(--pl-color-fg,#ededed);
    font-family:var(--pl-font-sans,ui-sans-serif,system-ui,sans-serif);font-size:12px;overflow:hidden}
  .wrap{display:flex;flex-direction:column;height:100%}
  .bar{display:flex;align-items:center;gap:3px;height:31px;padding:0 6px;flex:none;min-width:0;
    border-bottom:1px solid var(--pl-color-border,#26262b)}
  .tabs{display:flex;align-items:center;gap:2px;overflow-x:auto;overflow-y:hidden;min-width:0;scrollbar-width:none}
  .tabs::-webkit-scrollbar{display:none}
  /* Fixed height through rename, including in WebKit. */
  .tab{display:flex;align-items:center;gap:6px;height:22px;padding:0 7px;border-radius:4px;
    color:var(--pl-color-fg-muted,#9a9aa5);cursor:pointer;white-space:nowrap;flex:none;user-select:none}
  .tab:hover,.tab.active,.action:hover{background:var(--pl-color-bg-raised,#1a1a1f);color:var(--pl-color-fg,#ededed)}
  .tab.active{box-shadow:inset 2px 0 var(--pl-color-accent,#9b87f2)}
  .tab .tdot{width:5px;height:5px;border-radius:50%;background:var(--pl-color-fg-muted,#9a9aa5)}
  .tab .tdot.ok{display:none}
  .tab .tdot.bad{background:var(--pl-color-status-error,#f87171)}
  .tab .rename{font:inherit;line-height:14px;height:16px;box-sizing:border-box;margin:0;width:14ch;padding:0 2px;background:var(--pl-color-bg,#0a0a0c);color:var(--pl-color-fg,#ededed);
    border:1px solid var(--pl-color-accent,#9b87f2);border-radius:3px;outline:none}
  .tab .x{opacity:0;font-size:14px;line-height:1}
  .tab:hover .x,.tab.active .x{opacity:.6}
  .tab .x:hover{opacity:1;color:var(--pl-color-status-error,#f87171)}
  .action{display:grid;place-items:center;background:transparent;border:0;border-radius:4px;
    color:var(--pl-color-fg-muted,#9a9aa5);cursor:pointer;padding:0;width:24px;height:23px;flex:none}
  .action svg{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:1.5;stroke-linecap:round}
  .action:focus-visible,.tab:focus-visible{outline:1px solid var(--pl-color-accent,#9b87f2);outline-offset:-1px}
  .sp{flex:1;min-width:4px}
  #status{position:absolute;right:12px;bottom:8px;max-width:90%;z-index:5;pointer-events:none;
    padding:3px 8px;border-radius:4px;color:var(--pl-color-fg-muted,#9a9aa5);background:var(--pl-color-bg-raised,#1a1a1f)}
  #status.ok{display:none}
  #status.bad{color:var(--pl-color-status-error,#f87171)}
  /* Preserve the split tree and sockets while the active pane fills the view. */
  .focused .bar,.focused .divider,.focused .pane:not(.active){display:none}
  .focused .split{display:contents}
  .focused .pane.active{flex:1 1 0!important}
  #restore{display:none}
  .focused #restore{display:grid;position:absolute;right:12px;top:3px;z-index:4;opacity:0}
  .focused #restore:hover,.focused #restore:focus-visible{opacity:1;background:var(--pl-color-bg-raised,#1a1a1f)}
  #terms{position:relative;flex:1 1 auto;min-height:0;overflow:hidden}
  /* one body per tab; its layout tree renders as nested flex rows/cols of panes */
  .tabbody{position:absolute;inset:0;display:none;background:var(--pl-color-bg,#0a0a0c)}
  .tabbody.active{display:flex}
  .split{display:flex;min-width:0;min-height:0}
  .split.row{flex-direction:row} .split.col{flex-direction:column}
  .pane{position:relative;min-width:0;min-height:0;background:var(--pl-color-bg,#0a0a0c)}
  .pane .xhost{position:absolute;inset:6px 8px}
  .tabbody.multi .pane .xhost{inset:4px 6px}
  .tabbody.multi .pane:not(.active){opacity:.84}
  .tabbody.multi .pane:not(.active):hover{opacity:1}
  .divider{flex:0 0 5px;background:var(--pl-color-border,#26262b);position:relative;z-index:2}
  .split.row>.divider{cursor:col-resize;margin:0 -2px;border-left:2px solid var(--pl-color-bg,#0a0a0c);border-right:2px solid var(--pl-color-bg,#0a0a0c)}
  .split.col>.divider{cursor:row-resize;margin:-2px 0;border-top:2px solid var(--pl-color-bg,#0a0a0c);border-bottom:2px solid var(--pl-color-bg,#0a0a0c)}
  .divider:hover{background:var(--pl-color-accent,#9b87f2)}
  .drag-shield{position:fixed;inset:0;z-index:50} .drag-shield.row{cursor:col-resize} .drag-shield.col{cursor:row-resize}
  /* new panes are opened here (laid out, invisible) so xterm can measure before placement */
  #staging{position:absolute;inset:0;visibility:hidden;pointer-events:none;overflow:hidden}
  #staging>.pane{position:absolute;inset:0}
  .tab .npanes{font-size:10px;line-height:1;padding:1px 4px;border-radius:8px;color:var(--pl-color-fg-muted,#9a9aa5);
    border:1px solid var(--pl-color-border,#26262b)}
  #err{padding:12px;color:var(--pl-color-status-error,#f87171)}
  /* find bar — floats over the top-right of the active terminal */
  #find{position:absolute;top:6px;right:14px;z-index:6;display:flex;align-items:center;gap:4px;padding:4px;
    background:var(--pl-color-bg-raised,#1a1a1f);border:1px solid var(--pl-color-border-strong,#3a3a42);
    border-radius:var(--pl-radius,6px);box-shadow:0 4px 16px rgba(0,0,0,.35)}
  #find[hidden]{display:none}
  #find input{font:inherit;font-size:12px;width:22ch;padding:3px 6px;background:var(--pl-color-bg,#0a0a0c);
    color:var(--pl-color-fg,#ededed);border:1px solid var(--pl-color-border,#26262b);border-radius:4px;outline:none}
  #find input:focus{border-color:var(--pl-color-focus,var(--pl-color-accent,#9b87f2))}
  #find.miss input{border-color:var(--pl-color-status-error,#f87171)}
  #find button{font:inherit;font-size:11px;min-width:24px;padding:2px 6px;background:transparent;color:var(--pl-color-fg-muted,#9a9aa5);
    border:1px solid transparent;border-radius:4px;cursor:pointer}
  #find button:hover{color:var(--pl-color-fg,#ededed);background:var(--pl-color-bg-hover,#24242a)}
  #find button.on{color:var(--pl-color-accent-fg,var(--pl-color-fg,#ededed));background:var(--pl-color-accent,#9b87f2)}
  #findn{min-width:5ch;text-align:right;color:var(--pl-color-fg-muted,#9a9aa5);font-size:11px;font-variant-numeric:tabular-nums}
  /* The scrollbar IS xterm's native .xterm-viewport bar (vendor overflow-y:scroll). At rest
     macOS WebKit (desktop app) & overlay-scrollbar browsers paint nothing to grab, so style
     it into a classic, always-visible, draggable thumb coloured from --pl-* tokens. The
     width is a FIXED 10px (never per-content): the viewport already reserves the gutter, so
     FitAddon's measured scrollBarWidth stays constant and there's no refit loop/flicker.
     Also override vendor's opaque #000 track to the pane bg (no black strip). */
  .xterm .xterm-viewport{background-color:var(--pl-color-bg,#0a0a0c);
    scrollbar-width:thin;scrollbar-color:var(--pl-color-border-strong,rgba(255,255,255,.18)) transparent}
  .xterm .xterm-viewport::-webkit-scrollbar{width:10px}
  .xterm .xterm-viewport::-webkit-scrollbar-track{background:transparent}
  .xterm .xterm-viewport::-webkit-scrollbar-thumb{background:var(--pl-color-border-strong,rgba(255,255,255,.18));
    border-radius:5px;border:2px solid transparent;background-clip:padding-box}
  .xterm .xterm-viewport::-webkit-scrollbar-thumb:hover,
  .xterm .xterm-viewport::-webkit-scrollbar-thumb:active{background:var(--pl-color-fg-subtle,#71717a)}
</style>
</head><body><div class="wrap">
  <div class="bar">
    <div class="tabs" id="tabs" role="tablist" aria-label="Terminals"></div>
    <button class="action" id="newtab" title="New terminal" aria-label="New terminal">
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3 8h10"/></svg>
    </button>
    <span class="sp"></span>
    <button class="action" id="splitRight" title="Split right" aria-label="Split right">
      <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="1.5" y="2" width="13" height="12" rx="2"/><path d="M8 2v12"/></svg>
    </button>
    <button class="action" id="splitDown" title="Split down" aria-label="Split down">
      <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="1.5" y="2" width="13" height="12" rx="2"/><path d="M2 8h12"/></svg>
    </button>
    <button class="action" id="focusMode" title="Focus pane" aria-label="Focus pane">
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 6V2h4m4 0h4v4m0 4v4h-4m-4 0H2v-4"/></svg>
    </button>
  </div>
  <div id="terms">
    <button class="action" id="restore" title="Restore layout" aria-label="Restore layout">
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 2v4H2m12 0h-4V2m0 12v-4h4M2 10h4v4"/></svg>
    </button>
    <span id="status" role="status">connecting…</span>
    <div id="staging" aria-hidden="true"></div>
    <div id="find" hidden role="search">
      <input id="findq" type="text" placeholder="Find" aria-label="Find in terminal" spellcheck="false" autocomplete="off">
      <span id="findn"></span>
      <button id="findCase" title="Match case" aria-pressed="false">Aa</button>
      <button id="findRe" title="Regular expression" aria-pressed="false">.*</button>
      <button id="findPrev" title="Previous (Shift+Enter)" aria-label="Previous match">↑</button>
      <button id="findNext" title="Next (Enter)" aria-label="Next match">↓</button>
      <button id="findClose" title="Close (Esc)" aria-label="Close find">×</button>
    </div>
  </div>
  <div id="err" hidden></div>
</div>
<script type="module">
// The DS kit owns the protoagent:init handshake (operator bearer + theme tokens) and the
// slug-aware token. ESM module → dynamic import. Fallback to a tokenless shim (standalone).
const kitReady = import(BASE + "/_ds/plugin-kit.js").catch(() => ({
  initPluginView(cb){ cb && cb(); }, getToken(){ return ""; }, apiFetch(p, i){ return fetch(BASE + p, i); }
}));

// Load the VENDORED xterm UMD bundles (served by this plugin — offline), then read their
// globals: xterm spreads its exports onto window (→ window.Terminal); each addon exposes
// window.<Name>.<Name>. Optional addons degrade: a missing one just disables its feature.
function loadScript(src){
  return new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = src; s.onload = res; s.onerror = () => rej(new Error("failed to load " + src));
    document.head.appendChild(s);
  });
}
const ST = BASE + "/plugins/terminal/static/";
const fail = (e) => { const el = document.getElementById("err"); el.hidden = false; el.textContent = "Could not load the terminal. " + e; throw e; };
const g = (name) => (window[name] && window[name][name]) || null;
// The WebGL addon is NOT awaited: panes open on the canvas renderer and terminal.js upgrades
// them to WebGL after the first paint (see its "renderer" section) — so the first mount
// never runs WebGL's long synchronous init on the console's main thread.
let app, kit, webgl;
try {
  // The vendored UMD bundles are independent. Fetch the module tree alongside them.
  const required = ["xterm.js", "addon-fit.js", "addon-web-links.js"].map((f) => loadScript(ST + f));
  const optional = ["addon-canvas.js", "addon-search.js", "addon-unicode11.js"].map((f) => loadScript(ST + f));
  webgl = loadScript(ST + "addon-webgl.js").then(() => g("WebglAddon"), () => null);
  [app, kit] = await Promise.all([import(ST + "terminal.js"), kitReady, Promise.all(required), Promise.allSettled(optional)]);
} catch (e) { fail(e); }
const xt = {
  Terminal: window.Terminal, FitAddon: g("FitAddon"), WebLinksAddon: g("WebLinksAddon"), CanvasAddon: g("CanvasAddon"),
  webgl, SearchAddon: g("SearchAddon"), Unicode11Addon: g("Unicode11Addon"),
};
app.boot({ kit, BASE, CFG: window.TERMINAL_CONFIG || {}, xt });
</script></body></html>"""
