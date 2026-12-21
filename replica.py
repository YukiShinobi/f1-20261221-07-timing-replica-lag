"""Measure delivery lag from event logs, or compare two Race Data API SQLite copies."""
import argparse
from collections import defaultdict
from contextlib import closing
import csv
import json
from pathlib import Path
import re
import sqlite3


def read_log(path, at, offset=0):
    sessions = defaultdict(lambda: defaultdict(list))
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, strict=True)
        if next(reader, None) != ["session", "event_id", "time_ms", "payload_id"]:
            raise ValueError(f"{path}: expected session,event_id,time_ms,payload_id")
        for row in reader:
            if (len(row) != 4 or not all(re.fullmatch(r"[-A-Za-z0-9_.:]{1,128}", row[i])
                                         for i in (0, 1, 3))
                    or not re.fullmatch(r"[0-9]{1,18}", row[2])):
                raise ValueError(f"{path} line {reader.line_num}: invalid event")
            session, event_id, time, payload = row
            when = int(time) - offset
            if when <= at:
                sessions[session][event_id].append((when, payload))
    return sessions


def incidents(intervals, at):
    """Sweep half-open periods above the limit. Coalesce touching periods."""
    changes = defaultdict(int)
    for started, cleared in intervals:
        changes[started] += 1
        if cleared is not None:
            changes[cleared] -= 1
    result = []
    active = 0
    for time, change in sorted(changes.items()):
        if active == 0:
            current = dict(start_ms=time, recovered_ms=None, peak_overdue=0, duration_ms=at - time)
            result.append(current)
        active += change
        current["peak_overdue"] = max(active, current["peak_overdue"])
        if active == 0:
            current.update(recovered_ms=time, duration_ms=time - current["start_ms"])
    return result


def summarize(circuit, factory, at, limit):
    # One authoritative payload per source event, with identical retries allowed.
    ordered = []
    for event, sends in circuit.items():
        if len({payload for _, payload in sends}) != 1:
            raise ValueError(f"conflicting source payloads for {event}")
        sent, payload = min(sends)
        ordered.append((sent, event, payload))

    delays, spans, pending, blocked = [], [], [], []
    conflicts, early, matches = [], [], []
    prefix = None
    for sent, event, payload in sorted(ordered):
        arrivals = factory.get(event, [])
        if any(tag != payload for _, tag in arrivals):
            conflicts.append(event)
        valid = []
        for time, tag in arrivals:
            if tag == payload:
                if time < sent:
                    early.append(dict(event_id=event, difference_ms=time - sent))
                else:
                    valid.append(time)
        seen = min(valid, default=None)
        if seen is None:
            pending.append(dict(event_id=event, age_ms=at - sent, overdue=at - sent > limit))
        else:
            if pending:
                blocked.append(event)
            else:
                prefix = event
            delays.append(seen - sent)
            matches.append(dict(event_id=event, lag_ms=seen - sent))
        end = seen if seen is not None else at
        if end - sent > limit:
            spans.append((sent + limit, seen))

    delays.sort()
    def percentile(p):
        return delays[(len(delays) * p + 99) // 100 - 1] if delays else None

    return dict(source_events=len(circuit), matched=matches, p50_ms=percentile(50),
                p95_ms=percentile(95), max_ms=percentile(100),
                source_retries=sum(len(v) - 1 for v in circuit.values()),
                factory_repeats=sum(len(v) - 1 for v in factory.values()),
                factory_only=sorted(factory.keys() - circuit.keys()),
                payload_conflicts=conflicts, early_arrivals=early,
                replicated_through=prefix, received_beyond_gap=blocked,
                pending=pending, incidents=incidents(spans, at))


def inspect(circuit, factory, at, limit, offset=0):
    if at < 0 or limit < 0:
        raise ValueError("snapshot and limit must be non-negative milliseconds")
    a, b = read_log(circuit, at), read_log(factory, at, offset)
    sessions = {key: summarize(a.get(key, {}), b.get(key, {}), at, limit)
                for key in sorted(a.keys() | b.keys())}
    return dict(at_ms=at, limit_ms=limit, factory_offset_ms=offset, sessions=sessions)


def snapshot(path, *, strict=False):
    # Copies can assign different row IDs even when the stored timings agree.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if strict and db.execute("""
            SELECT 1 FROM lap_sources AS s LEFT JOIN laps AS l ON l.id = s.lap_id
            WHERE l.id IS NULL OR s.source IS NULL LIMIT 1
        """).fetchone():
            raise ValueError("orphaned or null source tag")
        rows = db.execute("""
            SELECT l.session_id, l.lap_number, l.lap_time_ms, s.source
            FROM laps AS l LEFT JOIN lap_sources AS s ON s.lap_id = l.id
        """)
        result = {}
        for session, lap, ms, source in rows:
            if (session, lap) in result:
                raise ValueError("duplicate session and lap")
            result[session, lap] = (ms, source)
        return result


def reconcile(circuit, factory):
    a, b = snapshot(circuit), snapshot(factory)
    differences = []
    for key in sorted(a.keys() | b.keys()):
        if key not in a:
            flags = ["factory_only"]
        elif key not in b:
            flags = ["missing"]
        else:
            flags = [name for index, name in enumerate(("time", "source"))
                     if a[key][index] != b[key][index]]
        if flags:
            differences.append(dict(session=key[0], lap=key[1], issues=flags,
                                    circuit_ms=a[key][0] if key in a else None,
                                    factory_ms=b[key][0] if key in b else None))
    return dict(equal=len(a.keys() | b.keys()) - len(differences), differences=differences)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    for name, action in [("events", inspect), ("copies", reconcile)]:
        cmd = commands.add_parser(name)
        cmd.set_defaults(action=action)
        cmd.add_argument("circuit", type=Path)
        cmd.add_argument("factory", type=Path)
        if name == "events":
            cmd.add_argument("--at", type=int, required=True, help="snapshot time in circuit ms")
            cmd.add_argument("--limit", type=int, default=100, help="allowed delivery time in ms")
            cmd.add_argument("--offset", type=int, default=0, help="factory clock minus circuit clock (ms)")
    args = vars(parser.parse_args())
    action = args.pop("action")
    try:
        print(json.dumps(action(**args), indent=2))
    except (OSError, ValueError, csv.Error, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
