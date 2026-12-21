"""Plan a two-car timing recovery against closed Race Data API copies. Never sends requests."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from replica import snapshot


def positive(value):
    return type(value) is int and 0 < value <= 2**31 - 1


def session_id(name):
    return isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", name)


def validate(rows):
    for (name, lap), (ms, tag) in rows.items():
        if not session_id(name) or not positive(lap) or not positive(ms):
            raise ValueError("expected an API session ID and positive 32-bit lap and milliseconds")
        if tag is not None and (not isinstance(tag, str) or not re.fullmatch(r"[-\w.:]{1,128}", tag, re.ASCII)):
            raise ValueError("invalid API source tag")


def digest(rows):
    # Logical contents survive an API restart, reimport or SQLite vacuum.
    ordered = sorted((name, lap, ms, tag) for (name, lap), (ms, tag) in rows.items())
    return sha256(json.dumps(ordered, separators=(",", ":")).encode()).hexdigest()


def status(key, circuit, factory):
    if key not in circuit:
        return "factory_only" if key in factory else "no_timing"
    if key not in factory:
        return "missing"
    ms, source = circuit[key]
    actual, tag = factory[key]
    if ms != actual:
        return "time" if source == tag else "time_and_source"
    return "equal" if source == tag else "source"


@dataclass(frozen=True)
class Window:
    first: int | None = None
    last: int | None = None
    posts: int = 0
    inserts: int = 0

    @property
    def length(self):
        return 0 if self.first is None else self.last - self.first + 1

    def summary(self):
        return dict(first=self.first, last=self.last, length=self.length,
                    posts=self.posts, inserts=self.inserts)


class Ledger:
    """A tagged batch holds up to 500 rows. Untagged laps must go one by one."""
    def __init__(self):
        self.count = Counter()
        self.posts = self.inserts = 0

    def change(self, groups, step):
        for group in groups:
            size = 1 if group[1] is None else 500
            n = self.count[group]
            # Difference of ceil((n + step) / size) and ceil(n / size).
            self.posts += (n + step + size - 1) // size - (n + size - 1) // size
            self.count[group] += step
            self.inserts += step


def search(points, *, budget=None, target=None):
    """Each point is a lap number and its missing (session, source) groups, or a barrier."""
    if (budget is None) == (target is None):
        raise ValueError("choose one search mode")
    if target is not None and not positive(target):
        raise ValueError("invalid target")
    if budget is not None and (type(budget) is not int or budget < 0):
        raise ValueError("invalid budget")
    best = Window()
    left, ledger = 0, Ledger()
    for right, (lap, groups) in enumerate(points):
        if groups is None:
            left, ledger = right + 1, Ledger()
            continue
        if right and points[right - 1][0] != lap - 1:
            left, ledger = right, Ledger()
        ledger.change(groups, 1)
        # Adding a lap cannot lower the cost. Once over budget, discard the
        # earliest laps until feasible. The inverse query uses a fixed width.
        while ((budget is not None and ledger.posts > budget) or
               (target is not None and right - left + 1 > target)):
            ledger.change(points[left][1], -1)
            left += 1
        if left > right or (target is not None and right - left + 1 != target):
            continue
        w = Window(points[left][0], lap, ledger.posts, ledger.inserts)
        # Right endpoints increase, so an exact tie already has the earliest start.
        if (-w.length, w.posts, w.inserts) < (-best.length, best.posts, best.inserts):
            best = w
    return best


def requests_for(window, circuit, factory, pair):
    if not window.length:
        return []
    grouped = defaultdict(list)
    for number in range(window.first, window.last + 1):
        for session in pair:
            if (session, number) not in factory:
                ms, tag = circuit[session, number]
                grouped[session, tag].append(dict(lapNumber=number, lapTimeMs=ms))
    requests = []
    for (session, tag), rows in grouped.items():
        if tag is None:
            for row in rows:
                requests.append(dict(path="/api/laps", body=dict(sessionId=session, **row)))
        else:
            for i in range(0, len(rows), 500):
                body = dict(sessionId=session, source=tag, laps=rows[i:i + 500])
                requests.append(dict(path="/api/imports", body=body))
    return requests


def plan(circuit, factory, pair, budget, target):
    validate(circuit)
    validate(factory)
    if len(pair) != 2 or not all(map(session_id, pair)) or len(set(pair)) != 2:
        raise ValueError("supply two distinct API session IDs")
    if not set(pair) <= {name for name, _ in circuit}:
        raise ValueError("both sessions must exist on the circuit")
    if type(budget) is not int or budget < 0 or not positive(target):
        raise ValueError("use a nonnegative request budget and positive target length")

    points, evidence, gaps = [], [], []
    for lap in sorted({n for name, n in circuit.keys() | factory.keys() if name in pair}):
        if points and lap > points[-1][0] + 1:
            gaps.append([points[-1][0] + 1, lap - 1])
        states = {name: status((name, lap), circuit, factory) for name in pair}
        feasible = all(s in ("equal", "missing") for s in states.values())
        groups = [(name, circuit[name, lap][1]) for name in pair if states[name] == "missing"]
        points.append((lap, groups if feasible else None))
        evidence.append(dict(lap=lap, states=states))

    chosen = search(points, budget=budget)
    minimum = search(points, target=target)
    return dict(format="timing-recovery-v1", sessions=list(pair), budget=budget, target=target,
                circuit_sha256=digest(circuit), factory_sha256=digest(factory),
                baseline=search(points, budget=0).summary(), chosen=chosen.summary(),
                minimum_for_target=minimum.summary() if minimum.length else None,
                requests=requests_for(chosen, circuit, factory, pair),
                evidence=evidence, absent_ranges=gaps)


def verify(saved, circuit, factory, after):
    """Rebuild the approved plan, then compare logical contents across the whole copy."""
    if not isinstance(saved, dict) or not isinstance(saved.get("sessions"), list):
        raise ValueError("invalid plan")
    rebuilt = plan(circuit, factory, saved["sessions"], saved.get("budget"), saved.get("target"))
    if json.dumps(saved, sort_keys=True) != json.dumps(rebuilt, sort_keys=True):
        raise ValueError("plan or original snapshots changed")
    validate(after)
    expected, outcomes = factory.copy(), []
    for request in rebuilt["requests"]:
        body = request["body"]
        states = []
        for row in body.get("laps", [body]):
            key = body["sessionId"], row["lapNumber"]
            expected[key] = circuit[key]
            states.append(status(key, circuit, after))
        if all(s == "equal" for s in states):
            outcomes.append("present")
        elif all(s == "missing" for s in states):
            outcomes.append("absent")
        elif all(s in ("missing", "equal") for s in states):
            outcomes.append("partial")
        else:
            outcomes.append("conflict")
    deviations = [dict(session=k[0], lap=k[1], issue=status(k, expected, after))
                  for k in sorted(expected.keys() | after.keys()) if expected.get(k) != after.get(k)]
    return dict(verified=not deviations and bool(rebuilt["chosen"]["length"]),
                expected_sha256=digest(expected), observed_sha256=digest(after),
                requests=outcomes, deviations=deviations)


def example():
    # Invented split capture. No duration for B12. A10 has a changed source at the factory.
    circuit = {(name, lap): (81200 + (lap * 31 % 190) + offset, "synthetic:" + name)
               for name, offset in [("A", 0), ("B", 97)] for lap in range(1, 16)
               if (name, lap) != ("B", 12)}
    factory = circuit.copy()
    for key in [("A", 2), ("A", 5), ("B", 4), ("B", 8)]:
        del factory[key]
    factory["A", 10] = (circuit["A", 10][0], "synthetic:other")
    return circuit, factory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("plan", "demo", "verify"):
        cmd = commands.add_parser(name)
        if name != "demo":
            cmd.add_argument("circuit", type=Path)
            cmd.add_argument("factory", type=Path)
        if name == "verify":
            cmd.add_argument("saved", type=Path)
            cmd.add_argument("after", type=Path)
        else:
            if name == "plan":
                cmd.add_argument("sessions", nargs=2)
            cmd.add_argument("--budget", type=int, default=2, help="maximum POST requests")
            cmd.add_argument("--target", type=int, default=8, help="desired consecutive laps")
            cmd.add_argument("--html", type=Path, help="create an offline review at a new path")
    args = parser.parse_args()
    try:
        demo = args.action == "demo"
        a, b = example() if demo else (snapshot(args.circuit, strict=True), snapshot(args.factory, strict=True))
        if args.action == "verify":
            result = verify(json.loads(args.saved.read_text(encoding="utf8")), a, b,
                            snapshot(args.after, strict=True))
            print(json.dumps(result, indent=2))
            return 0 if result["verified"] else 1
        pair = ["A", "B"] if demo else args.sessions
        result = plan(a, b, pair, args.budget, args.target)
        if args.html:
            from review import render
            html = render(result, demo)
            with args.html.open("x", encoding="utf8") as out:
                out.write(html)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
