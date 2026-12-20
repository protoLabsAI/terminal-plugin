# Terminal performance and session audit

## Reproduce the measurements

Open a fresh, disposable POSIX shell in each terminal. Match the grid and
scrollback, let the renderer settle, and run the following from this checkout.
The script prints about 24 MiB of text, so it replaces the visible history.
Leave the keyboard idle while it runs. It puts the TTY in raw mode and restores
the previous mode on exit.

```sh
python3 scripts/terminal_bench.py
```

The JSON includes the terminal dimensions, 100 cursor-position round trips
and three throughput samples each for plain ASCII and colored Unicode. Each
4 MiB burst ends with a cursor-position request. Timing ends when the program
reads the reply, so the parser has reached the end of the burst. The test does
not measure screen presentation, keystroke-to-pixel latency or GPU utilization.

## Results on one Apple Silicon Mac

Three runs per target at 136 columns × 38 rows, 5,000 lines of scrollback.
Throughput is the median of nine bursts per workload. Latencies are the
medians of the three runs' respective percentiles. The plugin ran in a native
macOS WKWebView with the real vendored xterm assets, a loopback FastAPI test
host and a real PTY. Alacritty 0.16.1 ran with an empty configuration plus the
same grid and scrollback. The full protoAgent desktop app, remote proxy and
Windows backend were outside this comparison.

| Target | Plain MiB/s ↑ | ANSI + Unicode MiB/s ↑ | Median response ms ↓ | p95 response ms ↓ |
|---|---:|---:|---:|---:|
| Plugin 0.10.0 (`ba368a7`) | 7.54 | 7.63 | 0.580 | 0.947 |
| Plugin 0.11.0 | 56.95 | 52.03 | 0.548 | 0.881 |
| Alacritty 0.16.1 | 57.65 | 55.87 | 0.040 | 0.994 |

The new plugin reached 99% of Alacritty's plain throughput and 93% of its
colored Unicode throughput here. Small round trips still cost about half a
millisecond more at the median. Run-to-run variation matters. An earlier set
on the same machine measured 49.04 and 50.20 MiB/s during development.
These figures are local observations, unsuitable as fixed CI thresholds.

## Findings and changes

- **PTY reads and transport.** macOS often returned about 1 KiB per read. The
  previous bridge paid for a trip through the event loop, JSON escaping and
  one WebSocket frame on every read. The reader now batches bulk reads up to
  64 KiB with a short refill window. Small initial reads return immediately.
  The view opts into `binary-v1` in its authenticated first frame. Controls
  stay JSON, and old clients still receive JSON output.
- **Slow viewers.** Completing a socket send said nothing about the parser's
  backlog. Each binary socket now has 128 KiB of credit, replenished by
  cumulative byte acknowledgements after xterm parses output. The server
  splits large replays into frames of at most 32 KiB and pauses PTY reads
  at four queued messages. Detach and takeover wake blocked tasks. A
  superseded viewer cannot type into or close its successor's session.
- **Renderer.** Software WebGL performed poorly on headless Chromium with
  SwiftShader. The deferred upgrade checks for a major performance caveat
  once and keeps canvas when the check fails. Hidden panes skip upgrades
  until visible. Title changes are coalesced per animation frame.
- **Reconnection.** A live parser reports its byte offset and can continue
  across a network gap. A new iframe starts with a fresh parser and receives
  bounded replay. A launch ID covers dismissal before the first session ID
  arrives. Output still has a finite history, and a fresh viewer of a full-screen
  application relies on the application repainting after resize.
- **Lifetime.** The old view requested permanent background mounting. Dismissal
  now allows unmounting. Page teardown aborts requests, stops timers and
  observers, disposes xterm and closes sockets without killing the shells.
  The server retains each shell, its reader and up to 262,144 characters of
  replay. Tiny writes share chunks. Idle input threads retire after 30 seconds.
  Detached programs can still consume CPU and memory, especially continuous
  producers. The default limit is 12 sessions and the default retention is
  30 minutes with a 30-second cleanup interval.

## Check dismissal and memory

1. In a test instance open a shell, set a variable, change directory and start
   a background job that prints a marker after a delay. Split the pane.
2. Dismiss the view by switching surfaces. Verify the iframe is gone and both
   entries at the gated `GET /api/plugins/terminal/sessions` show
   `attached: false`. The marker should be produced while the view is closed.
3. Reopen, verify the same session IDs and split, and check the variable,
   directory and marker. Repeat without growing the session count. Close the
   tab explicitly and confirm both IDs disappear.
4. Inspect settled heap snapshots of the containing page with the frame
   removed. Look for retained documents, listeners, canvases and sockets.
   Compare with the same parent between cycles.

A local sandboxed iframe harness using the console plugin kit passed 30 removals
and remounts in each of Chromium and WebKit. In Chromium, after a 300 ms settling
period and garbage collection, seven samples showed one document, 27 listeners
and about 1.96–2.00 MB of live JavaScript heap. An immediate sample in an
earlier run still included the unloading document. The checks cover retained
view objects and session identity. They do not establish bounds on native GPU
memory or a shell's child processes. The real-PTY tests also exercise collection
of old viewer queues, expiry and a reattach during another session's cleanup.
