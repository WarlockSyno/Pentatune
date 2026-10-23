# S7: one hardware worker for Ostrich and One ROM traffic

Design for ticket #19, item S7 (`.scratch/code-review-2026-10/issues/04-hardware-paths.md`).
Status: DESIGN ONLY, for owner review. No source or test file was changed to write it.
Base: `main` at 432e6db. Nothing here was run against hardware; every serial and flash path in
this repo is simulator-tested only (AGENTS.md, non-negotiable 1).

Owner decision (recorded in the ticket, 2026-10-22): one QThread worker, a serial command queue,
edit coalescing. This document grills that decision, fills in the parts the code cannot decide, and
cuts the work into slices that each leave `main` green.

Labels used on every claim:

- **OBSERVED** read in the code (file:line, tree at 432e6db) or in the installed pyserial 3.5 source.
- **INFERRED** reasoned from observed code or documentation, not run.
- **UNKNOWN** cannot be settled without hardware, Windows, or the owner.

Paths are relative to `src/tsmec/` unless they start with `tests/` or `docs/`.

---

## 0. Summary

Today every Ostrich and One ROM call runs on the GUI thread. A table edit emits `tune.edited`,
which calls `ostrich_push` synchronously (`app/main.py:1812`, `3148-3163`); a full write, a bind, a
bank check, PANIC and a One ROM commit are all plain blocking calls wrapped in a wait cursor. The
Ostrich read timeout is 1.0 s and the write timeout 3.0 s (`ostrich.py:107-110`); each One ROM peek or
poke is a subprocess with a 20 s timeout and a commit has 180 s (`onerom.py:83`, `155`, `170`). The
longest single GUI freeze the code allows is the One ROM save at about 240 s (section 1.2).

