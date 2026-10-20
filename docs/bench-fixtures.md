# Bench fixtures: schema, import and replay

A bench fixture is the reusable part of a hardware session: what each step did, what
the device said, and the bytes needed to push through the parsers later. This note is
for whoever maintains the kit or imports a new capture. The session itself is in
`docs/bench-runbook.md`.

Nothing in this repository was recorded from a car. Every fixture in
`tests/bench_fixtures/` is synthetic, labelled `SYNTHETIC ...`, and says
`"provenance": "synthetic"`. A real capture belongs to the owner: import it outside the
repository, do not commit it, and do not copy it into `tests/`.

## One fixture, one JSON file

```json
{
  "schema": "tsmec.bench.fixture/1",
  "kind": "logger",
  "label": "logger check on /dev/ttyUSB0",
  "provenance": "capture",
  "created": "2026-10-19T19:18:44",
  "started": "2026-10-19T19:18:44",
  "device": {"port": "/dev/ttyUSB0", "firmware": "20.09",
             "banks": {"edit": 0, "car_runs": 0}},
  "steps": [
    {"name": "Open the port", "ok": true, "detail": "opened at 7812 baud",
     "hint": "", "ms": 3.0}
  ],
  "captures": [
    {"device": "logger", "name": "ram_00_0f", "format": "ram", "encoding": "hex",
     "provenance": "raw", "address": 0, "bytes": "00 01 02 03 04 05 06 07 08 09 0a 0b 0c 0d 0e 0f",
     "note": "RAM bytes as printed by the logger check"}
  ],
  "redactions": [{"kind": "vin", "count": 1}],
  "identity": {"cal_id": "1234"},
  "extras": {"bytes_per_second": 1234},
  "source": {"report": "logger-check-20261019-120000.json", "format": "json",
             "importer": "tsmec.bench/1", "dropped_fields": ["note"]},
  "notes": "Imported from a report; nothing was re-run and no hardware was touched."
}
```

Top-level keys are fixed. `fixtures.validate` refuses unknown keys, missing fields,
bad booleans, and bytes that do not decode, with a message naming the field. A fixture
that is half-valid is never loaded.

### Fields

| Key | Meaning |
| --- | --- |
| `schema` | Always `tsmec.bench.fixture/1` |
| `kind` | `logger`, `ostrich`, `wideband`, `drb` or `rbcp` |
| `label` | Human name. Synthetic fixtures must start with `SYNTHETIC` (enforced) |
| `provenance` | `synthetic` (authored, proves nothing about a car) or `capture` (from a report) |
| `created` | When the fixture was written |
| `started` | When the session started, as the report recorded it |
| `device` | `port`, `firmware`, `banks` where the report had them |
| `steps` | `name`, `ok` (true, false, null), `detail`, `hint`, `ms` |
| `captures` | Byte records, see below |
| `redactions` | Counts by kind (`vin`, `plate`, `email`, `path`); no values |
| `identity` | Calibration identity the report itself labelled (`cal_id`, `calibration_id`, `cal_part_number`, `part_number`) |
| `extras` | Whitelisted report extras: `bytes_per_second`, `cal_values_differing_from_open_tune` |
| `source` | Report file name, format, importer version, names of dropped report fields |
| `notes` | Free text; never contains redacted values |

## Capture records

Each capture has `device`, `name`, `format`, `provenance`, optional `note`, and an
`encoding` that says how its bytes are stored.

| Device | `format` | `encoding` | Required | Replay does |
| --- | --- | --- | --- | --- |
| logger | `ram` | `hex` | `address`, `bytes` | Synthesizes the hi-speed handshake, reads only those addresses through `SmecLink` |
| logger | `transcript` | `transcript` | `exchanges`, `reads` | Plays each request and compares its response byte through `SmecLink` |
| ostrich | `image` | `base64` or `hex` | 32768 bytes | Loads `SimulatedOstrich`, detects version, reads the ROM back, checks checksum, reset vector and banks |
| ostrich | `read` | `hex` | `address`, `bytes` | Reads that range through `Ostrich` |
| wideband | `aem` or `innovate` | `ascii` or `hex` | `bytes`/`text`, optional `expect`, `chunk_size` | Feeds `AemParser` or `InnovateParser`, compares decoded AFR |
| drb | `transcript` | `transcript` | `exchanges`, optional `actuator`, `expect_taken` | Runs `Drb.actuator` against the recorded replies |
| rbcp | `frames` | `hex` | `layout`, `expect` | Runs `FrameParser` with the recorded layout, compares decoded values |

