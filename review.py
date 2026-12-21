"""Generate an offline, script-free timing review."""
from html import escape
import json


CSS = """
*{box-sizing:border-box}
body{background:#100c0f;color:#fff6ea;font:16px/1.55 system-ui,sans-serif;margin:0}
main{overflow-wrap:anywhere;width:min(1100px,92%);margin:5vh auto}
header,footer,.switch{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center}
header,footer{border-block:1px solid #58303c;padding:14px 0}
header,small,.badge,.num{font:600 13px/1.5 monospace;letter-spacing:.07em;text-transform:uppercase}
header,small,summary,strong{color:#ff698e}
h1{font-size:clamp(32px,5vw,64px);line-height:1.08;letter-spacing:-.04em;margin:.6em 0}
h2{margin:0;font-size:1.4em}
p,footer{color:#d9c7c4}
label,summary{cursor:pointer}
label{display:inline-block;border:1px solid #754453;border-radius:3px;padding:7px 14px;font-size:14px}
input{position:absolute;opacity:0;width:1px;height:1px}
#before:checked~.switch [for=before],#after:checked~.switch [for=after]{background:#ff4e7d;color:#100c0f;font-weight:700}
#before:focus-visible~.switch [for=before],#after:focus-visible~.switch [for=after]{outline:2px solid #fff6ea;outline-offset:3px}
#before:checked~.after,#after:checked~.before{display:none}
section{padding:24px 0;margin:24px 0;border-block:1px solid #58303c}
.track{display:flex;gap:4px;overflow-x:auto;padding:8px 0 16px}
.tile{flex:1 0 46px;text-align:center;font:600 15px/2.3 monospace}
.tile span,.num{display:block;background:#271c21;margin-top:4px;border-radius:3px}
.num{color:#bda7aa;padding:4px 0}
.selected .num{color:#fff6ea;background:#7f193a}
.tile .insert{color:#100c0f;background:#ff4e7d}
.tile .block{background:repeating-linear-gradient(135deg,#461524 0 6px,#30131d 6px 12px)}
.key{display:flex;gap:6px 24px;flex-wrap:wrap;font-size:14px}
details{padding:12px 0;border-top:1px solid #472933}
summary{font-weight:600;overflow-wrap:anywhere}
pre{overflow:auto;padding:14px;background:#24181e}
table{border-collapse:collapse;width:100%;font-size:14px}
td,th{text-align:left;overflow-wrap:anywhere;padding:7px;border-bottom:1px solid #472933}
footer{margin-top:28px;font:12px/1.6 monospace;overflow-wrap:anywhere}
"""


def span(w):
    return f'{w["first"]}–{w["last"]}' if w["length"] else "none"


def rail(report, mode):
    window = report["baseline" if mode == "before" else "chosen"]
    pieces = []
    previous = None
    for row in report["evidence"]:
        lap = row["lap"]
        if previous is not None and lap - previous > 1:
            pieces.append('<div class="tile" title="Gap in both copies">…</div>')
        previous = lap
        selected = window["length"] and window["first"] <= lap <= window["last"]
        parts = [f'<div class="num">{lap}</div>']
        for name in report["sessions"]:
            state = row["states"][name]
            if state == "missing":
                kind, symbol = ("insert", "+") if selected else ("missing", "–")
            elif state == "equal":
                kind, symbol = "match", "✓"
            else:
                kind, symbol = "block", "×"
            parts.append(f'<span class="{kind}" title="{escape(name)} · {state}">{symbol}</span>')
        cls = "tile selected" if selected else "tile"
        pieces.append(f'<div class="{cls}">{"".join(parts)}</div>')
    return f"""<div class="{mode}">
    <p><strong>{window['length']} consecutive laps</strong> &nbsp; Laps {span(window)}
    &nbsp; / &nbsp; {window['posts']} requests &nbsp; / &nbsp; {window['inserts']} rows to insert</p>
    <div class="track" tabindex="0" role="group" aria-label="Lap comparison">{''.join(pieces)}</div></div>"""


def render(report, demo):
    chosen, current, minimum = (report[k] for k in ("chosen", "baseline", "minimum_for_target"))
    label = "Synthetic rehearsal" if demo else "Local snapshots"
    names = [escape(s) for s in report["sessions"]]
    price = (f'{minimum["posts"]} requests for laps {span(minimum)}' if minimum
             else "unreachable even with unlimited requests")
    rows = []
    for item in report["evidence"]:
        values = [item["states"][s].replace("_", " ") for s in report["sessions"]]
        if values != ["equal", "equal"]:
            rows.append(f'<tr><td>{item["lap"]}</td><td>{values[0]}</td><td>{values[1]}</td></tr>')
    for lo, hi in report["absent_ranges"]:
        rows.append(f'<tr><td>{lo}–{hi}</td><td colspan="2">Absent from both copies</td></tr>')
    bodies = []
    for i, request in enumerate(report["requests"], 1):
        data = request["body"]
        numbers = [str(r["lapNumber"]) for r in data.get("laps", [data])]
        bodies.append(f"""<details><summary>{i:02} &nbsp; POST {escape(request['path'])} ·
        {escape(data['sessionId'])} · Laps {', '.join(numbers)}</summary>
        <pre>{escape(json.dumps(data, indent=2))}</pre></details>""")
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Factory timing review</title><style>{CSS}</style>
<main><header><span>Factory timing &nbsp; / &nbsp; {label}</span><span>Read only · {report['budget']} request budget</span></header>
<h1>From {current['length']} to {chosen['length']} comparable laps</h1>
<p>Top row <b>{names[0]}</b> &nbsp; / &nbsp; Bottom row <b>{names[1]}</b><br>
Target of {report['target']} laps &nbsp; · &nbsp; {price}.</p>
<section>
<input name="view" id="before" type="radio"><input name="view" id="after" type="radio" checked>
<div class="switch"><h2>Shared timing window</h2><div>
<label for="before">As stored</label> <label for="after">Proposed</label></div></div>
{rail(report, 'before')}{rail(report, 'after')}
<div class="key"><span>✓ Exact match</span><span><strong>+ Planned insert</strong></span>
<span>– Missing</span><span>× Blocked</span><span>Burgundy lap numbers mark the window</span></div>
</section>
<h2>Review the proposed writes</h2>
<p>Nothing has been sent. A mismatched source blocks a lap even if both times agree.
A missing circuit time cannot be reconstructed here.</p>
{''.join(bodies) or '<p>No writes proposed.</p>'}
<details><summary>Exceptions before recovery</summary>
<table><tr><th>Lap</th><th>{names[0]}</th><th>{names[1]}</th></tr>{''.join(rows)}</table></details>
<footer><div>Circuit SHA-256<br>{report['circuit_sha256']}</div>
<div>Factory SHA-256<br>{report['factory_sha256']}</div></footer></main></html>"""
