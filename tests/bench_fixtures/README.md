# Synthetic bench fixtures

Every file here is **synthetic**. None of it was recorded from a car, an ECU, a gauge
or an Ostrich. They exist so the bench replay tests exercise the real parsers on a
machine with no hardware.

- `synthetic-logger-transcript.json`: a full hi-speed session over RAM 0x00-0x0F, as
  request/response bytes.
- `synthetic-ostrich-image.json`: a 32K pattern image with a valid checksum and reset
  vector, plus the first eight bytes as a small read. It is not a tune.
- `synthetic-wideband-aem.json`: three AEM ASCII lines, delivered in 5-byte chunks.
- `synthetic-wideband-innovate.json`: two MTS lambda packets, AFR multiplier 147.
- `synthetic-drb-actuator.json`: DRB 0x13 sub-test 0x08 (radiator fan relay) with the
  engine stopped.
- `synthetic-rbcp-frames.json`: three RBCP frames with layout id 7, every second main
  loop, values computed with the same `Channel.to_eng` the logger uses.

Regenerate them from the repository root with:

```bash
PYTHONPATH=src python tests/bench_fixtures/make_fixtures.py
```

`make_fixtures.py` validates each file before writing it. The tests load the JSON and
never regenerate at test time, so a fixture change shows up as a fixture diff.

A real capture must not be committed here. Import it somewhere outside the repository
(see `docs/bench-fixtures.md`) and keep `tests/bench_fixtures/` synthetic.