A transcript is a list of `[request_hex, response_hex]` pairs, in order. The replay
port raises the moment a request does not match the recording, so a driver that starts
asking a different question fails instead of passing quietly.

### Provenance is not decoration

| Value | Means |
| --- | --- |
| `synthetic` | Authored by `tests/bench_fixtures/make_fixtures.py`. Not from a car |
| `raw` | Bytes printed in the report, or read from a file the report points at |
| `derived` | Reconstructed from values the report states. The replay code says how in `note` |

A synthetic fixture cannot hold raw or derived captures, and a capture fixture cannot
hold synthetic ones. `validate` enforces both.

## Importing

```bash
python -m tsmec.bench import REPORT|FOLDER [REPORT|FOLDER ...] [--out DIR] [--rom BIN]
python -m tsmec.bench import REPORT --wideband wb.bin --wideband-kind aem --wideband-expect 14.7,14.8
python -m tsmec.bench replay FIXTURE [FIXTURE ...] [--json]
python -m tsmec.bench list DIR
python -m tsmec.bench capture-wideband PORT --kind aem --seconds 10 --out wb.bin
```

A folder argument imports every `logger-check-*` and `ostrich-check-*` report in it
(the `.json` when both forms exist), so a whole session is one command. Other files in
a reports folder are ignored rather than refused.

`import` reads both shapes hwcheck writes:

- `.json`: authoritative, keeps unrounded step times.
- `.txt`: parsed strictly (header, timestamp, step marks, detail indentation, RESULT).
  It carries the same names, outcomes and details, with step times rounded to
  milliseconds.

Both end up with a hint only on the step that failed, because that is the only place
hwcheck prints one.

It also accepts a bench capture document (`tsmec.bench.capture/1`) for devices hwcheck
does not cover (wideband, DRB, RBCP). It has the same `steps` and `captures` arrays and
a `kind`; `steps` may be empty:

```json
{"schema": "tsmec.bench.capture/1", "kind": "wideband", "label": "bench wideband",
 "provenance": "capture", "created": "2026-10-19T12:00:00",
 "device": {"port": "COM4"}, "steps": [],
 "captures": [{"device": "wideband", "name": "aem", "format": "aem",
               "encoding": "ascii", "provenance": "raw", "text": "14.7\r\n"}]}
```

A report is refused, with the offending line where there is one, if the header is
missing, a step line does not parse, the RESULT line disagrees with the step marks, a
declared capture does not decode, or the result would not validate. The output is
written atomically after validation, so a refusal leaves no file behind.

### What the importer keeps and drops

Kept: the seven logger steps or seven Ostrich steps with their times; the Ostrich
version and bank numbers; the 16-byte RAM dump the logger check prints; a 32K image
found at `<report>.rom.bin`; any capture the report declares; and the two extras in the
table above.

Dropped: every other `extra` key, by name, listed in `source.dropped_fields`. A future
report field cannot leak in just because it was added.

Redacted before anything is copied: VINs (labelled, or 17 characters that pass the
ISO 3779 check digit), plates where the report labels them, email addresses, and home
folders (`/home/name`, `/Users/name`, `C:\Users\name`). Part numbers are kept only when
the report already labelled them as calibration identity, which is why `identity` has
four allowed keys and free text is never mined for a number.

## What replay proves, and what it does not

The tests in `tests/test_bench_replay.py` load every synthetic fixture and assert the
decoded values. They also prove the harness catches drift: a monkeypatched parser, a
driver returning a wrong byte, or a transcript missing a read makes replay fail with
both values in the message. `tests/test_bench_import.py` covers the text and JSON
import paths, the refusals, the redaction, and the wideband attachment.

Replay does not prove the car was right. It proves the parser still turns those bytes
into the same numbers.

### Unverified until a real session

- All of it, on hardware. Every fixture here is synthetic.
- The logger's 62500 baud switch and RAM answers: the fixture uses bytes a simulator
  produced.
- The Ostrich write-back, bank replies and checksum path: model only.
- The DRB actuator replies and the ECU's own test timer: traced from firmware, not
  measured.
- RBCP framing and timings: the spec and the emulated One ROM, never a board.
- Wideband AEM and MTS formats: the makers' published specs, never a gauge.
- A real capture's decoded AFR is only as good as the gauge reading recorded with it.
  Without `--wideband-expect`, replay can only check that values fall in 5 to 30 AFR.

A real session replaces the synthetic fixtures with imported ones. Until then the
runbook says exactly what to send back, and this kit says exactly what it can and cannot
claim about it.