Design in one paragraph: a `HardwareService` (GUI side, a QObject) owns a `CommandQueue` (pure
Python, one lock, three priority classes, per-kind coalescing) and one `HardwareWorker` (a QThread
subclass whose `run()` loops on that queue; no `moveToThread`). The worker alone owns the device
object, the serial port or the One ROM temp dir, and its belief of what the device holds (`image`).
The GUI never hands the worker a live object: a command carries only immutable values
(`bytes`, ints, strings, frozen dataclasses), most importantly `binimage.cal_bytes(cal)`, a snapshot
of the whole cal region taken on the GUI thread. One op is in flight at a time, strictly FIFO inside a
class. Live pushes are level-triggered (they diff the wanted image against the worker's belief), so
a queued push is simply replaced by a newer one; full writes, commits, bank switches and anything that
reports a result are never merged. Failures travel back as a `HwFailure` carrying the driver's
message text unchanged, so the S6/S12 "mixed old and new bytes" messages survive. A pulled cable
means the in-flight op times out on its own (at most a few seconds) while the window stays alive;
the worker then closes the port itself and reports `link_lost`. Shutdown is explicit and ordered,
and the one op that must not be interrupted (the One ROM flash commit) blocks window close
instead of being killed.

The decisions that need the owner are in section 6.

---

## 1. Inventory: where the GUI thread talks to hardware today

### 1.1 Rules for reading the table

- "Sync result?" says whether the caller uses a return value or an exception to decide what the UI
  does next (Y) or fires and forgets (N). Y sites need a continuation after the move.
- "Bound" is the worst blocking time the code permits with a present but unresponsive device. It is
  INFERRED by adding the constants (read timeout 1.0 s and write timeout 3.0 s at `ostrich.py:107-110`;
  One ROM 20 / 120 / 180 s at `onerom.py:83,155,170`). A healthy Ostrich moves a 4K block in about
  45 ms (OBSERVED, comment at `ostrich.py:65`), so a healthy 32K read or write is about 0.4 s.
- A genuinely pulled USB cable may fail faster than the bounds (pyserial raises as soon as the OS
  reports the device gone: OBSERVED for Linux in `serialposix.py` `Serial.read`, which raises
  SerialException "device reports readiness to read but returned no data"). How Windows behaves is
  UNKNOWN. The bound is for a device that is present and silent (ECU unpowered behind a live FTDI,
  a stalled adapter, a hung `onerom` process), which is the case the ticket calls a freeze.

### 1.2 Ostrich and One ROM call sites on the GUI thread

All in `app/main.py` unless stated.

| # | Site | What it does | Bound | Sync result? |
|---|---|---|---|---|
| 1 | `1812` `tune.edited.connect(lambda: self.ostrich_push(manual=False))` | Every edit, undo, redo, `refresh_all` (`482-497`), `_changed` (`550-556`) fires a push. | see 2 | N (but the handler blocks) |
| 2 | `3148-3163` `ostrich_push` -> `LiveSync.push` (`ostrich.py:679-707`) | Per run of changed bytes, per 255-byte chunk: `W`, ack, then a read-back `R` (`ostrich.py:245-256`). | healthy: ms. Silent device: a chunk is write 3 s + ack 1 s + read-back write 3 s + read 1 s, about 8 s before the first failure raises | Y: byte count drives `_ost_values`, event log, status; exception drives `_ostrich_failed` |
| 3 | `2439` `update_lights` -> `live.in_sync()` -> `pending()` -> `_wanted()` (`ostrich.py:641-659`) | Rebuilds the whole wanted image from the live cal and diffs it, every second (`lights_timer`, `1829-1831`). No I/O. | CPU only, O(cal datums) + O(32K) | Y (light colour) |
| 4 | `2714-2752` `_ostrich_open_inner` | `Ostrich(port)` opens the serial port (`ostrich.py:107-110`), `detect()` (`ostrich.py:136-143`). | open: UNKNOWN (driver dependent); detect 1 s read (+3 s write) | Y: version string, success bool that `ostrich_connect` (`2692`) uses to fall back to the port list |
| 5 | `2699` `scan_ports` in `ostrich_connect` (`ostrich.py:411-433`); also `2692`, `1005` `portwatch.comports()` | Opens each likely USB port and probes it with a 0.3 s timeout (`ostrich.py:424`). Wait cursor only. | N ports x (open + 0.3 s) | Y: the list the dialog shows |
| 6 | `2772-2799` `_bind_ostrich` | `set_rw_bank`, then `LiveSync(dev, cal)` whose `__init__` does `read_rom` of 32K (`ostrich.py:638`), then `check_banks`, `_ost_values`. Called from connect (`2751`), tune load (`2569-2570`), Banks dialog accept (`3016`), write BIN (`3203`). | set_rw_bank up to 4 s; read_rom 8 blocks | Y: `self.live` and the flags drive three warning dialogs |
| 7 | `2801-2831` `check_banks` | `read_bank(n)` for the safe bank and bank B: each is `rw_bank`, `set_rw_bank`, `read_rom`, restore (`ostrich.py:311-317`). | 2 x (at least 4 commands + 8 blocks) | Y: verdict dict, modal warning |
| 8 | `2833-2853` `_bank_refused`, read at `2841` | Only when the cached verdict is "bad": re-reads the bank. Runs inside PANIC and A/B. | one `read_bank` | Y |
| 9 | `2861-2888` `ostrich_compare` | `_select_working_bank` (`2759-2767`: `set_rw_bank` then `rw_bank`), then `read_rom`, replaces `live.image`. | up to ~8 s + read_rom | Y |
| 10 | `2890-2915` `compare_on_connect` -> `ostrich_push(manual=True)` at `2913` | Modal choice dialog, then a manual push. | as 2 | Y |
| 11 | `2947-2969` `onerom_connect` | `OneRom()` + `detect()` = `onerom scan` subprocess (`onerom.py:97-111`). | 20 s | Y |
| 12 | `2971-3007` `onerom_commit` | `read_rom` (peek, 20 s), modal "turn the key off" question, `commit` (`onerom.py:159-171`, 180 s), `detect` (20 s), `read_rom` (20 s). | about 240 s in total | Y, and a modal question sits between the two I/O phases |
| 13 | `3018-3038` `ostrich_panic` (from the watchdog `1806` and F12) | `set_emulation_bank(safe)` (`ostrich.py:270-275`). Sets `self.panicked` only after success. | write 3 s + ack 1 s | Y (flag, status) |
| 14 | `3040-3052` `ostrich_resume`, `3057-3076` `ostrich_ab` | `set_emulation_bank`. | as 13 | Y |
| 15 | `3078-3111` `ostrich_copy_b` | A manual push, then `copy_bank` (`ostrich.py:302-309`: read a bank, write a bank, verify). | healthy about 1-2 s; stuck: tens of seconds | Y |
| 16 | `3113-3135` `ostrich_trace` start/stop; `3137-3146` `_trace_tick` every 200 ms (`trace_timer`, `1808-1809`, `3127`) | `start_trace` (`ostrich.py:342-355`), `trace_hits` (`ostrich.py:357-366`, reads only `in_waiting` bytes), `stop_trace` (`ostrich.py:368-381`, a drain loop of 1-byte reads, 1 s timeout when quiet). | tick: about 0; start/stop: 1-4 s | Y (hits update the tune view) |
| 17 | `3171-3203` `ostrich_write_bin` | Modal `preflight`, `_select_working_bank`, `write_rom` (`ostrich.py:159-186`: 8 blocks, verify pass, one retry per bad block, a one-block retry on a lost ack `188-211`), then restore point, `_bind_ostrich`. | healthy under 1 s; one failing block about 8 s | Y |
| 18 | `3205-3223` `ostrich_read_bin` | `_select_working_bank` + `read_rom`, then file write. | as 9 | Y |
| 19 | `3226-3254` `ostrich_disconnect` (also `3169` from `_ostrich_failed`, `3574` from `closeEvent`) | `stop_trace` (I/O, errors swallowed), `close()` (port close or One ROM `rmtree`), UI state reset. | up to ~1 s | N |
| 20 | `app/panels.py:536-603` `BanksDialog` | `emulation_bank`, `rw_bank` (`538`, `557`), `read_bank` (`576`), `write_bank` (`587`, `602`), under a wait cursor. The dialog holds the raw device object. | each as above | Y |
| 21 | `app/ui12.py:92-111` hardware check dialog | `hwcheck.ostrich_check` (`hwcheck.py:214-288`: open, detect, two reads, a write-back, banks, `read_rom`) on the GUI thread, pumping `QApplication.processEvents()` between steps (`ui12.py:90,95`). | sum of the above | Y |

Not GUI-thread hardware, but coupled to it:

- `ostrich_dev` and `live` are read in many places beyond the call sites: `_busy_ports` (`2616-2625`),
  `update_lights` (`2433-2442`), `_ost_status` (`2917-2931`, reads `dev.uncommitted`, `dev.version`),
  `_no_banks` (`2933-2945`, reads `dev.has_banks`, `dev.name`), `live.image` (`2821`, `2841`, `2858`,
  `2871`, `2877`, `2896`). Each of these is shared-state access that the move must replace (section 2.6).
- About twenty tests assign `w.ostrich_dev = Ostrich(sim)` directly and call the menu methods,
  asserting right after the call (`tests/test_app_smoke.py:123-189`, `test_round15.py:262-291`,
  `test_portwatch.py:223-245`, `test_review_fixes.py:103-114`, `test_cal_review.py:223-230`,
  `test_onerom.py:121-125`). They bind the compatibility requirement for slice 1.

### 1.3 Out of S7's scope, noted so nobody is surprised

- The ECU logger (`logger/sources.py`, `logger/protocol.py`) already reads on its own thread; the
  thread owns the port and closes it (`logger/sources.py:55-97`, `app/main.py:1161-1168`).
  `SerialSource(port, chans)` is constructed on the GUI thread at `app/main.py:1284` and `~1114`
  (port open on the GUI thread; short, not S7).
- `app/ui13.py` (DRB actuator dialog) does serial I/O on the GUI thread from a QTimer (`ui13.py:65`,
  `90`, `_keep_going`). Same class of problem, different ticket.
- `cli.py:510-543` drives `Ostrich` and `LiveSync` synchronously in its own process. It stays
  synchronous and must keep working, which constrains how `LiveSync` is split (section 2.6).

### 1.4 What already exists that the design reuses (the surprising part)

- **Threads already exist** and use the same pattern the worker will: `threading.Thread(daemon=True)`
  plus a small `QObject` of signals emitted from the thread: `_Pump` (`app/main.py:610-613`, thread at
  `1161-1168`), `_PortPump` (`1716-1718`, thread at `2644-2654`), `_BuildPump` (`1720-1722`, thread at
  `3480-3489`), the wideband reader (`logger/wideband.py:99`). OBSERVED.
- **A staleness guard exists**: `_gen` and `_stale()` drop signals from a stopped run
  (`app/main.py:1145-1148`). The design generalises it to a session generation.
- **No locks, queues or semaphores** exist anywhere in `src/tsmec` outside `emu/` (grep for
  Lock/RLock/Queue found nothing). The worker's queue lock will be the first. OBSERVED.
- **QTimers that do or gate I/O**: `lights_timer` 1 s (calls `in_sync`, CPU), `trace_timer` 200 ms
  (port read), `port_timer` 5 s (starts the scan thread, `portwatch.py:21`), `_try_reconnect` single
  shots for the logger (`1292`, `1301`). None of them is an Ostrich retry timer.
- **A cancelled write is already anticipated**: `write_rom` catches `BaseException` and prints the
  "mixed" note to stderr for "Ctrl-C or a cancelled write" (`ostrich.py:170-175`). OBSERVED.
  The design can lean on it (section 2.7) but must watch `_write_block_once_more` (`ostrich.py:196`),
  which catches plain `Exception` and retries: a cancellation raised as an ordinary exception would
  be retried, not honoured.
- **The One ROM and the port have fake seams already**: `OneRom(tool, serial, run=...)` takes an
  injectable runner (`onerom.py:66,71`, used by `tests/test_onerom.py` `FakeTool`) and `Ostrich`
  accepts any port-like object (`ostrich.py:101`, `SimulatedOstrich`).
- **`binimage.cal_bytes(cal)`** (`cal/binimage.py:19-23`) returns the cal region as immutable
  `bytes`, in the same order as `cal_layout` (both sort by `(line, col)`; the cal is contiguous from
  0x8000, `binimage.py:3-8`). That is the snapshot (section 2.6).
- **`CalFile._write` is not atomic**: it rewrites a line, then shifts the `col` of other datums on the
  same line (`cal/parser.py:358-368`). A reader on another thread can see a half-applied edit. OBSERVED.
  This is why the worker must never read the live `CalFile`.
- **Windows-specific**: keepawake uses `SetThreadExecutionState`, which is per calling thread
  (`app/keepawake.py:33-39`). It must stay on the GUI thread (section 2.10).

---

## 2. The worker

### 2.1 Object model, and what was rejected

Chosen: `HardwareWorker(QThread)` whose `run()` is a loop: take a command from a Python
`CommandQueue`, execute it against the device it owns, emit a result signal. `HardwareService` is a
`QObject` that lives in the GUI thread, owns the queue and the worker, and is the only thing the
window talks to. Signals are emitted from the worker thread; receivers are bound methods of GUI-thread
QObjects, so delivery is queued.

Why a custom queue and not the alternatives:

| Option | Why not |
|---|---|
| `QObject.moveToThread` + queued signals to slots | The queue is Qt's event queue: it cannot be inspected, so coalescing, priority and "drop everything on link loss" are impossible. A slot that blocks in a 1 s read also blocks delivery of a cancel signal, so cancel would have to bypass the queue anyway. |
| `QThreadPool` / `QRunnable` | No ordering guarantee unless `maxThreadCount=1`, and then it is a hidden FIFO with the same inspection problem. Thread lifetime is shared with other pool users and gives no join-with-timeout on shutdown. |
| `concurrent.futures.ThreadPoolExecutor(1)` | Same inspection problem; `shutdown` cannot cancel an in-flight future; threads are non-daemon since 3.9 and are joined at interpreter exit, so a blocked read hangs process exit. |
| Python `threading.Thread(daemon=True)` running the same loop | Technically the safest at interpreter exit (daemon threads are not waited on) and it matches the four existing pumps. Not chosen only because the owner chose QThread; it is kept as a fallback (D2 below). |

**D2, a decision to settle by experiment in slice 2, not by opinion.** A running QThread that is
destroyed or alive at process exit makes Qt print "QThread: Destroyed while thread is still running"
and abort. AGENTS.md records an unrelated shiboken exit abort (`none_dealloc`, exit 134) and
`docs/development.md` and `tests/conftest.py:176-195` record a second one: widgets destroyed twice by
PySide's exit hook (SIGBUS, 135). The design must therefore guarantee the thread is stopped before the
`QThread` wrapper can be collected. The loop is written as a plain function `_loop(queue, ...)` so the
same code runs under `QThread.run` or `threading.Thread`; slice 2 includes a subprocess test that
leaves a worker blocked in a fake read and exits the interpreter, and records the exit code for each
carrier. If QThread aborts there and the stop protocol cannot make it impossible, the carrier becomes a
daemon thread and the owner decision is amended (OPEN QUESTION 9).

Threads per connection: the worker thread is started lazily on the first command (Connect) and joined
at Disconnect, so a window that never connects (every test that does not touch hardware) never has a
thread. A new Connect starts a new thread and a new session id.

### 2.2 Ownership

Owned by the worker thread only, from Connect to Disconnect:

- the device object (`Ostrich` / `OneRom`), its serial port or temp dir, `tracing`, `_trace_buf`;
- `image` (what the worker believes the device holds, a `bytearray`), `image_valid`, `emu_bank`,
  `rw_bank` beliefs, `bytes_sent`;
- the `chunk_acked` scratch flag (`ostrich.py:113`).

Owned by the GUI thread only: the `CalFile`, undo and redo stacks, `QSettings` (bank numbers),
`eventlog`, keepawake, every widget and cursor.

Crossing the boundary: commands go GUI -> worker as frozen values; results go worker -> GUI as
signals carrying frozen values. The only direct cross-thread calls are `HardwareService.abort()`
(sets an `Event` and calls the port's `cancel_read`, section 2.7) and the queue's own locked methods.

### 2.3 Command types

`kind` determines class, coalescing, cancellability and what comes back. "Class" is the priority class
of section 2.4. Timeouts are per underlying I/O call, not per command (the drivers own them).

| Command | Class | Coalesce | Cancel (abort) | Returns |
|---|---|---|---|---|
| `Connect(port \| "sim" \| "onerom", sim_image)` | NORMAL | never | yes (before it succeeds, abandon) | `Connected(DeviceInfo)` |
| `Disconnect(abort=False)` | NORMAL, or URGENT when `abort=True` | never; supersedes everything queued | n/a | `Disconnected(uncommitted)` |
| `Bind(snapshot)`: set rw bank, read ROM, build belief, layout/firmware verdict | NORMAL | replaces a queued older `Bind` | yes | `Bound(image_bytes, firmware_ok, layout_bad, in_sync)` |
| `CheckBanks(safe, bank_b, work, ref_image, cal_len)` | NORMAL | never | yes | `BankVerdicts({n: why or None})` |
| `LivePush(snapshot)` | NORMAL | **yes**: latest wins (2.5) | no (atomic unit, 2.7) | `Pushed(n_bytes, image_bytes)` |
| `ManualPush(snapshot)` ("Send changes now", compare upload, copy-to-B pre-push) | NORMAL | merges into a queued LivePush/ManualPush; the survivor answers every waiter | no | `Pushed(...)` |
| `ReadRom(select_work_bank)` (compare, read BIN) | NORMAL | never | yes | `RomRead(bytes)`; also refreshes belief |
| `WriteRom(image, work_bank, forbid_running_bank)` | NORMAL | never | yes, with consequences (2.7) | `RomWritten`, updates belief |
| `WriteBank(n, image)`, `CopyBank(src, dst)`, `ReadBank(n)` | NORMAL | never | yes, with consequences | `BankWritten` / `BankRead(bytes)` |
| `GetBanks()` (Banks dialog state) | NORMAL | merges with a queued `GetBanks` | yes | `BankState(emulation, rw)` |
| `SetEmulationBank(n, reason)` (PANIC, back to working bank, A/B) | **URGENT** | never; a queued older `SetEmulationBank` is superseded by a newer one | no | `BankSwitched(n)` |
| `TraceStart(lo, hi)` / `TraceStop` | NORMAL | `TraceStop` cancels a queued `TraceStart` and vice versa | no | `TraceStarted` / `TraceStopped` |
| `TracePoll` | LOW | yes (at most one queued; dropped if anything else is queued) | no | `TraceHits(list)` |
| `OneRomCommit(image)`: `commit`, `detect`, read back, as one command | NORMAL | never | **no, never** | `Committed(ok)` |
| `Shutdown` | internal | n/a | n/a | thread exit |

Notes:

- `Bind` is the old `_bind_ostrich` I/O half (`app/main.py:2778-2779`): `set_rw_bank`, `LiveSync.__init__`'s
  `read_rom`. The GUI half (the three warning dialogs, `compare_on_connect`, `_ost_values`) runs in the
  `Bound` handler on the GUI thread.
- One ROM peek and poke are not commands. They are what `ReadRom`, `LivePush`, `WriteRom` do inside
  `OneRom.read`/`write`/`write_rom` (`onerom.py:123-157`); the worker calls the same driver methods.
- `OneRomCommit` replaces the three-step sequence at `app/main.py:2980-2996`. The modal "turn the
  key OFF" question (`2988`) sits between the read and the commit, so the flow becomes two phases:
  `ReadRom` (worker) -> question (GUI) -> `OneRomCommit(img)` (worker).
- Keepawake is not a command (section 2.10).

### 2.4 Queue discipline

- One worker, one in-flight op. Within a class, strict FIFO by submission order. No reordering by
  device address or by size.
- Three classes, served URGENT, then NORMAL, then LOW. URGENT exists only for `SetEmulationBank`:
  PANIC is a safety action and must not wait behind a queued bulk read. URGENT does not preempt the
  in-flight op (OPEN QUESTION 5); the added latency is at most one in-flight op, which for an
  Ostrich is about a second when healthy.
- The queue holds at most 16 entries. Anything beyond is rejected at `submit` with a visible message
  ("hardware busy"); coalescing keeps live traffic at one entry, so only user-driven commands can
  fill it.
- A **session** is the span from one Connect result to the next Disconnect or link loss. Every command
  carries `session`; the worker drops (and reports `superseded`) any command whose session is not the
  current one. Every result carries `session`; the service drops results from a dead session. This is
  the existing `_gen`/`_stale` idea (`app/main.py:1145-1148`) made general.
- A command that fails with a **fatal** error (anything that raised out of a device call: OstrichError,
  PushError, RomWriteError, VerifyError, OneRomError, SerialException) ends the session: the worker
  clears the queue, closes the device, emits `failed(...)` then `link_lost(session)`. This reproduces
  today's behaviour, where every failure goes to `_ostrich_failed` -> `ostrich_disconnect`
  (`app/main.py:3165-3169`): "Live updates are off until you reconnect". Non-fatal: argument errors
  (`ValueError` from range checks) and precondition refusals (layout mismatch before any byte is sent,
  car running the destination bank).
- Cancel semantics: queued commands can be cancelled individually by ticket (the ticket's waiters get
  `cancelled`). The in-flight op can only be abandoned, never rolled back (2.7).

### 2.5 Edit coalescing

**Why coalescing is safe for live pushes.** `LiveSync.push` is level-triggered: it computes
`_wanted()` (the whole wanted image) and sends the runs that differ from `self.image`
(`ostrich.py:641-648`, `679-697`). The command's effect depends only on the newest wanted image and the
worker's belief, not on how many edits led there. Replacing a queued push with a newer one therefore
loses nothing the device would otherwise have received, except intermediate states (OPEN QUESTION 1).
Merging per cell instead was rejected: the checksum fix-up byte at 0xFF50 (`ostrich.py:20,637`) is a
function of the whole image, so a per-cell command list would need the same whole-image recompute.

Rules:

1. A `LivePush` is merged into a queued (not in-flight) `LivePush` or `ManualPush` of the same session
   and `bind_gen`: the queued command keeps its queue position, takes the newer snapshot, and keeps
   every earlier ticket as a waiter. When it completes, all waiters get the same result. No ticket can
   hang.
2. A `ManualPush` merged with a queued `LivePush` makes the survivor a `ManualPush` (its result is
   reported as manual: the status text and event log differ, `app/main.py:3161-3163`).
3. An in-flight push is never altered. A new edit while one runs queues one pending push behind it.
   This keeps "runs ascending, checksum last" intact: aborting between runs would leave a bad checksum
   (the failure S6/S12 messages already describe).
4. A queued push is dropped, as superseded, by a later `Bind` of the same session (the bind re-reads
   the ROM and the GUI rebuilds the snapshot from the current cal), and by `Disconnect`.
   It is not dropped by `WriteRom`: the worker updates its belief on every successful write
   (`image = written bytes`), so a push queued behind a write stays correct. (A push queued behind a
   write that FAILS is moot: the session ends.)
5. Never merged, never dropped by supersession: `WriteRom`, `WriteBank`, `CopyBank`, `ReadRom`,
   `ReadBank`, `CheckBanks`, `OneRomCommit`, `Connect`, `Disconnect`, and a `SetEmulationBank`
   whose `n` differs from a queued one (the newer replaces the older, but both targets are never
   both sent: last intent wins; this is the one URGENT merge). Exception, slice 4b review: a PANIC
   (`SetEmulationBank.panic`) is never replaced by a switch that is not one (8.11.2, 8.11.7).
6. A `PushError` (partway failure) is never hidden by coalescing: the failure ends the session, so no
   later push runs and "heals" it silently (S12 noted a plain error "self-heals on the next push",
   `ostrich.py:633-643`; the session end removes that path). Pending coalesced pushes are reported
   as "N later change(s) not sent" in the event log.
7. Coalescing is natural batching only: when the worker is idle a push goes out immediately, so latency
   equals one push. There is no debounce timer in the base design (OPEN QUESTION 3).

**Undo and redo.** Undo, redo, History revert and `refresh_all` all end in `tune.edited`, hence in a
push of the current cal state (`app/main.py:558-564`, `482-497`). Because the push is level-triggered,
`Ctrl+Z` mid-burst just produces the newest snapshot; the undo stacks are never consulted by the
worker, and "every edit is one undo step" (AGENTS.md) is untouched. What changes: the Ostrich may never
see an intermediate value that existed between two coalesced edits.

**Interaction with the S6 "mixed old/new bytes" messages.** The text is built by the driver
(`ostrich.py:61-64`, `206-211`, `702-704`) and travels back unchanged inside `HwFailure.message`
(section 2.8). Nothing in the service rewrites or truncates it. The GUI shows it through the existing
`_ostrich_failed` text ("Ostrich error: ...\n\nLive updates are off until you reconnect."). The
`mixed` flag (`isinstance(e, PushError)`) is added so the busy UI and the close path can tell "failed
cleanly" from "device may hold mixed bytes".

### 2.6 Snapshot semantics and the thread-safety audit

**Exactly what is copied into a command.**

- `LivePush`/`ManualPush`/`Bind`: `cal_bytes: bytes` = `binimage.cal_bytes(cal)` taken on the GUI thread
  at submit time (O(cal datums), the same cost `_wanted()` pays today on every edit and every second,
  `app/main.py:2439`); `probes: tuple[(cname, offset, size, kind)]` for the layout check (curve point
  counts, word-curve 0xFF ends: `LiveSync.layout_mismatches`, `ostrich.py:661-677`), built once at bind
  from the datums' positions, not their values (the values come from `cal_bytes` at those offsets);
  `bind_gen: int`; `session: int`; `manual: bool`.
- Bulk commands: `image: bytes` (an immutable copy of the BIN; `Path(path).read_bytes()` is already
  `bytes`, `app/main.py:3178`), bank numbers read from `QSettings` on the GUI thread (`_banks()`,
  `2769-2770`), `ref_image: bytes` for `CheckBanks` (today `bytes(self.live.image)`, `2821`).
- Nothing else. In particular the worker never receives a `CalFile`, a `Datum`, a `Table`, a widget, a
  `QSettings`, or `self`.

`LiveSync` has to be split to make this true (slice 1): the I/O half (`image`, `push(cal_bytes,
probes)`, `bytes_sent`) becomes a worker-side `ImageSync` with no reference to a `CalFile`; the
cal-reading half (`cal_layout`, `_wanted` overlay, `layout_mismatches` probes) becomes pure functions of
`cal_bytes`. `LiveSync` stays as a thin compatibility class composing both, because `cli.py:538` and
many tests use it with a plain `CalFile` and synchronously.

**Audit of shared state.**

| State | Today | After |
|---|---|---|
| Serial port handle, `Ostrich`, `OneRom`, `SimulatedOstrich` | GUI thread only (no locking needed) | Worker only. Not thread-safe (`SimulatedOstrich` is plain Python state). Exception: `abort()` calls `port.cancel_read()`, which is meant to be called from another thread (pyserial 3.5 documents it; posix writes one byte to an abort pipe, `serialposix.py` `cancel_read`). |
| `Ostrich.name/has_banks/can_trace/version`, `OneRom.uncommitted` read by the GUI (`2927-2930`, `2936`, `3114`, `3240`) | Direct attribute reads | Copied into `DeviceInfo(name, version, has_banks, can_trace)` at Connect; `uncommitted` arrives as a field on each result and on `Disconnected`. The GUI never reads device attributes. |
| `LiveSync.image` (`bytearray`), read by the GUI at `2821, 2841, 2858, 2871, 2877, 2896` | shared, same thread | Worker owns it. Each `Bound`/`Pushed`/`RomRead` result carries `bytes(image)`; the GUI keeps `self.hw_image: bytes` (immutable). `in_sync()`/`pending()` become GUI-side pure functions of `(hw_image, cal_bytes)`. |
| `CalFile` and `Datum` (`parser.py:358-368` non-atomic `_write`) | GUI only | GUI only; never read by the worker. This is the main data race the snapshot removes. |
| `tune.ost_values`, `bin_values`, `mark_changes` | GUI | GUI, updated from result handlers. |
| `QSettings` (bank numbers, last port) | GUI | GUI. Commands carry the numbers. `portwatch.confirm` (`2757`) runs in the `Connected` handler. |
| `eventlog.add` (writes a file on every call, `app/eventlog.py` `add`) | GUI | GUI only; the worker uses `logging`. Handlers log. |
| keepawake (`AWAKE.hold/release`, `2749`, `2965`, `3246`) | GUI | GUI, in the `Connected`/`Disconnected` handlers. Not in the worker: on Windows `SetThreadExecutionState` is per-thread (`keepawake.py:33-39`) and the worker thread is short-lived. |
| `QApplication.setOverrideCursor` (wait cursor around every op, e.g. `2697`, `2776`, `2811`, `2868`, `2952`, `2992`, `3099`, `3185`) | GUI | Replaced by the busy indicator (2.9). Qt requires cursor calls on the GUI thread. |
| `self._connecting`, `_ost_port`, `_busy_ports()` (`2639`, `2716`, `2616-2625`) read by the portwatch scan thread | GUI flags | `_connecting` stays True from Connect submit until `Connected`/`failed` (otherwise the 5 s scan thread can probe a port the worker is opening: `portwatch.probe_ostrich` opens with `exclusive=True`, `portwatch.py:179`). `_ost_port` is set at submit time. |
| `sys.stderr.write` in `write_rom` (`ostrich.py:174`) | GUI thread | worker thread; harmless. |
| `trace_map`, `tune.trace`, `set_trace` | GUI | GUI, from `TraceHits`. |
| Signal delivery | n/a | Worker emits; receivers must be bound methods of GUI-thread QObjects. A lambda or free function connected to a signal has no thread affinity and runs in the emitting thread (the pitfall). A test asserts the handler's thread id (section 3). |

**A second race the snapshot does not remove: worker-side authority.** A GUI check followed by an async
command is a time-of-check/time-of-use gap. `BanksDialog._running_check` reads `emulation_bank()` and
only then lets `write_bank(dst)` run (`panels.py:554-587`). With a queue, PANIC can slip in between,
and the write would then land in the bank the car is running. Rule: **safety preconditions are
re-validated on the worker immediately before the op**, from the worker's own `emu_bank` belief and one
fresh `emulation_bank()` read. The GUI check stays as an early, friendly refusal; the worker check is
the authority. Same for `_bank_refused` (`2833`): the verdict used by PANIC is the cached one, as
today, so the happy PANIC path does no read (`2835`: `if not why: return False`).

### 2.6.1 Tune load, Banks dialog, edits with ops in flight

- Tune load (`_load` -> `_loaded` -> `_bind_ostrich`, `app/main.py:2542-2570`): bumps `bind_gen`,
  submits `Bind(new snapshot)`. Older queued pushes are dropped (rule 4). An in-flight push (old
  tune) finishes first; its result arrives with an old `bind_gen` and updates only `hw_image`, not the
  tune marks. The `Bind` then re-reads the ROM, so the belief is correct whatever the old push did. Until
  `Bound` arrives, `self.live`-equivalent state is "binding" and edits do not submit pushes (no stale
  layout probes; `edited` handlers check `bound_for is self.tune.cal`).
- Edits during a bulk write: queue one coalesced push behind it. After a successful `WriteRom` the
  worker's belief is the written image (so the push diffs correctly) and the GUI's follow-up `Bind`
  supersedes the pending push (rule 4). Net effect: the same end state as today, reached without the
  write blocking the edit.
- Modal dialogs that need the answer before continuing (Banks dialog, write BIN preflight): see 2.9,
  `run_blocking`.

### 2.7 Timeouts and cancellation

What can be interrupted, OBSERVED/INFERRED per mechanism:

- **Blocked pyserial read (Linux):** `cancel_read()` writes a byte to an abort pipe; the `select` in
  `Serial.read` wakes, drains it and breaks, so the read returns short (OBSERVED, `serialposix.py`
  `read`). The driver then sees a short read and raises `OstrichError("... (timeout)")`
  (`ostrich.py:121-129`). Two traps: (a) `cancel_read` when no read is waiting leaves the byte in the pipe
  and the NEXT read returns short immediately (the pipe is drained only inside `read`); (b) a cancelled
  read is indistinguishable from a timeout, and `_write_block_once_more` and `_restore_rw` retry on
  `Exception`, so a cancel would be silently retried.
- **Windows:** pyserial 3.5's win32 backend also has `cancel_read`/`cancel_write`; I did not read it here.
  INFERRED that it behaves like posix. UNKNOWN on real adapters, and UNKNOWN whether `close()` on a
  removed COM port can itself block (reports exist for some drivers).
- **Blocked write:** `cancel_write()` exists on posix and covers the 3 s write timeout. INFERRED same
  caveats.
- **One ROM subprocess:** `proc.run_tool` uses `subprocess.run` (`proc.py:14-17`), which another thread
  cannot interrupt. A Popen-based variant with a registered handle can be killed. What killing does to
  the board is UNKNOWN for `poke` (RAM image half-updated, same "mixed" situation) and, for `program`,
  potentially destructive: it rewrites the board's flash and restarts it (`onerom.py:159-171`).

Design:

1. **Driver seam (slice 3, behaviour-preserving when not cancelled).** `Ostrich` gets
   `self._cancel = threading.Event()` and `abort()` = `set()` + `cancel_read()` + `cancel_write()`
   (errors swallowed). `_read` checks the flag after a short read and raises
   `OperationCancelled`. `OperationCancelled` derives from `BaseException`, so it passes through
   the `except Exception` retry blocks, reaches `write_rom`'s existing `BaseException` branch
   (`ostrich.py:172-175`, "a cancelled write") and the mixed-bytes note is still emitted. `_on_bank`
   (`ostrich.py:319-332`) catches `BaseException` and tries `_restore_rw`; once aborted that I/O is
   skipped (the session is being abandoned and `Bind` re-selects the working bank on the next connect,
   `app/main.py:2778`).
2. **Cancel means abandon, never recover.** After `abort()` the worker closes the port itself (it owns
   it), marks the session dead, emits `failed(cancelled, mixed=True if a bulk write had started)`,
   then `link_lost`. The next connection starts from a fresh `Bind`. We never try to resume or restore
   after a cancel.
3. **One ROM:** `OneRom._cli` passes a cancel `Event` to the runner; the default runner (a new
   `proc.run_tool(..., cancel=event)`) uses `Popen`, polls `communicate(timeout=0.1)` and kills the child
   when set. `peek`/`poke`/`scan` are abortable (a killed `poke` marks the session mixed, like a
   partial push). `OneRomCommit` is **never aborted**: `abort()` on a commit in flight is a no-op and
   the window refuses to close (2.10, OPEN QUESTION 4).
4. **No sleeps and no unbounded waits in the worker.** `RETRY_PAUSE` is 0.05 s (`ostrich.py:66`) and stays;
   the commit/poke waits are the subprocess's own.
5. **Timeouts stay in the drivers** (1.0 s read, 3.0 s write, 20/120/180 s One ROM). The service adds only
   a GUI-side "not responding" watchdog (2.9) that never kills anything by itself.
6. A live push is an atomic unit and is not abortable by the service: aborting between runs leaves a bad
   checksum, which is worse than waiting at most one chunk's timeouts. If the port is truly stuck the
   driver's timeouts end it within the bound in section 1.

Consequences for Ostrich state after an abort: the device may hold mixed bytes (any bulk write or
multi-chunk push), the rw bank may be left on a non-working bank, tracing may still be streaming. All
three are re-established by the next `Connect` + `Bind` (`set_rw_bank` at bind, `app/main.py:2778`;
`_select_working_bank` before writes, `2759-2767`; `detect()` resets the input buffer,
`ostrich.py:136-138`, and `start_trace` is only entered on request). The GUI shows the S6 message after
any abort that had written bytes.

### 2.8 Error reporting back to the GUI

Signals on `HardwareService` (all carry `session` and `ticket`):

- `connected(ticket, DeviceInfo)`, `bound(...)`, `result(ticket, kind, payload)` for every success,
- `progress(ticket, done, total, text)` for block loops ("block 3 of 8"),
- `failed(ticket, HwFailure)`,
- `superseded(ticket, by_ticket)` (informational; waiters receive the survivor's result as a normal result),
- `busy_changed(bool, label, cancellable)`, `link_lost(session, HwFailure)`, `idle()`.

`HwFailure(message: str, kind: str, mixed: bool, fatal: bool, partial: bool)`:
`message = str(exc)` unchanged; `kind` the class name (`PushError`, `RomWriteError`, `VerifyError`,
`OstrichError`, `OneRomError`, `ValueError`, `SerialException`, `OperationCancelled`, `LinkLost`);
`mixed = isinstance(exc, PushError)` (RomWriteError is a PushError, `ostrich.py:69-70`), also true for an abort
after a bulk write began; `fatal` per 2.4. Exceptions are not passed across threads (tracebacks hold
frames that reference worker state); the traceback goes to `logging` in the worker.

GUI handlers: `failed` -> the existing `_ostrich_failed(e)` body (event log "fault", the modal box with
the unchanged text and "Live updates are off until you reconnect", `ostrich_disconnect`,
`app/main.py:3165-3169`) when `fatal`; a status-bar message when not. A modal box from a queued signal
is fine on the GUI thread, but only one may be open at a time: a `_hw_error_open` guard drops duplicates
from a flood of failed pushes (the queue is cleared on the first fatal failure, so at most the
in-flight op reports).

### 2.9 UI state while busy

- The wait cursor on every operation goes away. A status-bar busy widget shows the in-flight label
  ("Writing BIN: block 3 of 8", "One ROM: saving to flash, keep the key off") from `busy_changed` and
  `progress`; a Cancel button appears only if the op is cancellable (`Cancel` -> `abort()`; for the
  commit there is none).
- Live pushes do not show a busy state unless one has been in flight for more than 500 ms (otherwise the
  status bar flickers on every edit). The Ostrich light (`ost_light`) shows "sending..." in that case.
- **Not responding** (cable pulled mid-op, INFERRED to be the common case): `lights_timer` (1 s,
  `1829`) asks the service for `inflight_age()`; above 2 s the light goes `warn` ("Ostrich not
  answering, op running for N s"), above the driver bound plus margin it offers "Abandon" (= `abort()`).
  The window stays interactive throughout. Nothing is killed automatically.
- Enabled/disabled while busy: bulk commands (Write BIN, Read BIN, Banks, Copy to B, Compare, One ROM
  save, Connect) are disabled while any bulk or connect op is queued or in flight, via one
  `_hw_busy_changed` slot that sets `QAction.setEnabled`. Live editing, undo/redo and save stay enabled.
  PANIC (F12), A/B (F9) and Back-to-working-bank are never disabled; they go to the URGENT class.
  Disconnect stays enabled and becomes "Disconnect (abandon)" when a cancellable op is in flight.
- **Blocking dialogs that need an answer inline** (Banks dialog, hardware check dialog, write BIN
  preflight then write): use `HardwareService.run_blocking(cmd)`, which submits and spins a local
  `QEventLoop` (excluding user input events) until that ticket resolves. It keeps repaint alive and
  reuses the existing modal structure so most Y-rows of the table port mechanically. Its hazards are
  re-entrancy (timers and `closeEvent` run inside it) and are why the close path (2.10) checks
  `service.busy` explicitly. Flows with no inline dependency (live push, trace, bind, panic) use
  callbacks via signals and never nest a loop. `hwcheck.ostrich_check` already pumps `processEvents`
  (`ui12.py:90,95`); the dialog keeps its structure, but its device I/O goes through a private
  `HardwareService`/worker instance (it opens its own port, `hwcheck.py:224`).

### 2.10 Lifecycle: connect, tune load, window close, shutdown order

**Connect.** `ostrich_connect`/`onerom_connect` submit `Connect`; `_connecting = True` until
`connected` or `failed`; the port-list fallback (`2692-2712`) moves into the `failed` handler; the
auto-detected-port path stays a quick `Connect(found, quiet=True)`. The synchronous `scan_ports`
(`2699`) moves into a worker-thread call via the existing `_PortPump` pattern or a `ScanPorts`
command (an open question for slice 4: it is not device I/O on an owned port).

**Window close with ops in flight** (`closeEvent`, `app/main.py:3561-3575`). After `_maybe_save` and the
logger shutdown (unchanged, `3562-3573`):

1. If the service is idle: `shutdown()`.
2. If a live push or a trace poll is in flight: wait for it (bounded by the driver timeouts, so the
   window holds for at most a few seconds, with the busy label visible), then `shutdown()`.
3. If a cancellable bulk op is in flight: default is to wait for it, up to a cap (say 15 s), then
   `abort()`; after an abort that had written bytes, show the S6 "mixed" text in a blocking message box
   before the window closes. OPEN QUESTION 4 asks whether the owner prefers abort-immediately or a refusal.
4. If `OneRomCommit` is in flight: `ev.ignore()` and a message ("The One ROM is saving to its flash.
   Closing now could damage it. Wait for it to finish."). The window cannot be closed until it ends.

**`shutdown(timeout_ms)` order (designed around the exit aborts in AGENTS.md and
`tests/conftest.py:176-195`):**

1. Mark the service closing; reject new submits.
2. Disconnect every service signal from window slots (a result must not land in a window being
   destroyed): `signal.disconnect` on the service's own signals, then `blockSignals(True)`.
3. Clear the queue (waiters get `cancelled`, silently).
4. `abort()` only if step 2 of close policy decided so; otherwise let the in-flight op finish.
5. The worker, on its stop flag, closes the device (it owns it; same rule as the logger,
   `logger/sources.py:93-97`: "the reading thread owns the port, so it shuts the link"), then leaves
   `run()`.
6. `QThread.wait(timeout_ms)` from the GUI thread. Never block the worker's exit on a queued signal:
   the worker only ever emits (queued) and never uses `BlockingQueuedConnection`.
7. Only after `wait()` returns True: drop the reference and `deleteLater()` the service. If `wait()`
   times out, do NOT delete or let the Python wrapper be collected (that is the "Destroyed while thread
   is still running" abort): park it in a module-level `_ORPHANS` list, log it, and carry on closing.
   Whether an orphaned running QThread still aborts the process at exit is exactly what the slice-2
   subprocess experiment measures (D2).
8. `AWAKE.release("ostrich")` and the status-bar message stay on the GUI thread afterwards.

Tests never leave a worker running: the threaded fixture's finalizer calls `shutdown(2000)` and asserts
`not thread.isRunning()`, and the session QApplication teardown is unchanged (`tests/conftest.py:183-195`).

### 2.11 Reconnect after a cable pull

1. The in-flight op fails by its own timeout or by SerialException (bounded, section 1). The GUI
   stays responsive and shows "not answering" meanwhile.
2. The worker marks the session fatal, closes the device (S8 already made `Ostrich.close()` swallow
   errors, `ostrich.py:115-119`, and `SmecLink` close always release the port; the worker adds "close
   before reporting", so by the time the GUI hears `link_lost` the COM port is released), clears the
   queue, and emits `failed` then `link_lost`.
3. The GUI runs the existing disconnect path (live off, `ost_values` cleared, `panicked` reset, keepawake
   released, `3226-3254`) and shows the unchanged error text. One ROM with `uncommitted` set also shows
   the "live changes lost at next key-off" warning (`3240-3244`), now sourced from the `Disconnected`
   payload instead of reading the dead device.
4. Re-finding the adapter is the existing portwatch scan (every 5 s, `portwatch.py:21`), which follows the
   USB serial number across a COM renumbering. Reconnect remains a user action (Ostrich > Connect).
   An optional "Reconnect" button on the error box would just submit `Connect(last_port)`; not in S7.
5. A new Connect starts a new session id and thread. Edits made while disconnected are not queued
   anywhere; after the next `Bind` the existing compare-on-connect flow (`2795-2796`) resolves any
   difference.

---

## 3. Test plan (no hardware, no private fixtures)

Rules: synthetic data only (`tests/synth.py`, `synth_mpt`); no `time.sleep`; synchronisation by
`threading.Event`, Qt signals, and posted-event counters; a failsafe timeout on every wait that fails the
test with a message instead of hanging. Nothing opens a real port or runs a real `onerom`.

### 3.1 Fakes (new, `tests/hwfakes.py`)

- `FakePort`: wraps `SimulatedOstrich` semantics and adds gates. `gate_read: threading.Event` (the next
  `read` blocks until it is set), `reached: threading.Event` (set when the worker enters the gated
  read), `cancel_read()` (sets a flag and releases the gate; the read then returns short, like pyserial),
  `pull()` (subsequent `read` returns short after the gate, `write` raises `SerialException`),
  `writes: list[bytes]` for assertions, `closed` flag, `cancel_calls` counter, and a
  `strict_thread` option that records `threading.get_ident()` of every call so a test can assert the
  GUI thread never touched it.
- `FakeRunner` for One ROM: `FakeTool` from `tests/test_onerom.py` plus a gate and a `kill` hook so a
  blocked `peek` can be cancelled; records argv in order.
- `inline` executor: runs a command synchronously in the caller's thread and delivers the result by
  direct call. Used by the migrated legacy tests (slices 1 to 6) so they keep asserting right after the
  call.

### 3.2 Pure unit tests (no Qt, no threads): `CommandQueue`

- FIFO within a class; URGENT before NORMAL before LOW; LOW dropped when NORMAL is queued.
- Coalescing: submit `LivePush` x N with distinct snapshots; `take()` yields one command holding the
  last snapshot and N waiters; nothing is lost from the ticket list.
- A `ManualPush` merged into queued `LivePush`s becomes manual; a `LivePush` is not merged into an
  in-flight command (it queues behind).
- Never-coalesce table: parametrised over every kind in 2.3; `WriteRom` x2 yields two commands;
  `OneRomCommit` x2 yields two; a `LivePush` between two `WriteRom`s is kept in order.
- Supersession by `Bind` and `Disconnect`; stale-session and stale-`bind_gen` commands are dropped with
  `superseded`.
- Cap of 16: the 17th NORMAL submit is rejected with a message; coalesced pushes never grow the queue.
- Fatal failure clears the queue and resolves every ticket exactly once (property: no ticket is resolved
  twice, none is left pending).

### 3.3 Worker tests with fake devices (QSignalSpy / local QEventLoop, offscreen)

- **Ordering and results:** submit Connect, Bind, LivePush, WriteRom; assert signal order and payloads
  against `SimulatedOstrich` memory; assert every device call happened on the worker thread id and none
  on the test thread.
- **Coalescing end to end:** gate the worker inside op A, submit five pushes with five snapshots,
  release; assert the fake port saw exactly one push after A, equal to a push of snapshot 5, and that all
  five tickets received the same `Pushed`.
- **Error propagation and S6 text:** make the fake port fail the second block of `WriteRom` and the
  retry; assert `failed.message` equals the exact `RomWriteError` string (compare with the string the
  driver raises in a synchronous run of the same script) and `mixed=True`, then `link_lost`. Same for a
  `PushError` from a failing second chunk (`tests/test_hardware_paths.py` has the synchronous
  precedent).
- **PushError is never healed by coalescing:** fail a push; queue two more; assert none runs and the
  event reports "2 later change(s) not sent".
- **Cable pulled mid-op does not block the GUI:** gate a read, submit `WriteRom`; wait on `reached`; then
  drive the GUI loop with a self-reposting `QTimer.singleShot(0)` counter to 2000 iterations while the
  gate is still closed; assert the counter reached 2000 and `failed` has not fired (proves the loop ran
  while the worker was blocked). Then `port.pull()` and release; assert `failed`, `link_lost`,
  `port.closed`, and that the busy/idle signals fired.
- **Abort:** gate a read, call `abort()`; assert `cancel_calls == 1`, the op fails with
  `OperationCancelled`, the retry in `_write_block_once_more` did NOT run (`writes` unchanged after the
  abort), the port is closed by the worker, and `mixed=True` when a block had been written.
- **One ROM:** gated `peek` is killed by abort (`kill` hook called); `OneRomCommit` ignores `abort()` and
  completes; `uncommitted` arrives on `Disconnected`.
- **Priority:** gate on a `ReadRom`, submit `WriteBank` then `SetEmulationBank`; assert the emulation
  switch runs before the write after the gate opens.
- **Worker-side precondition (TOCTOU):** make `emulation_bank()` return the destination bank after the
  GUI check passed; assert `WriteBank` refuses and writes nothing.
- **Thread affinity of handlers:** connect a bound method of a QObject and a lambda; record thread ids;
  assert the bound method ran on the GUI thread and document that the lambda would not (the rule in 2.6).
- **Shutdown with ops in flight, no abort:** (a) gate a read, call `shutdown(timeout)`, release, assert
  `wait()` True, port closed, no signal reached a disconnected window; (b) shutdown while a gated op
  never releases: assert the service parks itself in `_ORPHANS`, no exception, and the test then
  releases the gate and joins in the finalizer.
- **Exit behaviour (slice 2 experiment):** a subprocess test (`sys.executable -c ...`, offscreen) starts
  a worker blocked in a fake read and lets the interpreter exit; it asserts the exit code and records it
  for both carriers (QThread and daemon thread). It is the evidence for D2.
- **pyserial contract test:** with `serial.serial_for_url("loop://")` (pure software, no port), assert
  that `cancel_read()` from another thread ends a blocked `read(n)` with a short result, and that a
  stray `cancel_read()` with no reader pending does or does not make the next read return short
  (documents trap (a) of 2.7 for each OS CI runs on; skipped if the backend lacks the method).

### 3.4 GUI smoke (offscreen), extending `tests/test_app_smoke.py`

- Fixture `hw_threaded` builds the window with the threaded service and `SimulatedOstrich` behind a
  gated `FakePort`. Connect through the menu action; wait on `connected` with a local QEventLoop
  and a failsafe timer.
- "Event loop stays responsive": with the worker gated mid-push, post 2000 self-reposting zero-delay
  events and call `app.processEvents()` between batches; assert the window's `statusBar` text updated
  to the busy label and `isEnabled()` of the edit widgets is still true. Deterministic, no wall-clock
  assertion.
- Edit burst: change a cell 50 times through `cal.edit`/`tune._changed` with the worker gated; release;
  assert one push went out and the Ostrich memory equals the final cal.
- Disconnect and close with the worker gated: `w.close()` returns promptly after `abort()`; no process
  abort (the session teardown in `tests/conftest.py:183-195` still runs clean).
- Legacy tests keep using `inline` and need no change until the last slice; a CI guard asserts at
  least one threaded GUI test exists, so "all tests inline" cannot hide a broken threaded path.

### 3.5 What cannot be tested here

Real FTDI or One ROM timing, Windows `close()` of a removed port, real `onerom` kill behaviour,
the true freeze duration on a pulled cable. These stay UNKNOWN until a bench session; the design
records them as checks for `docs/bench-runbook.md` (section 6, question 10).

---

## 4. Staged implementation plan

Every slice: separate branch, one agent session, ruff clean, `QT_QPA_PLATFORM=offscreen pytest -q` and
`python scripts/check_all.py --quick` green, CHANGELOG line under Unreleased. Slices 1 to 6 leave the
app behaviour identical (the threaded path is behind `TSMEC_HW_THREADED=1` / a hidden setting, default
off). Slice 7 flips the default.

| # | Slice | Files | Tests | Size | Risk | Rollback |
|---|---|---|---|---|---|---|
| 1 | **`HardwareService` with an inline executor, no threads.** New `hw/` package: `commands.py` (frozen command and result dataclasses, `HwFailure`), `service.py` (submit, signals, `run_blocking`, inline executor), `imagesync.py` (the I/O half of LiveSync). Split `LiveSync` into `ImageSync` + pure snapshot functions; keep `LiveSync` as a compatibility wrapper for `cli.py` and tests. Switch the GUI call sites of section 1.2 to submit-and-handle through the service; the inline executor runs them synchronously so every legacy test still passes. `DeviceInfo` replaces attribute reads of the device. | `hw/*` (new), `ostrich.py` (split, no behaviour change), `app/main.py` (about 20 sites), `app/panels.py` (BanksDialog), `app/ui12.py` | all existing tests unchanged and green; new: `ImageSync` equals `LiveSync` byte for byte on random edits (property test over synthetic cals), `HwFailure` text equals the exception text, `DeviceInfo` copy | M-L (the widest slice; mechanical) | medium: many call sites; sync-return flows become handler pairs | `git revert` the slice; nothing else depends on it |
| 2 | **`CommandQueue` + `HardwareWorker`, not wired.** Queue (pure Python), coalescing rules, priority, caps, session/bind_gen supersession; worker loop with the carrier decision (D2); fakes in `tests/hwfakes.py`; the exit-code subprocess experiment; the pyserial `loop://` contract test. | `hw/queue.py`, `hw/worker.py` (new), `tests/hwfakes.py`, `tests/test_hw_queue.py`, `tests/test_hw_worker.py` | sections 3.2, 3.3 except the abort and One ROM kill tests | M | low (new files only; nothing imports them yet) | delete the files |
| 3 | **Driver cancel seams.** `Ostrich.abort()` and `OperationCancelled` (BaseException); `_read` checks the flag; `_on_bank` skips restore after abort; `proc.run_tool(cancel=)` Popen variant; `OneRom._cli` passes the event; `OneRomCommit` marked uncancellable. Behaviour identical when never cancelled. | `ostrich.py`, `onerom.py`, `proc.py` | abort tests of 3.3; the existing `tests/test_ostrich*.py`, `tests/test_onerom.py`, `tests/test_hardware_paths.py` unchanged; a test that an ordinary timeout still retries once (cancel did not break S6) | S-M | medium: touches the S6/S8/S11 hardening; one regression would be a lost retry | revert; slice 4 only needs `abort()` for the stuck-port UI and can ship a no-op `abort()` first |
| 4 | **Threaded connect, bind, live push, trace, panic/bank switches** behind the flag. `Connect`, `Disconnect`, `Bind`, `LivePush`/`ManualPush` with coalescing, `TraceStart/Stop/Poll`, `SetEmulationBank` (URGENT, worker-side precondition). `edited` handler snapshots `cal_bytes` and submits; handlers update `hw_image`, marks, status. `_connecting` kept true across the async connect. May split 4a (connect, bind, live push) and 4b (trace, banks switches). | `app/main.py`, `hw/service.py` | threaded GUI smoke (3.4), coalescing e2e, TOCTOU, PushError-not-healed, `_connecting` race (scan thread may not probe a port being opened) | L (split in two sessions if needed) | medium-high: this is the user-visible behaviour change | flag off restores inline; full revert if needed |
| 5 | **Threaded bulk ops and One ROM.** `WriteRom`, `ReadRom`, `WriteBank`, `CopyBank`, `ReadBank`, `CheckBanks`, `GetBanks`, `OneRomCommit` (the two-phase flow), the Banks dialog and `ostrich_write_bin`/`read_bin`/`compare`/`copy_b` on `run_blocking`; progress signals from the block loops (`ostrich.py` gains an optional `progress` callback, default None). | `app/main.py`, `app/panels.py`, `ostrich.py` (callback), `onerom.py` | ordering, error text, S6 messages through the worker, One ROM commit atomicity (abort ignored) | M-L | medium: the modal flows; `run_blocking` re-entrancy | flag off; revert |
| 6 | **Busy UI, close and shutdown protocol, "not answering".** Busy widget, action enable/disable, Abandon, `closeEvent` policy of 2.10, `shutdown()` order, `_ORPHANS`, the "not responding" light. | `app/main.py`, `hw/service.py`, a small `app/busy.py` | close with gated op (no abort, S6 text on abort), shutdown tests of 3.3, event-loop-responsive smoke | M | medium: exit-time crashes are the historical weak spot (AGENTS.md) | flag off; revert |
| 7 | **Flip the default and document.** Threaded service on by default in `run()`; tests keep `inline` unless a fixture asks; `docs/features.md`, `docs/bench-runbook.md` (the new bench checks), CHANGELOG, ticket #19 S7 ticked; a docs index entry. Remove nothing yet (the inline executor stays; it is the test executor). | `app/main.py` (default), docs | full `check_all.py`, `pytest -rs` skip count unchanged | S | low if 4 to 6 held | one-line default flip back |

Each slice also states, in its commit body, what was NOT run (hardware, Windows) per CONTRIBUTING.md.

Slices 2 and 3 are independent of 1 and of each other and can run in parallel in separate worktrees.

---

## 5. Failure modes, on real hardware and on Windows, and what mitigates each

Nineteen failure modes follow.

1. **Stale state: `LivePush` built for the wrong tune.** A tune load races a queued push; the push
   would diff old cal bytes against a new layout. Mitigation: `bind_gen` on every command, worker drops
   mismatches, `edited` does not submit until `Bound`, probes travel with the snapshot (2.6.1).
2. **Torn read of the cal.** The worker reads `CalFile` mid-edit (`parser.py:358-368`). Mitigation: it
   never does; the snapshot is taken on the GUI thread; a test makes the worker crash if handed a
   `CalFile`.
3. **Lambda connected to a worker signal runs on the worker thread** and touches widgets (crash or
   silent corruption). Mitigation: handlers are bound methods of GUI QObjects, a lint-style test
   greps the service wiring for `lambda`, and the thread-affinity test of 3.3.
4. **Cancelled read is retried instead of honoured** (`_write_block_once_more` catches Exception).
   Mitigation: `OperationCancelled` is a `BaseException`; a test proves no write follows an abort.
5. **Stray `cancel_read` poisons the next read** (pipe byte left behind, `serialposix.py`).
   Mitigation: `abort()` only while an op is in flight, and after an abort the port is closed, never
   reused; the contract test documents the behaviour per OS.
6. **TOCTOU on safety checks**: PANIC lands between the Banks dialog check and the bank write.
   Mitigation: worker re-validates immediately before the op (2.6).
7. **PANIC delayed behind a long op.** An Ostrich op is about a second healthy; a stuck port delays PANIC
   by the driver timeouts (but then the port cannot take PANIC anyway). Mitigation: URGENT class so it
   never waits behind queued work; it does not preempt in-flight (OPEN QUESTION 5). One ROM has no banks,
   so the 180 s commit cannot delay PANIC.
8. **Window closed during a One ROM flash commit.** Killing it could brick or corrupt the board
   (UNKNOWN). Mitigation: commit is uncancellable and `closeEvent` refuses while it runs.
9. **Close hangs because `QThread.wait` never returns** (stuck driver, `close()` of a removed Windows
   COM port blocking, UNKNOWN). Mitigation: bounded wait, `_ORPHANS`, GUI never joins unbounded; D2
   fallback to a daemon thread if the exit experiment shows an abort.
10. **Exit-time abort** ("QThread: Destroyed while thread is still running", and the two shiboken aborts
    already in AGENTS.md and `docs/development.md`). Mitigation: stop-before-collect order (2.10), no
    worker at all unless connected, slice-2 subprocess experiment, test teardown asserts not running.
11. **Port still locked on Windows after a pull** (the S8 symptom). Mitigation: the worker closes the
    device before emitting `link_lost`, and closes it on every exit path (`finally`).
12. **Portwatch scan probes the port the worker is opening** (`exclusive=True` probe, `portwatch.py:179`,
    versus an async connect). Mitigation: `_connecting` true from submit to result; `_busy_ports`
    reads `service.session_port`; test with a fake scan thread.
13. **Nested `run_blocking` loop re-entrancy**: `closeEvent`, `lights_timer`, a second menu action run
    inside it (the existing `processEvents` pumping at `ui12.py:90` shows the hazard). Mitigation:
    user-input events excluded, `service.busy` checked by `closeEvent` and every submitter, only modal
    flows use it, and a re-entrancy guard raises in tests.
14. **Queue growth / starvation / unbounded memory** while the port is stalled. Mitigation: coalesced
    push is one entry, cap of 16 with a visible rejection, LOW class dropped when anything else waits,
    session end clears the queue.
15. **Legacy tests quietly stop exercising the threaded path** because they use `inline`. Mitigation: the
    threaded GUI smoke and a CI guard (3.4); slice 7 does not merge unless a threaded test of each
    command kind exists.
16. **GIL contention makes the GUI stutter.** pyserial reads and `subprocess` waits release the GIL;
    the only CPU in the worker is a 32K diff and `checksum.fix` (microseconds to a few ms). The CPU
    heavy part, `cal_bytes`, stays on the GUI thread where it already runs (every edit and every
    second). INFERRED; measured in slice 4 (add a timing assertion only as a recorded number, not a
    gate).
17. **Intermediate values never reach the car.** Coalescing means a fast typist's 5 edits arrive as one.
    For the cal this is harmless (INFERRED: the ECU only ever reads whole table values), but it is a
    behaviour change from today's "every edit is sent". OPEN QUESTION 1.
18. **Result arrives after the window or dialog that wanted it is gone.** Mitigation: callbacks are
    registered with a context QObject and a session id; a destroyed context drops the result.
19. **Sleep, hibernate or a USB hub reset** behaves like a cable pull. Same path (2.11). keepawake keeps
    the machine awake while connected (`app/main.py:2749`), which lowers but does not remove the chance.

---

## 6. Open questions for the owner

Each states what the code cannot decide and the default the design assumes if unanswered.

1. **May a live push be dropped when superseded?** The design merges queued pushes so the Ostrich never
   sees intermediate values between two coalesced edits (the final state is always sent). Is it
   acceptable that only the latest state of a burst reaches the car? Default: yes (the push is a
   whole-image sync; the checksum byte makes per-edit replay pointless).
2. **Is an in-flight full write (`write_rom`, `write_bank`, `copy_bank`) allowed to be abandoned?**
   Abandoning leaves the Ostrich with mixed old/new bytes and a probably bad checksum (the S6 message).
   Default: abandonable only by an explicit "Abandon" or by window close after the cap, always followed
   by the S6 message.
3. **What live-update latency is acceptable, and should rapid edits be debounced?** Default: none,
   a push starts as soon as the worker is idle (today's latency, minus the GUI freeze), natural batching
   under load. A 30 to 50 ms trailing debounce is an option that reduces traffic during typing.
4. **May the window close while a write is in flight?** For an Ostrich bulk write, wait then abandon, or
   refuse like the commit? For the One ROM flash commit the design refuses (cannot be killed safely).
   Default: wait up to 15 s for an Ostrich write, then abandon with the S6 message; refuse for the
   commit.
5. **Should PANIC preempt an in-flight op?** The design only puts it first in the queue. Preempting a
   block loop at a block boundary is possible but adds a second code path inside `write_rom`.
   Default: no preemption; revisit after bench numbers for real op durations.
6. **Is a failed live push still always fatal to the session?** Today any failure disconnects
   (`app/main.py:3165-3169`) and the design keeps that. Making a clean first-chunk failure non-fatal
   (retry the push once) would be a behaviour change, not a refactor. Default: unchanged.
7. **Is auto-reconnect after a cable pull wanted?** Default: no; reconnect stays a user action.
8. **Should a second Ostrich action be rejected, queued, or disabled while a bulk op runs?** Default:
   disabled in the UI, queued (not rejected) if triggered by a shortcut or the watchdog.
9. **Carrier thread:** keep QThread as decided, or switch to a daemon `threading.Thread` if the slice-2
   exit experiment shows that a worker blocked at exit aborts the process? Default: QThread; decide
   from the measured exit codes.
10. **Bench checks to add to `docs/bench-runbook.md`:** time a real cable pull during a live push and
    during a full write on Linux and on Windows; confirm `cancel_read`/`cancel_write` on the real
    FTDI under Windows; confirm whether `onerom` can be killed during `peek`/`poke` without leaving
    the board unusable. Are those acceptable bench tasks, and who runs them? (Warlock runs the car side.)
11. **Scope:** should the ECU logger's GUI-thread port opens (`app/main.py:1284`, `~1114`) and the DRB
    actuator dialog (`app/ui13.py`) be folded in, or stay separate tickets? Default: separate.

---

## 7. Appendix: blocking bounds, derivation

Constants: Ostrich `timeout=1.0`, `write_timeout=max(timeout, 3.0)=3.0` (`ostrich.py:65,107-110`);
`RETRY_PAUSE=0.05` (`ostrich.py:66`); detect scan timeout 0.3 (`ostrich.py:424`); One ROM `_cli`
timeout 20 s default, 120 s for `write_rom` delta, 180 s for `program` (`onerom.py:83,155,170`).

- Ostrich chunk with a silent device: `port.write` up to 3 s, `_ack` read 1 s, then the read-back
  `read()` does the same: about 8 s to the first failure (`ostrich.py:245-256`). The first failure
  raises, so a multi-chunk push is bounded by one chunk unless the device answers slowly.
- `_write_block_once_more`: attempt (3 + 1) + 0.05 + attempt (3 + 1) = about 8.05 s per block, then it
  raises `RomWriteError` (`ostrich.py:188-211`). A failed `write_rom` then lets `_on_bank` (when called
  via `write_bank`) try `_restore_rw`, two more `set_rw_bank` attempts of 4 s each (`ostrich.py:334-339`).
- `_select_working_bank`: `set_rw_bank` (4 s) + `rw_bank` (4 s), about 8 s (`app/main.py:2759-2767`).
- One ROM: `detect` 20 s; `read_rom` 20 s; `write` (poke + verify peek) 40 s; `write_rom` (delta poke 120 s
  + verify peek 20 s) 140 s; `onerom_commit` path: peek 20 + commit 180 + detect 20 + peek 20 = 240 s.
  `LiveSync.__init__` on a One ROM: one `read_rom` = 20 s at connect and at every bind.
- Healthy Ostrich: a 4K block is about 45 ms (`ostrich.py:65`), so a 32K read or write is about
  0.4 s; `write_rom` with the verify pass is about 0.8 s.


---

## 8. Slice 2 and slice 3 as built (`hw/queue.py`, `hw/worker.py`, `hw/threaded.py`, `tests/hwfakes.py`, driver seams)

Status: built and tested with fakes only. The default window does not use any of it: `app/main.py` creates a
`ThreadedExecutor` only when `TSMEC_HW_THREADED=1` is set (slice 4a, 8.10) and no other module under `app/` names the
machinery (a test pins that). Nothing was run on hardware or on Windows.

### 8.1 What exists

- `hw/queue.py`: `CommandQueue` (pure Python, one lock): URGENT / NORMAL / LOW, cap 16, `session` and `bind_gen`
  staleness, push coalescing with every merged ticket kept as a waiter, supersession rules, one op in flight.
- `hw/worker.py`: `HardwareWorker(QThread)`. `run()` is `run_loop(worker)`, a plain function, so the same loop can
  run under another carrier. Signals: `result`, `failed` (a resolved ticket each), `link_lost(session, failure,
  disconnected)`, `busy_changed(busy, label, cancellable)`, `idle`. `abort()`, `shutdown(timeout_ms, abort)`,
  `_ORPHANS`, `reap_orphans()`.
- `hw/threaded.py`: `ThreadedExecutor`, which plugs into `HardwareService(executor=...)`. `HardwareService` gained
  `_finish` (callbacks and signals for a resolved ticket), deferred tickets (an executor's `run` may return True),
  `run_blocking` waiting through `executor.wait`, and `shutdown`. The inline path is unchanged.
- `tests/hwfakes.py`: `FakePort` (held reads, `cancel_read`, `pull`, `fail_writes_after`, recorded frames and
  thread ids), `FakeRunner` for `OneRom(run=...)` (held command, `kill`).
- Slice 3 adds driver seams in `ostrich.py`, `onerom.py` and `proc.py`: cross-thread abort, `OperationCancelled`,
  child termination for non-flash One ROM commands, and the worker/session wiring. The One ROM `program` commit
  remains uncancellable.

### 8.2 Where the code interprets or departs from sections 2 to 4

1. **Push merging is tail-only.** A push merges into the queued push only if that push is the last NORMAL entry,
   so a push never hops over a queued write or bank op ("a LivePush between two WriteRoms is kept in order").
2. **`Bind`.** Queued pushes of its session are dropped. An older queued `Bind` of the same `bind_gen` is replaced
   and its tickets share the new result; a `Bind` of an older generation is a different tune and its ticket is told
   `Superseded`, not handed a `Bound` for another tune.
3. **`SetEmulationBank` for a different bank** drops the older entry and tells its ticket `Superseded`. The same
   bank twice is one switch with two waiters. Section 2.8 would hand the older waiter the survivor's success; for
   PANIC that would report "switched to the safe bank" for a request that was overruled.
4. **Cap exemptions.** URGENT, LOW and the link-control commands (`Connect`, `ConnectOneRom`, `Disconnect`, `Bind`)
   do not count against the 16.
5. **`TracePoll`** is refused while anything else is queued and dropped when anything else arrives (both sentences
   of the table and of 3.2 hold). `TraceStart` and `TraceStop` drop each other while queued.
6. **One thread for the executor's life**, started on the first command and joined by `shutdown()`. Section 2.1 says
   one thread per connection joined at Disconnect; that needs a restart protocol with its own race, for no gain
   while the thread idles in `take()`. A window that never touches hardware still starts no thread. The cost: the
   window MUST call `shutdown()` at close (slice 6), see 8.4.
7. **Session and bind numbering live in `ThreadedExecutor`** (a new session id at each `Connect`, a new `bind_gen` at
   each `Bind`), because the slice-1 commands do not carry them. Slice 4 may move them into the commands.
8. **`Disconnect` is NORMAL**, not URGENT: the slice-1 command has no `abort` field.
9. **A fatal failure drops only the failing session's entries**, so a `Connect` for the next session queued behind
   it survives. Dropped tickets get a `Cancelled` failure (`fatal=False`). "N later change(s) not sent" (3.3) is
   the GUI's text; it can count the `Cancelled` push tickets.
10. **`abort()` always ends the session**, even when the op finished anyway (then the result is delivered, followed
    by `link_lost` with an `OperationCancelled` failure). That is 2.7 point 2 applied to the case where the hook did
    not stop the op in time.
11. `FakePort` keeps sent frames in `.frames`, not `.writes` (3.1): `SimulatedOstrich.writes` is a counter.
12. The slice-1 guard `test_the_hw_package_starts_no_threads` now exempts `queue.py`, `worker.py` and `threaded.py`.

### 8.3 Slice 3 as built

`Ostrich.abort()` and `OneRom.abort()` are safe cross-thread seams. They interrupt the blocked pyserial read or
cancellable One ROM child, latch `OperationCancelled` (a `BaseException`) through the current operation, and never
close the port or temp directory themselves. `DeviceSession.abort()` performs the optional lookup for fakes;
`HardwareWorker.abort()` calls it only for an in-flight command that the queue marks cancellable. A driver returning
False means there was nothing to cancel, so the worker does not abandon that session.

The Ostrich guard drains a pyserial abort marker only after an abort, and only on the operation's owning thread.
It skips `_write_block_once_more` retries and bank restoration after cancellation. A bulk write cancellation carries
the existing S6 mixed-bytes text and `HwFailure.mixed=True` once the block was underway. One ROM peek/poke/read
commands pass a cancellable `proc.CancelToken` to a Popen runner; the `program` flash commit is deliberately
outside the token set and cannot be aborted. Existing runner fakes without a `cancel` parameter keep their old
call shape.

The synchronous executor remains unchanged. The threaded worker now uses the real driver hooks, while its
uncancellable command table still excludes live pushes, trace operations, bank switching, disconnect and the One
ROM commit. No application window wiring was added.


### 8.4 Observed cancel contracts

`tests/test_hw_pyserial.py` exercises pyserial's pure-Python `loop://`: a blocked `read(n)` in another thread
returns a short empty result after `cancel_read()`, buffered bytes are returned before a later cancel marker, and a
stray cancel with no reader makes the next read short. `Ostrich.abort()` only calls cancel while its operation is
live and drains the marker on the owner thread, so an abort that races a completed read does not poison the next
read. OBSERVED for `loop://`.

The installed pyserial 3.5 source shows `serialposix.cancel_read()` writes an abort-pipe byte and the read drains
it, while `serialwin32.cancel_read()` calls `CancelIoEx` on the overlapped read. Those source behaviours are
INFERRED for real POSIX and Windows adapters; no hardware or real adapter was exercised. Whether a removed Windows
adapter can block during close remains UNKNOWN.

### 8.5 Exit experiment (answers D2 and open question 9, with limits)

`python tests/hw_exit_experiment.py all`. OBSERVED on Linux, Python 3.13, PySide6 6.12, offscreen. Windows is
UNKNOWN. Exit code `-6` is SIGABRT, with Qt printing "QThread: Destroyed while thread '' is still running".

| Scenario at interpreter exit | Exit code |
|---|---|
| connected, command run, `service.shutdown()` first | 0 |
| worker blocked in a held read, released while `shutdown()` joins | 0 |
| worker idle in `take()`, NO shutdown | -6 |
| worker blocked in a read, NO shutdown | -6 |
| worker blocked, `shutdown(0)` timed out, parked in `_ORPHANS` | -6 |
| as the previous, plus an `atexit` hook that `terminate()`s and `wait()`s parked workers | 0 |
| the same loop under a daemon `threading.Thread`, blocked in a read | 0 |

Reading (INFERRED from those rows): with a QThread carrier the process is safe only if the worker was joined.
Parking in `_ORPHANS` keeps the wrapper alive but does not prevent the abort at exit, so the protocol of 2.10 step 7
does not by itself make the exit abort impossible. A daemon thread never aborts at exit. The `atexit` terminate hook
avoids the abort for a parked worker but kills a thread mid-driver-call; that is acceptable only because the
process is exiting, and it is not in the code. Decision for the owner (open question 9): keep QThread, make
`closeEvent` call `shutdown()` unconditionally and accept an abort-at-exit in the rare join-timeout case (or add the
terminate hook), or switch the carrier to a daemon thread using the same `run_loop`.
`tests/test_hw_exit.py` asserts only the two rows that exit 0 after a join.

### 8.6 Left for later slices

Driver cancel seams (slice 3) are built, and slice 4a (8.10) wired Connect, Disconnect, Bind and the live push from the
window with `DeviceInfo`-only reads of the device and the flag that selects the executor, and slice 4b (8.11) wired the
trace and the bank switches. Still to file: the bulk operations and One ROM (5), `Progress` signals from the block
loops, the busy UI, the complete `closeEvent` policy, the "not answering" light (6). `ScanPorts` runs as a worker
command through `run_blocking` (4a).

### 8.7 Review of slice 2 and the recommendation for Q9

An independent review reproduced section 8.4 on py3.13 and py3.12 (exit codes as in the table above) and added: an
`atexit` hook that stops and joins the worker (`worker.shutdown(5000)`) exits 0 for an idle worker and for a blocked
worker whose read is released first, and still gives -6 for a blocked worker nobody releases; with nothing at exit
even an idle worker gives -6. PySide's own atexit hook destroys the QThread (INFERRED), and atexit order is last in
first out, so a hook the app registers later runs first.

Recommendation (not yet decided by the owner): keep QThread; the window close handler stops and joins the worker
unconditionally; the app registers an `atexit` hook that stops the worker with a 2 s bound and then calls
`terminate()` and `wait()` on any worker still running (acceptable only because the process is exiting);
`_ORPHANS` is kept for the log line but is not relied on. If `terminate()` mid driver call is judged unsafe on
Windows, switch the carrier to a daemon `threading.Thread` running the same `run_loop`, which exited 0 while
blocked. Windows behaviour is UNKNOWN for all of these.

### 8.8 Cancel-path gaps closed (issue #32), and the decisions taken

The no-cancel (synchronous) driver path is unchanged; every item below is a cancel-path edge. Decision rule used
throughout: when it is unknown whether bytes landed, report mixed (may be mixed), never clean.

1. **Cancel in the verify reads of `Ostrich.write_rom`** (all blocks already written). DECISION: `mixed=True`,
   text "... (verifying, all N blocks were written). The ROM write finished but was not verified." plus the usual
   mixed-bytes note. Not "clean": a block that did not take is exactly what the cut-short check would have found.
   A cancel in a verify-retry block write keeps its earlier block-numbered text.
2. **R/W bank not restored after a cancel** (`_on_bank`). DECISION: stays skipped (cancel means abandon, no more
   port traffic), and the error text now says so: "The Ostrich's R/W bank was not put back to bank B after the
   cancel, so it may still be on another bank until you reconnect (connecting selects the working bank again;
   the emulation bank was not touched)", added once even when bank scopes nest (`copy_bank`). It is safe only
   because `Bind` calls `set_rw_bank` on the next connect and nothing in these paths touches the emulation bank
   (INFERRED from the code, no hardware).
3. **Abort before the driver's op scope exists.** `HardwareWorker.abort()` could return False and lose the cancel
   when it landed between "command in flight" and `scope()` being entered. DECISION: latch it. `DeviceSession`
   owns an `ostrich.ExecLatch`; an abort in that window is recorded (the call answers True) and applied to the
   driver the moment its scope opens, so the op starts cancelled and raises at its first port call. The latch is
   cleared when the command ends, so it never leaks into the next one. Commands without a scope (link control,
   One ROM commit) and fakes without `op()` are not latched.
4. **`OneRom.abort()` on a commit wrapped in `op()`.** It returned True and latched while the flash commit ran on.
   Now `OpGuard.uncancellable()` brackets the commit: `abort()` answers False and does nothing while it runs. A
   cancel that was already latched when `commit` is entered stops it before the flash is touched
   (`OperationCancelled`, not mixed): an abort that returned True is honoured as long as nothing irreversible
   has begun.
5. **Write-abort marker after `cancel_write`.** DECISION: not cleared. pyserial gives no public call to drain it
   (the posix `write()` consumes it after its own `os.write`, OBSERVED in the source), reaching into its private
   pipe fds is worse than the problem, and the owner closes the port after every abort and connects on a fresh
   one. Pinned by a test that shows the driver leaves the marker and one that shows the worker abandons the port;
   the `Ostrich.abort()` docstring says the port is never reused. Windows (`CancelIoEx`) has no such marker
   (INFERRED, not run).
6. **`run_tool` with a plain `threading.Event`.** It skipped `terminate` and went to `kill` after `kill_grace`
   (2.3 s measured), and its `TimeoutExpired` lost the captured output. DECISION: both fixed, cheaply. A plain
   Event now gets `terminate()` the first time it is seen set (a `CancelToken` already terminates from
   `cancel()`), with `kill` left as the escalation; the timeout exception carries `output` and `stderr` as
   `subprocess.run` does. One ROM does not read either (its token path terminates at once, and `_cli` words a
   timeout without the tool's output), so neither matters to it today; the parity is for the next caller.
7. **Mutation survivors in `run_tool` and `connect`.** Now covered: `p.wait()` after a Ctrl-C in the cancel path
   (a stand-in `Popen` records kill and wait), `CREATE_NO_WINDOW` and `errors="replace"` on both `Popen` paths
   (the stand-in captures the keyword arguments, with `NO_WINDOW` patched to the Windows value so a dropped flag
   shows on Linux), and a cancelled `detect` closing the port in `connect` (`except BaseException`, not
   `Exception`). No source change for these. The flag itself is only checked as "passed through": its effect
   on a real Windows console is UNKNOWN here.

### 8.9 Slice 1 and 2 mutation survivors, covered (issue #33)

`tests/test_hw_review_gaps.py` (synthetic tune, `SimulatedOstrich`, `FakeRunner`, no source change) pins the
survivors the slice 1 and slice 2 reviews listed. `FakeTool(restarts=True)` now models a One ROM that restarts
after `program`, reports the new firmware and answers `peek`/`poke` only after another `scan`, which is what makes
the re-detect after `onerom_commit` observable. Each test's docstring names the mutant it kills. Two of them
(`ThreadedExecutor.wait` with a gone worker, `shutdown` quitting a nested loop) would hang on their mutant, so
they carry a 30 s single-shot failure backstop that never fires on a passing run. One finding: `_trace_failed`'s
own `trace_timer.stop()` is redundant with the one in `ostrich_disconnect`, so only a test that stubs
`_ostrich_failed` can see it.


### 8.10 Slice 4a as built (`TSMEC_HW_THREADED=1`, experimental)

Status: built and tested with fakes only; the default is still the inline executor. With `TSMEC_HW_THREADED=1` in
the environment (exactly `1`; unset, `0`, `true` and anything else keep the inline executor and the behaviour before
this slice) the window runs connect, disconnect, bind and live pushes on the hardware worker. The flag is read once,
when the main window is built (`MainWindow._threaded`). Nothing was run on hardware or on Windows. Labels as above:
OBSERVED is a test or a run on Linux (Python 3.13, PySide6 6.12, offscreen), INFERRED is reasoning, UNKNOWN is not
settled here.

Slice 4b (8.11) later wired the trace, PANIC, Back to the working bank, A/B and the bank check after a bind. Where 8.10.2
to 8.10.4 name those as refused or unavailable, they describe the end of slice 4a; 8.11.1 is the table that holds now.

#### 8.10.1 What is wired

- **On the worker:** `Connect` (simulator or a port), `Disconnect`, `Bind` (the ROM read), the live `Push` (with the
  queue's coalescing: an edit burst sends one in-flight push and one survivor), and the pick-port `ScanPorts`
  (`run_blocking`, so a nested event loop on the GUI thread; the answer to the open question of 8.6).
- **Reads of the device:** the window keeps the `DeviceInfo` of the `Connected` result and reads nothing else.
  `ostrich_dev` is `None`, and `hw.connected`, `hw.info()` and `hw.device` are never read while threaded (the 5 s port
  scan runs on its own thread and reads plain attributes only). OBSERVED: a test fails if any of the three is read.
- **Window state and what each guards:** `_hw_gen` (bumped by connect, bind and disconnect: a result of an older
  generation is dropped), `_hw_session` (the worker session of the current connection, from
  `ThreadedExecutor.current_session`: a `link_lost` for any other session is dropped), `_connects_pending` and
  `_connecting` (the 5 s port scan must not probe a port the worker is opening), `_hw_scans` (the same during the
  pick-port scan), `_last_pushed` (the waiters of a coalesced push all get one result; it is handled once),
  `_hw_panic_told` (8.10.3).
- **Failures (2.8 as built):** a fatal failure disconnects the window first and then opens one critical box. The other
  waiters of the same failure and the worker's `link_lost` relay arrive while that modal box is open, find the window
  already disconnected and say nothing. OBSERVED: before this was fixed a cable pull mid push showed two boxes. A
  command that never ran (`Superseded`, `Cancelled`, `Closed`) is not a device fault; `Busy` and `Dropped` are a
  status-bar message.
- **Close and exit:** `closeEvent` joins the worker in a `finally` (not when the close is refused), and an `atexit`
  hook joins it when the window was never closed. This is a minimal answer to open question 9; the complete protocol
  stays slice 6. OBSERVED exit codes (child processes, `tests/hw_gui_exit_case.py`; `-6` is SIGABRT, 134 in a shell):

  | Way out after connecting | Before the join fixes | After |
  |---|---|---|
  | `close()` | 0 | 0 |
  | `close()` with an exception injected early in `closeEvent` | -6 | 0 |
  | `QApplication.quit()`, window never closed | -6 | 0 |
  | `deleteLater()`, window never closed | -6 | 0 |
  | the script just ends | -6 | 0 |

  The join is bounded (5 s). A worker blocked in a read that nobody releases still aborts the process at exit, as in
  8.5 and 8.7. Windows: UNKNOWN.

#### 8.10.2 Disabled actions (flag on)

These Ostrich menu actions are disabled (a disabled action also disables its shortcut, INFERRED from Qt, and its
toolbar button, OBSERVED for PANIC). Their
handlers still refuse when called another way (the command palette, a script): an event-log line and a 15 s
status-bar message, no command submitted. The command palette lists them and says why when one is run.

| Menu item | Shortcut | Needs | Slice |
|---|---|---|---|
| Connect a One ROM (USB) | | `ConnectOneRom` and the `onerom` tool | 5 |
| Compare with the open tune | | `ReadRom` (a bulk read) | 5 |
| Show where the ECU is reading (trace) | | `TraceStart`, `TracePoll`, `TraceStop`, the 200 ms poll | 4b |
| Banks... | | `GetBanks`, `ReadBank`, `WriteBank` in a dialog (`run_blocking`) | 5 |
| PANIC: switch the car to the safe bank | F12, and the toolbar button | `SetEmulationBank` (URGENT) and the bank verdict | 4b |
| Back to the working bank | | `SetEmulationBank` | 4b |
| A/B: swap the car between the working bank and bank B | F9 | `SetEmulationBank` | 4b |
| Copy the working bank to bank B... | | `CopyBank`, the bank check | 5 |
| Write BIN to Ostrich... | | `WriteRom` and the preflight | 5 |
| Read BIN from Ostrich... | | `ReadRom` | 5 |
| One ROM: save live changes to its flash (key off)... | | `OneRomCommit`, the two-phase flow | 5 |

Still enabled: Connect, Connect on another port, Live update on every edit, Send changes now, Disconnect, and Find
devices now. The bank check that follows a bind (`check_banks`) is skipped, so no bank verdicts exist on this path.

#### 8.10.3 PANIC is not available, so the flag stays experimental until slice 4b

The watchdog's `panic` signal (Log tab, "Switch the Ostrich to the safe bank on overboost, lean or knock") goes to
`ostrich_panic`. With the flag on that method is refused, like F12, F9 and the toolbar PANIC button. The automatic
safety action is therefore inert, and a car that trips the watchdog keeps running whatever bank it was on. What the
window does instead, so it is never silent:

- a permanent status-bar warning, "Threaded hardware mode (experimental): PANIC and bank switching are
  unavailable", shown for as long as a device is connected (the 15 s status-bar messages cannot cover it);
- when the watchdog asks for PANIC, an event-log alarm and a 15 s status line for every request, and one critical
  message box per connection ("PANIC was NOT done ..."). It is once per connection because a drive can raise the same
  alarm many times and a modal box for each would be worse than the problem; nothing is sent to the device, and with
  no device connected nothing is shown.

Why PANIC is not simply wired in this slice: the switch itself is one `SetEmulationBank` (URGENT, section 2.3), but
the inline path first runs `check_banks` and `_bank_refused` to make sure the safe bank can run the car. Those are
bulk bank reads (`CheckBanks`), slice 5 work, and they are skipped on the threaded path today. Sending the switch
without that check would swap the car onto a bank nobody verified, which is worse than not switching. The pieces slice
4b needs: the URGENT command path in the window (`ostrich_panic`, `ostrich_resume`, `ostrich_ab`) with the worker-side
precondition of section 2.3, the bank verdict from `CheckBanks`, and the busy/disabled state of section 2.9.
Until then use the default (inline) mode for any session where the watchdog's automatic PANIC matters.

#### 8.10.4 Known limitations with the flag on

- PANIC, A/B, Back to the working bank and the bank switches: 8.10.3. The Banks dialog and Copy to B with them.
- The trace (the "where is the ECU reading" overlay): slice 4b.
- Bulk operations (Compare, Write BIN, Read BIN, the bank check after a bind) and the One ROM (connect and commit):
  slice 5.
- The hardware check dialog (Tools > Hardware check) still opens its own port and does its Ostrich I/O inline on the
  GUI thread, as before; only the 5 s port scan is held off while it is open. Moving it to a private service is
  section 2.9, not done.
- Quitting without closing (`QApplication.quit()`, `deleteLater()`, a script that ends) exits 0 only because of the
  `atexit` join of 8.10.1. A worker still blocked in a read at that moment aborts the process (8.5, 8.7), and Windows
  behaviour is UNKNOWN.
- No busy indicator, no Abandon, no "not answering" light: slice 6.
- A live edit made while a bind is in flight is not sent (the old image is dropped at once so the push cannot diff the
  wrong tune); `Bind` sets the new baseline and `compare_on_connect` resolves the difference.


### 8.11 Slice 4b as built (the trace and the bank switches, `TSMEC_HW_THREADED=1`, experimental)

Status: built and tested with fakes only; the flag is still off by default and every flag-off path is the slice 1 code
(the characterisation tests of `tests/test_hw_characterisation.py` are unchanged). Nothing was run on hardware or on
Windows. Labels as in 8.10: OBSERVED is a test or a run on Linux (Python 3.13, PySide6 6.12, offscreen), INFERRED is
reasoning, UNKNOWN is not settled here. The owner's defaults of section 6 hold: PANIC and the other bank switches are
URGENT (first in the queue, no preemption of the op in flight), conflicting actions are disabled in the UI, and nothing
reconnects by itself.

#### 8.11.1 Flag-on actions

| Action | Flag on | How |
|---|---|---|
| Connect, Connect on another port, Live update on every edit, Send changes now, Disconnect, Find devices now | worker | slice 4a |
| Show where the ECU is reading (trace) | worker | `TraceStart` / `TraceStop` (NORMAL), a 200 ms `TracePoll` (LOW), 8.11.4 |
| PANIC: F12, the toolbar button, the watchdog's automatic panic | worker | `SetEmulationBank` (URGENT) with the safe bank checked on the worker, 8.11.2 |
| Back to the working bank | worker | `SetEmulationBank` (URGENT), no check |
| A/B swap (F9) | worker | `SetEmulationBank` (URGENT), bank B checked on the worker when the car goes to it |
| The bank check after a bind | worker | `CheckBanks` (NORMAL), 8.11.3 |
| Banks..., Copy the working bank to bank B, Compare with the open tune, Write BIN, Read BIN, Connect a One ROM, One ROM save | refused | slice 5; disabled in the menu, and the handler says why when it is run another way (8.10.2) |

Copy to bank B is a `CopyBank` (a bank read, a bank write and a verify), not a bank switch, so it stays with the bulk
commands of slice 5. The permanent status-bar warning and its tooltip now name only the seven refused entries; the
one-box "PANIC was NOT done" notice of 8.10.3 is gone (PANIC is not unavailable any more).

#### 8.11.2 Bank switches

- **Queue:** `SetEmulationBank` is URGENT. It is taken before every queued NORMAL or LOW entry, it waits for the op in
  flight (one op, at most), it is exempt from the cap of 16, and `HardwareWorker.abort()` does not touch it. It is
  dropped as stale only when its session is not the current one (a disconnect or a newer connect), never because a
  tune was loaded (a bind makes older `Push` and `Bind` commands stale, not a bank switch). OBSERVED: a PANIC queued
  behind a push in flight, with a `ReadRom`, a `CheckBanks` and a second push queued after it, runs second, and the
  switch frame precedes every frame of the queued work; a tune load after the PANIC was queued leaves it queued and its
  answer is applied.
- **Same bank twice** (two watchdog alarms before the first switch ran) is one queued switch with two waiters: one
  switch frame, both reasons logged. **Another bank** replaces the queued one ("last intent wins", 8.2 point 3) unless
  the queued one is a PANIC: see the ordering rule below. A watchdog PANIC after a queued A/B replaces the A/B
  (OBSERVED: the car never visits bank B, and the dropped A/B says nothing).
- **The PANIC rule of the queue (review finding F1, `SetEmulationBank.panic`).** The command is marked as a PANIC by
  `ostrich_panic` (F12, the button, the watchdog). In one session the queue holds at most one PANIC, it is the first
  of the switches, and a switch that is not a PANIC is only ever queued behind it:
  a PANIC drops every queued switch that is not one (the newest intent is the safety action, so an A/B or a Back to the
  working bank asked for before it never runs) and joins an equal queued PANIC as another waiter; a queued PANIC that
  differs (another bank or another `BankCheck`) is older information and is replaced, so some PANIC always runs, with
  the newer check; a switch that is not a PANIC replaces the queued switches that are not PANICs (last intent wins)
  and never touches a PANIC. A Back to the working bank asked for AFTER a PANIC is therefore ordered after it, not
  merged into it and not refused: the safety switch happens first, then the car goes where the later request said.
  OBSERVED: PANIC, then a Back to the working bank, with the window's guard bypassed or with a raw
  `SetEmulationBank(work)` submitted to the service: the port saw the safe bank, then the working bank (before the fix
  the Resume replaced the PANIC and the car stayed on bank 0 without ever visiting the safe bank). The queue
  property is also checked on random sequences of switches.
- **Conflicting actions.** The queue is safe by itself, as above. For the user's sake the window still does not let a
  second switch pile onto one that is waiting: while any bank switch is waiting for its answer, Back to the working bank
  and A/B are disabled (and with them F9, INFERRED from Qt as in 8.10.2) and their handlers, run from the palette or a
  script, refuse with "... not done: a bank switch is still waiting for the Ostrich". PANIC is never disabled. This
  departs from 2.9, which lists A/B and Back to the working bank as never disabled: the departure is for the span
  from the request to the answer, which is the op in flight plus the switch. This guard is GUI-thread state and is no
  longer what protects the PANIC.
- **Precondition on the worker.** `SetEmulationBank` carries an optional `BankCheck(ref, cal_len, why)`. With it the
  worker reads the target bank (`read_bank`) and runs `ostrich.bank_problem` immediately before the switch, in the same
  command, on the thread that owns the device; a bank the car could not run raises `BankRefused`, a `ValueError`, so it
  is a non-fatal failure: nothing was sent to switch, the link stays up. The window decides only WHETHER to ask for the
  re-read, from its cached verdict (8.11.3): a bank whose last check found a problem is re-read, any other bank is
  switched to without a read, as `_bank_refused` always did (design 2.6: the happy PANIC path does no read). A bank that
  cannot be read keeps the earlier verdict, again as before. This is the TOCTOU rule of 2.6 applied to PANIC: the
  window's `run_blocking(CheckBanks)` followed by a separate switch would judge the bank, wait for the worker in a
  nested event loop behind every queued NORMAL command, and leave a gap in which other commands run. OBSERVED: with the
  window's verdict 'blank' and the bank fixed on the device while the worker is busy, the switch goes through (the read
  happens when the worker gets to the command); with the bank still bad it is refused and the device is not touched;
  the bank read and the switch are adjacent in the frames the port saw, with a queued bulk write after them; PANIC
  nests no event loop on the GUI thread. The refusal wording (event log, status bar, the box unless the watchdog asked)
  is the inline wording from one shared helper. Only its last sentence differs when threaded (review finding F5):
  inline says "Fix it in Ostrich > Banks." and "Copy the working bank into it (Ostrich > Banks) first.", but Banks
  is switched off with the flag on, so the threaded texts say "Banks is switched off with TSMEC_HW_THREADED: restart
  Pentatune without it, then copy the working bank into it (Ostrich > Banks)." (the status line and the warning that
  follows a bind, 8.11.3, are worded the same way). The flag-off texts are unchanged and a test pins them.
- **Answers.** Handlers run on the GUI thread (bound methods of the window). The guard is the connection, `_hw_session`,
  not the bind generation: the bank the car runs belongs to the link, not to the tune. An answer for another session
  changes nothing the window shows or remembers: after a disconnect the label, the bank flags and `panicked` do not
  say the car is on the safe bank of a link that is gone. Since review finding F2 it is not silent for a PANIC:
  an answer of success for a gone link adds an alarm line and a 15 s status line, "PANIC: the car WAS switched to safe
  bank 1 (reason), but the connection to the Ostrich was closed before the answer arrived" (OBSERVED: the simulator was
  on the safe bank and the log and the status bar said so; before the fix they said nothing).
  The window keeps one `_SwitchAsk` per switch it asked for and has not heard back about (`_hw_asks`; its length is
  `_hw_switching`), so it knows what each answer is for.
- **Failures.** A refusal updates the cached verdict and shows the refusal texts. Any other failure is the existing
  "Ostrich error: ..." box and a disconnect. A switch that never ran because the link was lost first (its ticket
  `Cancelled` by the session clearing) adds an alarm line and a 15 s status line, "PANIC NOT done: the link to the
  Ostrich was lost before it could be sent", beside the one box for the loss.
  A PANIC that never ran for any other reason is loud too (review finding F2; it used to be reported nowhere).
  A disconnect or a reconnect drops a queued PANIC as `Superseded`, and a PANIC that was refused or failed for a link
  the window had dropped meanwhile arrives for another session: each adds the alarm line and the status line, "PANIC
  NOT done: ... ", saying why, and when the watchdog asked a critical box "PANIC was NOT done." with the reason,
  once per connection (the box is modal; the set of connections that had one is recorded before it opens, so the
  ones that arrive while it is open add nothing). The user's own PANIC gets the two lines and no box. The one case that
  stays quiet is a PANIC that the queue replaced with a newer PANIC while that one is still waiting: the newer
  speaks for it. A switch that is not a PANIC dropped by a disconnect stays silent, as before (it says nothing: the
  user who disconnected knows). OBSERVED for each case with a held fake port, the box with a stub that spins the
  event loop while it is open.
- **One report per queue entry** (review finding F9). Two F12 presses, or two watchdog alarms, that merge into one queued
  switch are two waiters of one outcome. A refusal that comes from the worker is one failure object shared by the
  entry's waiters, so the window tells it once (one alarm line, one status line, one box): a person who merged into
  the watchdog's PANIC (which has no box) still gets the box. A command that never ran is told to each waiter with a
  failure of its own; for those the later waiter of the same connection speaks for the earlier ones. A refusal of a
  later, separate request is told again. OBSERVED with a box stub that runs the event loop while it is open: before,
  the second waiter opened a second identical box and logged a second line.
- **A PANIC that has to wait says so** (review finding F6). It runs after the op in flight, which can be a bulk read
  of a second or more; when the worker is busy as the PANIC is submitted the status bar shows "PANIC queued, waiting
  for the running operation" (15 s, replaced by the answer's own line when the switch is done). The busy state is a
  snapshot (`ThreadedExecutor.busy`); a wrong guess costs a line that the answer replaces at once.
- **Watchdog.** `panic` still goes to `ostrich_panic(reason)`; a non-empty reason means no modal box for a refusal
  (the box is for a PANIC that was dropped, above), only the event log and the status line. A watchdog PANIC with
  nothing connected stays silent, as inline.

#### 8.11.3 The bank check after a bind

`_after_bind` starts a `CheckBanks` (the safe bank and bank B, against the working bank) on the worker instead of the
blocking `check_banks`. This was listed under slice 5 in 8.10.4; it moved into 4b because PANIC without a verdict would
switch onto a bank nobody looked at (8.10.3). The answer replaces `_bank_bad` and warns with the inline text; a
disconnect clears the verdicts. The shared half of `check_banks` is one helper. An answer from an older bind
generation, or from before a disconnect, is dropped.

Until the answer arrives (review finding F3) the window has no verdict (`_bank_checked` is False from the start of a
bind, a disconnect, and until the answer is applied). Inline mode never has that span: it holds the verdict when it
binds. Threaded, a PANIC, or an A/B onto bank B, asked in that span would switch the car onto a bank nobody had looked at.
So while there is no verdict the switch carries a `BankCheck` (reference image, `cal_len`, and the earlier verdict as the
reason if there is one, else an empty one), and the worker reads the bank before it switches, with the inline refusal
texts. OBSERVED with a held bank check: a blank safe bank, PANIC before the verdict: refused with the existing wording,
the device not switched; a runnable safe bank: read, then switched, in one command. The price is one bank read (about a
second on a real Ostrich, UNKNOWN here) in that span. A window with no bound image or no tune has no bank verdict or
reference to protect, so it keeps the no-tune path's unchecked switch (INFERRED, not run).

If the reference for that check cannot be built (review finding F4: `binimage.cal_bytes` raising), the threaded
`_bank_check` catches it and returns `BankCheck(None, 0, why)`. The command still runs the worker-side read, and a blank
or corrupt bank is refused with the usual text (no traceback, no silent return). With no verdict held, `why` is empty;
with a bad verdict held, the earlier reason is retained if the read itself fails. Without a reference the worker cannot
compare the firmware build, so the full reference is used whenever it can be built (M37 covers that path).

#### 8.11.4 The trace

- `ostrich_trace(True)` runs `TraceStart` on the worker and the 200 ms timer starts when the Ostrich has answered, only
  if the link is still the one asked and the menu item is still checked. `ostrich_trace(False)` stops the timer at once
  and runs `TraceStop`; its answer clears the marks.
- The trace menu item is disabled from the click to the answer. The queue lets a `TraceStop` cancel a queued
  `TraceStart` and vice versa; a quick on, off, on would otherwise start the Ostrich twice (the second `T` while it
  streams is UNKNOWN on hardware).
- **Polls** are LOW and are never queued behind other work: the queue refuses one while anything else waits (`Dropped`,
  silent in the window), merges polls into one queued poll (many waiters, one device read), and drops a queued poll
  when other work arrives. The window itself asks for one poll at a time (review finding F7): a 200 ms tick is skipped
  while the poll of the last tick has not come back (`_poll_out`, the bind generation of the outstanding poll; it is
  cleared by the answer or by any failure, so a poll that never ran does not block the next tick, and a poll of an
  older bind does not block the new one's). Before, a worker blocked for a minute collected one queued poll holding
  300 tickets, and every one of them was delivered at once when it came back. OBSERVED with a held worker and 300
  ticks: one `TracePoll` submitted, one device read, one painting. The queue's merging stays as a second line, and the
  answer is still applied once per answer object.
- **Guards.** Start, stop and their failures: the session. A poll's answer and failure: the bind generation (the hits
  are read against the tune's `TraceMap`), the timer being active (a poll in flight when the trace is switched off paints
  nothing; only the clearing arrives), and the identity of the answer. A poll that never ran (`Dropped`, `Superseded`,
  `Cancelled`, `Closed`, `Busy`) is not a fault; any other failure stops the timer, unchecks the item and takes the
  existing error box and disconnect, disconnecting first.
- **Disconnect with a trace running:** the window stops the timer and clears the marks at once; the worker's `Disconnect`
  sends the soft stop (`t`) before it closes the port (OBSERVED).
- **A bank switch while tracing:** the driver pauses a streaming trace around any other command (`_untraced`), so PANIC
  stops the trace, switches and starts it again. OBSERVED in the simulator; the time this adds on a real Ostrich is
  UNKNOWN.

#### 8.11.5 Limitations that remain with the flag on

- PANIC waits for the op in flight: a push, the ROM read of a bind, or the two bank reads of a `CheckBanks`. Healthy that
  is about a second (INFERRED from 7); with a stuck port it is the driver timeouts (section 1), and then the port cannot
  take the switch anyway. Preempting it is open question 5 and is not done.
- For a bank the check could not read, the window has no verdict and allows the switch (as inline does for an unread
  bank). Between a bind and the answer of its check the switch re-reads the bank on the worker (8.11.3). A verdict that
  is out of date because the bank was changed after the check is not noticed until the next check: a good verdict
  means no re-read.
- A tune load while the trace runs does not restart it: the Ostrich keeps tracing the range of the old tune while the
  window resolves the hits against the new map (inline does the same).
- A watchdog PANIC that arrives while the window has no connection (between a disconnect and the answer of the next
  connect) finds nothing connected and does nothing. Inline mode blocks the window for the whole connect, so a request
  raised meanwhile waits and (INFERRED, not run) is handled once the connect is done; threaded, the window stays live and the request is
  dropped. The link was closed on purpose or lost, and a closed Ostrich cannot be switched, so nothing is lost that
  could have been done, but it is a difference. Since review finding F10 the case where a connect IS in flight is no
  longer silent: it adds the alarm line and the status line "PANIC NOT done: the Ostrich is still connecting, so nothing
  could be sent", the watchdog's also one critical box per connect (the same box and the same once-per-connection
  rule as 8.11.2), and a person's F12 gets an information box. With nothing connected and no connect in flight (or
  after the connect was abandoned by a disconnect) it stays silent, as inline does. The request is not remembered and
  replayed when the connect finishes: a PANIC sent late, on a car that has since changed state, is a different action
  that the user has to choose.
- The Banks dialog (`_running_check` followed by `write_bank`), Copy to bank B, Compare, the BIN operations and the One
  ROM: slice 5. The busy indicator, Abandon and the "not answering" light: slice 6. The hardware check dialog still does
  its Ostrich I/O inline (8.10.4).

#### 8.11.6 Tests

`tests/test_hw_bank_check.py` pins `BankCheck` on the inline service and on the real worker. `tests/test_hw_threaded_banks.py`
drives the threaded window with `FakePort` (held reads) and waits on signals and Events only: PANIC, Back to the working
bank and A/B through the window; the worker-side re-read (fixed since, still bad, nothing read on the happy path, no
nested event loop); PANIC first in the queue, merged, replacing an A/B, surviving a tune load, dropped by a disconnect;
the answers that a disconnect overtook; the watchdog signal, F12, F9 and the toolbar button end to end; the bank check
after a bind and its stale answer; the trace (start, timer polls, stop, a quick second click, the stale answers and
failures one guard at a time, coalescing of polls, disconnect during a trace); flag-off state untouched.
`tests/hw_gui_exit_case.py` gained `panic` and `panic-end` (PANIC through the worker, then close or just end): both exit
0. The slice 4a tests that pinned the refusal of these actions now pin the seven that remain.

#### 8.11.7 Review of slice 4b: findings F1 to F10 and what was decided

An independent review of slice 4b returned merge-with-fixes. One commit per finding (all `Refs #19`); labels as above,
OBSERVED is a test on Linux (Python 3.13, PySide6 6.12, offscreen, fakes), nothing ran on hardware or on Windows.

- **F1, PANIC could be replaced in the queue.** The queue replaced a queued PANIC with any later switch to another
  bank; only the window's `_hw_switching` counter kept a raw `SetEmulationBank(work)` from doing it. Now the command
  carries `panic` and the queue itself keeps the PANIC. The ordering rule is in 8.11.2: PANIC then Back to the working
  bank runs both, in that order (it is not refused, and not merged); a later PANIC drops every queued switch that is
  not one. Tests: `tests/test_hw_queue.py` (the pairs, and a random-sequence property) and
  `tests/test_hw_threaded_banks.py` (the window with its guard bypassed, and a raw submit).
- **F2, a PANIC that did not happen was reported nowhere.** Dropped by a disconnect or a reconnect, refused or failed
  for a link the window had dropped, or answered after the connection changed: the window now says so (8.11.2,
  Answers and Failures). The tests that pinned the silence were changed on purpose.
- **F3, a PANIC before the bank verdict went onto a bank nobody had checked.** While the bank check of a bind has not
  answered, every switch onto a bank carries the check and the worker runs it (8.11.3).
- **M37, the window built a `BankCheck` without the working image.** A different-firmware but valid-checksum bank is
  refused at the window level against the working bank (the worker's reference image and `cal_len` are both asserted).
- **F4, the check could not be built.** `_bank_check` raising (a failing `cal_bytes`) made `ostrich_panic` raise and send
  nothing. Now the held verdict is refused with the inline texts, or the switch goes with a reference-less check (8.11.3).
- **F5, the texts pointed at a menu that is off.** With the flag on the refusal and the bank warning said "Fix it in
  Ostrich > Banks" although Banks is disabled. They say what to do instead (8.11.2).
- **F6, a waiting PANIC looked like a dead button.** A status line says it is queued and why (8.11.2).
- **M08, a poll was not refused while URGENT work was queued.** `test_a_poll_is_refused_while_a_switch_is_queued` pins
  the URGENT-list guard.
- **F7, a tick per 200 ms piled up behind a blocked worker.** The tick is skipped while its poll is outstanding (8.11.4).
  The two tests that pinned "ten ticks are one queued poll with ten waiters" and "one in flight plus one queued" were
  rewritten: the window now never has a second poll to queue.
- **F9, merged PANICs were reported once per waiter.** Told once per queue entry (8.11.2).
- **F8, flag-off tests inherited an exported threaded flag.** The five tests that assert the old inline window explicitly clear `TSMEC_HW_THREADED`; no skip budget or production behavior changes.
- **F10, a watchdog PANIC during a reconnect vanished.** Alarm line, status line and one box per connect (8.11.5).


### 8.12 Slice 5 as built (bulk ROM operations, Banks and One ROM, `TSMEC_HW_THREADED=1`)

Status: built and tested with synthetic tunes, simulated Ostrich ports and a fake One ROM runner. The flag remains
exactly opt-in (`TSMEC_HW_THREADED=1`); the default executor and flag-off wire path are unchanged. Nothing was run on
hardware or Windows. Claims below use the design labels: OBSERVED is covered by Linux tests, INFERRED is a code/design
consequence, and UNKNOWN needs hardware or Windows evidence.

#### 8.12.1 Worker-backed actions

| Action | Threaded path | Result and guard |
|---|---|---|
| Compare with the open tune | `ReadRom` through `run_blocking` | The GUI applies the image only while the bind generation is current. |
| Write BIN / Read BIN | `WriteRom` / `ReadRom` through `run_blocking` | File dialogs and preflight stay on the GUI; all device calls stay on the worker. |
| Copy working bank to B | `CopyBank` through `run_blocking` | The destination running-bank check is repeated by the worker immediately before the copy. |
| Banks dialog | `GetBanks`, `ReadBank`, `WriteBank` through `run_blocking` | `_running_check` remains a friendly early refusal; `WriteBank` is authoritative for TOCTOU. |
| Bank check | `CheckBanks` | Per-bank reads and verdicts remain on the worker; results are generation-guarded. |
| One ROM connect | `ConnectOneRom`, then `Bind` | `DeviceInfo` and the image cross the boundary; no live `OneRom` object is exposed to the GUI. |
| One ROM save | `ReadRom` -> GUI key-off question -> `OneRomCommit` | The proposal is checked against session and tune generation after the modal decision. Commit is uncancellable. |

The action refusal list and permanent slice-4 warning are removed because these flows now have worker implementations.
The hardware-check dialog remains inline as specified in section 8.11.5; it is not part of this slice.

#### 8.12.2 Progress and error semantics

`HardwareService.progress(ticket, done, total, text)` is delivered to GUI-thread receivers. Ostrich block loops accept an
optional callback, defaulting to `None`, and report labels such as `block 3 of 8`; the default `None` path does not add
wire traffic or change driver messages. Bank reads report their block progress and bank phase. Slice 6 renders these
signals in the threaded status widget and keeps the default path unchanged.

`HwFailure.message` is still `str(exception)` without rewriting. In particular, `RomWriteError`, `PushError`, verify
failures and the S6 mixed-old/new-byte text cross the worker unchanged. `BankRefused` is non-fatal and leaves the link
open. Cancellable reads and bulk writes still use the slice-3 abort seam; `OneRomCommit` is excluded from the worker's
cancellable command set and `abort()` returns false while its `program` call is in flight.

#### 8.12.3 Two-phase One ROM save

The GUI reads the served image on the worker, validates it, opens the existing key-off question, then submits one
`OneRomCommit(image)` command. The worker performs `program`, re-detects the restarted board, and reads back the image
before returning `Committed(ok)`. A disconnect, reconnect or tune generation change during the question drops the stale
proposal and sends no commit. A commit already in flight ignores `abort`; the fake-runner test observes completion and
the post-program scan/read order.

#### 8.12.4 Flag-off and safety boundary

Inline mode continues to use the old command payloads by default: progress callbacks are omitted, and the new worker-only
running-bank fields are false unless the threaded dialog path sets them. GUI prechecks remain for friendly wording, but a
threaded `WriteBank` or `CopyBank` rechecks the destination on the worker immediately before device write traffic. This
closes the Banks dialog `_running_check` TOCTOU gap without treating a GUI check as authoritative.

OBSERVED on Linux: worker progress handlers run on the GUI thread, fake-port calls run only on the worker, stale One ROM
proposals are not committed, and no QThread remains after the threaded fixtures close. UNKNOWN: real Ostrich timings,
real One ROM restart/flash behavior, Windows serial cancellation/close behavior, and all hardware safety outcomes.


### 8.13 Slice 6 as built (busy UI and lifecycle policy, `TSMEC_HW_THREADED=1`)

Status: built and tested with synthetic tunes, simulated Ostrich ports and the fake One ROM runner. The flag remains
opt-in and its default is off. The status bar now shows the command label, block progress and an explicit Abandon
button only for cancellable commands. One ROM flash commits have no Abandon route. Bulk and connect actions are gated
while worker traffic is busy, while PANIC, A/B, Back to the working bank, Disconnect, live editing, undo, redo and Save
remain available as specified by section 2.9.

Close waits in a bounded Qt event loop for a cancellable operation. After the 15 second Ostrich bound it asks the
driver to abandon, waits for the worker result, and shows the unchanged S6 mixed-ROM text before closing when bytes may
have been written. A OneRomCommit close is ignored with the key-off and flash-programming warning, once per refused
close sequence, and a later close succeeds after the commit resolves. `closeEvent`, `QApplication.quit()` and the
registered exit hook join the QThread when possible; no live flash commit is force-terminated. Success, failure,
disconnect and stale-result paths clear the busy view and action gate.

OBSERVED on Linux: the slice-6 GUI tests, threaded worker and exit tests, the no-fixture flag-off suite, ruff and
`check_all.py --quick`. UNKNOWN: hardware, Windows serial close behavior, and real flash safety outcomes.


### 8.14 Slice 7 as built (threaded hardware mode is the GUI default)

Status: built and tested with synthetic tunes, simulated Ostrich ports and the fake One ROM runner. Nothing was run
on hardware or Windows. Slice 7 changes only how the GUI selects the already-built S7 worker: `MainWindow` reads
`TSMEC_HW_THREADED` once during construction. When it is unset, the threaded executor is selected. The recommended
explicit values are `1`/`true`/`yes`/`on` for threaded mode and `0`/`false`/`no`/`off` for the legacy synchronous
mode (case-insensitive, with surrounding whitespace ignored). Invalid values select the synchronous path, retaining
the old exact-`1` fallback rather than silently enabling worker-owned hardware traffic.

The flag-off path is the slice-6 synchronous path byte-for-byte: it does not construct a worker or busy widget.
Threaded mode keeps the slice-6 lifecycle policy and One ROM commit safety unchanged; this slice changes the default,
not the queue, command vocabulary, worker ownership, cancellation, or close policy. Regression tests cover unset, all
recommended explicit spellings, explicit opt-out, invalid values, absence of the busy widget in opt-out mode, and the
busy path in default and explicit-on modes.

OBSERVED on Linux: the selection and busy-widget tests, the no-fixture suite, fixture-backed suite when available,
ruff and `check_all.py --quick`. UNKNOWN: hardware, Windows serial close behavior, and real flash safety outcomes.
