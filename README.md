# Timing replica lag

How much timing data can the factory safely replay when events arrive out of order? At 305 ms in this synthetic session, events 105 and 111 have arrived but 104 still has the wrong payload. The complete sequence ends at **101**. At 350 ms a valid retry closes the gap.

![Overlapping delays for events 104 and 105 recover at 350 ms. Event 115 remains overdue at 650 ms.](timeline.svg)

[Rehearse a recovery](#recover-a-two-car-comparison) · [Inspect SQLite copies](#check-the-stored-laps) · [Portfolio demo](https://yuki-motorsport-lab.vercel.app/)

The public demo illustrates synthetic telemetry separately. Delivery logs and recovery plans run locally.

## Rewind the session

Run with Python 3.10+ and the standard library. The command reads local files and prints JSON.

```sh
python replica.py events circuit.csv factory.csv --at 305
python replica.py events circuit.csv factory.csv --at 650 --limit 100
python -m unittest -v
```

Both CSVs use `session,event_id,time_ms,payload_id`. Use a common clock in integer milliseconds, a stable event ID per session and an opaque identifier for the payload version. IDs accept 1–128 ASCII letters, digits, underscores, dots, hyphens and colons. No real feed is bundled. Only process logs you have permission to use. Keep private inputs in `local-data/`.

- The circuit time marks first emission. Factory times mark observed application of a payload. If the factory clock is 7 ms ahead, pass `--offset 7`. That amount is subtracted before the inclusive snapshot cutoff. Drift during a capture is outside the model.
- The first matching version at or after emission determines latency. Earlier observations, payload mismatches, factory-only IDs and repeats remain visible. Conflicting source versions stop the analysis. A later wrong version warrants a database check even if a correct version arrived first.
- Latency percentiles use nearest rank over matched events. Empty groups have null percentiles. Read pending ages alongside p95. An outage can leave only the fast events in that statistic.
- `replicated_through` ends at the first gap in source order, sorted by send time then event ID as text. Sparse IDs are valid. `received_beyond_gap` lists later events with valid arrivals.
- The default limit is 100 ms. Delays strictly above that limit contribute intervals from deadline to receipt. Overlapping or touching intervals form one incident. A null recovery time means it is still open at the snapshot. At 650 ms, the first incident lasted 150 ms with two events overdue at its peak. The second has been open for 50 ms.

## Check the stored laps

For two consistent, closed SQLite copies from the [race data API](https://github.com/YukiShinobi/Race-data-API-and-database), run

```sh
python replica.py copies local-data/circuit.db local-data/factory.db
```

Each file opens in read-only mode. The query joins `laps` to `lap_sources` and compares session and lap keys, timing values and source tags. It ignores local row IDs and import timestamps. Use event logs to establish delivery time. The two snapshots alone can only establish differences in stored content.

## Recover a two-car comparison

The circuit holds the reference timings. A factory replica is missing four rows before a two-car debrief. Replaying the original batches would collide with existing laps. Given two POST requests, which consecutive stretch can we restore without replacing anything?

Run this invented incident offline with Python 3.10+ and open `review.html`. Toggle **As stored** and **Proposed**, then expand the two requests. Choose a fresh HTML filename each time.

```sh
python recovery.py demo --budget 2 --target 8 --html review.html
python recovery.py demo --budget 1 --target 8
python -m unittest -v
```

| Request budget | Best shared span | Consecutive laps | Proposed inserts |
| ---: | --- | ---: | --- |
| 0 | 13–15 | 3 | None |
| 1 | 6–9 | 4 | B8 |
| 2 | 1–9 | 9 | A2 and A5 together, B4 and B8 together |

**Interview walkthrough.** Point to the two separated gaps on car A. A single batch can bridge both because their source and session match. Four missing rows cost only two calls. At lap 10 the factory has the correct time under a different source tag. Even unlimited calls cannot extend this window through that conflict. B12 has no authoritative duration, so it stays unknown.

### From closed copies to a reviewed plan

Use two permission-cleared, consistent SQLite snapshots from the [Race Data API](https://github.com/YukiShinobi/Race-data-API-and-database/tree/18effef8b83f8d371ed20459c09678fde40ef129). Retain the original conversion manifests. Keep private copies, plans and HTML inside the ignored `local-data/` directory. Replace A and B with two comparable session IDs, one per car. Both must exist at the circuit. Never copy an open database without its pending writes.

```sh
python recovery.py plan local-data/circuit.db local-data/before.db A B --budget 2 --target 8 --html local-data/review.html > local-data/plan.json
```

- `baseline` requires identical times and source tags in both copies for both cars. A disagreement, a missing circuit value or a gap in lap numbers breaks the sequence. Inspect `evidence` and `absent_ranges` for the reasons. Unlike the delivery log, this checks stored values at one instant.
- `chosen` maximises consecutive laps within the request budget. Ties favour fewer calls, then fewer inserts, then the earliest start. The independent `minimum_for_target` finds the cheapest window of exactly the requested length, even when over budget. Null means unreachable. The proposed bodies always follow `chosen`.
- `requests` contains paths and JSON bodies only. Each tagged group uses one POST to `/api/imports` per 500 rows or fraction thereof, preserving the original source verbatim. Each untagged lap requires its own `/api/laps` call. The planner never sends requests, guesses a source, or changes a copy.
- The sorted scan maintains counts by session and source as laps enter and leave the window. Removing a lap can only maintain or lower cost. The earliest affordable start gives the longest span ending at that lap. The inverse query slides a fixed width. Each scan is linear after sorting and skips arbitrarily large holes without expanding them.

### Check the result after a restart

For a local rehearsal use a disposable clone of the factory snapshot. Review each request and its source before applying it to the clone. Only use the original copies for comparison. A duplicate returns 409 and rolls back that request. Separate POSTs commit independently. On interruption, close the service and compare the resulting copy before replanning from it.

```sh
python recovery.py verify local-data/circuit.db local-data/before.db local-data/plan.json local-data/after.db
```

Verification reconstructs the plan from the original inputs and checks the entire expected lap store, including sessions outside the chosen window. Each request is classified as present, absent, partial or conflicting. Exit 0 means exact agreement with a nonempty window, 1 means deviations or no window, and 2 means invalid inputs or a changed plan. A partial batch suggests other activity or inconsistent evidence. It cannot establish which writer acted.

The SHA-256 digests cover sorted session, lap, milliseconds and source values. They exclude database row IDs, import timestamps and receipts. They detect changes to those logical values but cannot authenticate the original data. Agreement with the plan can leave pre-existing conflicts outside the window. The budget models call count only. Timing coverage says nothing about comparable weather, tyre condition or pit laps.

### Integration evidence

The unit suite checks both searches against exhaustive enumeration on 1,500 seeded layouts. It also checks the 500-row boundary, sparse 32-bit IDs, partial recovery and unexpected edits. The [workflow](.github/workflows/rehearsal.yml) pins the [dashboard converter](https://github.com/YukiShinobi/-Motorsport-telemetry-dashboard/tree/fe692a34318ed6bf0866573d3bcd5ba930439a91) and API to reviewed main snapshots. To reproduce with those checkouts and .NET 10, run from this directory.

```sh
dotnet build ../Race-data-API-and-database -c Release
python check_pipeline.py ../-Motorsport-telemetry-dashboard ../Race-data-API-and-database
```

The test passes invented OpenF1-shaped records through the converter, checks source hashes and millisecond values, starts the API on loopback with temporary databases and interrupts recovery after one request. It expects a duplicate to return 409, a successful second batch, and B to be 97 ms slower on each of laps 1–9 after restart. B12 must remain absent.

The optional browser regression check needs Python Playwright and a local Chromium executable. Run `python check_review.py /path/to/chromium` to check both views, expanded request bodies, an empty window and maximum-length session IDs at 360 and 1100 pixels. No network requests are expected.

This is an AI-assisted student project. All fixtures are synthetic, including records passed through the historical converter. No race feed, team infrastructure or external deployment is involved.
