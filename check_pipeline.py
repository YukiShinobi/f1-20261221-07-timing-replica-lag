"""Exercise two pinned companion projects in temporary storage with invented timings."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import sys
from tempfile import TemporaryDirectory

from recovery import example, plan, verify
from replica import snapshot


def convert_pair(convert, folder):
    # Use the same 15-lap incident as the HTML demo. Keep the B12 omission explicit.
    rows, _ = example()
    batches = []
    for driver, name in enumerate("AB", 1):
        raw = folder / f"{name}.json"
        output = folder / name
        raw.write_text(json.dumps([
            dict(session_key=999999, driver_number=driver, lap_number=n,
                 lap_duration=rows[name, n][0] / 1000 if (name, n) in rows else None)
            for n in range(1, 16)
        ]), encoding="utf8")
        manifest = convert(raw, 999999, driver, output)
        batch = json.loads((output / "batch.json").read_text(encoding="utf8"))
        assert manifest["missing_duration"] == ([12] if name == "B" else [])
        assert batch["source"] == manifest["source"]
        assert batch["source"].endswith(sha256(raw.read_bytes()).hexdigest())
        assert all(row["lapTimeMs"] == rows[name, row["lapNumber"]][0] for row in batch["laps"])
        batches.append(batch)
    return batches


def rehearse(api, batches, folder):
    circuit, factory, after = (folder / n for n in ("circuit.db", "factory.db", "after.db"))
    a, b = batches
    pair = [a["sessionId"], b["sessionId"]]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        api.base = "http://127.0.0.1:" + str(sock.getsockname()[1])
    with api.running(circuit):
        for batch in batches:
            assert api.call("/api/imports", batch)[0] == 201
    with api.running(factory):
        for batch, drop in [(a, {2, 5, 10}), (b, {4, 8})]:
            kept = [row for row in batch["laps"] if row["lapNumber"] not in drop]
            assert api.call("/api/imports", batch | {"laps": kept})[0] == 201
        conflict = a | {"source": "synthetic:other", "laps": [a["laps"][9]]}
        assert api.call("/api/imports", conflict)[0] == 201

    src, dest = snapshot(circuit, strict=True), snapshot(factory, strict=True)
    proposed = plan(src, dest, pair, 2, 8)
    assert proposed["baseline"]["length"] == 3
    assert proposed["chosen"]["length"] == 9
    first, second = proposed["requests"]
    # The API has stopped and this temporary test database uses the default rollback journal.
    shutil.copyfile(factory, after)
    with api.running(after):
        assert api.call(**first)[0] == 201
    assert verify(proposed, src, dest, snapshot(after))["requests"] == ["present", "absent"]
    with api.running(after):
        assert api.call(**first)[0] == 409
        assert api.call(**second)[0] == 201
    with api.running(after):
        status, comparison, _ = api.call(f"/api/compare?baseline={pair[0]}&candidate={pair[1]}")
        assert status == 200
        assert [(r["lapNumber"], r["deltaMs"]) for r in comparison["laps"][:9]] == [
            (n, 97) for n in range(1, 10)]
        assert comparison["laps"][11]["candidateMs"] is None
    final = snapshot(after, strict=True)
    assert verify(proposed, src, dest, final)["verified"]
    assert plan(src, final, pair, 0, 8)["chosen"]["length"] == 9
    print("Verified four recovered timings across two POSTs and restart. B minus A = +97 ms on laps 1–9.")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dashboard", type=Path)
    parser.add_argument("api", type=Path, help="Race Data API checkout built in Release mode")
    args = parser.parse_args()
    sys.path.insert(0, str(args.dashboard.resolve()))
    from motorsport.openf1 import convert
    sys.path.insert(0, str(args.api.resolve()))
    import check_api

    os.chdir(args.api)
    with TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        rehearse(check_api, convert_pair(convert, folder), folder)
