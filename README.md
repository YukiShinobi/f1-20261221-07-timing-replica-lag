# Timing replica lag

How much timing data can the factory safely replay when events arrive out of order? At 305 ms in this synthetic session, events 105 and 111 have arrived but 104 still has the wrong payload. The complete sequence ends at **101**. At 350 ms a valid retry closes the gap.

![Overlapping delays for events 104 and 105 recover at 350 ms. Event 115 remains overdue at 650 ms.](timeline.svg)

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
