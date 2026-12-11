"""Factory dashboard: a local web page showing every run, its stages, tasks, gates and reviews.

  python3 dashboard.py [--port 8380]      (or: factory ui)

Listens on 127.0.0.1 only. Reads run files and Gas City's status API; changes nothing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import load_json  # noqa: E402
from status import git_log, run_state  # noqa: E402

HERE = Path(__file__).resolve().parent
CITY = HERE.parent.parent
RUNS = CITY / "runs"
GC_URL = "http://127.0.0.1:8372"
CITY_NAME = CITY.name
RUN_ID = re.compile(r"^r[0-9-]+$")
REPORT = re.compile(r"^[A-Za-z0-9_.-]+\.md$")


def city_health() -> dict:
    try:
        with urllib.request.urlopen(f"{GC_URL}/v0/city/{CITY_NAME}/status", timeout=2) as resp:
            s = json.load(resp)
        return {"up": True, "agents_running": s.get("running", 0), "agents_total": s["agents"]["total"],
                "rigs": s["rigs"]["total"], "work": s.get("work", {}), "version": s.get("version"),
                "suspended": s.get("suspended", False)}
    except Exception:  # noqa: BLE001
        return {"up": False}


def all_runs() -> list[dict]:
    if not RUNS.exists():
        return []
    runs = [run_state(d) for d in sorted(RUNS.iterdir(), reverse=True) if d.is_dir() and RUN_ID.match(d.name)]
    for r in runs:
        for k in ("attempts", "reviews", "tasks", "profile", "reports"):
            r.pop(k, None)
    return runs


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the terminal quiet
        pass

    def send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def json(self, data, code: int = 200) -> None:
        self.send(code, json.dumps(data).encode(), "application/json")

    def do_GET(self):  # noqa: N802
        parts = [p for p in self.path.split("?")[0].split("/") if p]
        if not parts:
            return self.send(200, PAGE.replace("__GC_URL__", f"{GC_URL}/city/{CITY_NAME}").encode(), "text/html; charset=utf-8")
        if parts == ["api", "overview"]:
            runs = all_runs()
            counts = {s: sum(1 for r in runs if r["status"] == s) for s in ("running", "prepared", "complete", "partial", "halted")}
            return self.json({"city": city_health(), "counts": counts, "runs": runs})
        if len(parts) >= 3 and parts[:2] == ["api", "runs"] and RUN_ID.match(parts[2]):
            run_dir = RUNS / parts[2]
            if not run_dir.is_dir():
                return self.json({"error": "no such run"}, 404)
            if len(parts) == 3:
                state = run_state(run_dir)
                cfg = load_json(run_dir / "work" / ".factory" / "run.json", {}) or {}
                state["commits"] = git_log(run_dir / "work", cfg.get("base_commit"))
                return self.json(state)
            if len(parts) == 5 and parts[3] == "reports" and REPORT.match(parts[4]):
                path = run_dir / "work" / ".factory" / "reports" / parts[4]
                if parts[4] == "FACTORY_REPORT.md":
                    path = run_dir / "work" / "FACTORY_REPORT.md"
                if path.is_file():
                    return self.send(200, path.read_bytes(), "text/plain; charset=utf-8")
        return self.json({"error": "not found"}, 404)


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Software factory</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2430;--muted:#6b7380;--line:#e3e6eb;--accent:#2f6fde;
--ok:#1f8a4c;--ok-bg:#e6f4ec;--bad:#c23b33;--bad-bg:#fbe9e7;--run:#2f6fde;--run-bg:#e8f0fd;--warn:#a86a00;--warn-bg:#fdf3e0}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink)}
header{display:flex;align-items:center;gap:16px;padding:14px 24px;background:var(--card);border-bottom:1px solid var(--line)}
header h1{font-size:18px;margin:0;font-weight:650}header .sp{flex:1}a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.pill{display:inline-flex;align-items:center;gap:6px;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor}
.s-running,.s-active{color:var(--run);background:var(--run-bg)}.s-complete,.s-done,.s-pass{color:var(--ok);background:var(--ok-bg)}
.s-partial,.s-failed,.s-fail,.s-halted{color:var(--bad);background:var(--bad-bg)}.s-prepared,.s-warn{color:var(--warn);background:var(--warn-bg)}
.s-pending,.s-skipped,.s-skip{color:var(--muted);background:#eef0f3}
main{padding:20px 24px;display:grid;gap:20px;max-width:1400px;margin:0 auto}
.tiles{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.tile .n{font-size:28px;font-weight:650}.tile .l{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px}
.card h2{font-size:15px;margin:0 0 12px}.card h3{font-size:13px;margin:18px 0 8px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:600}tr.row{cursor:pointer}tr.row:hover{background:#f2f5fa}tr.sel{background:#eaf1fd}
.bar{height:6px;background:#eef0f3;border-radius:3px;overflow:hidden;min-width:80px}.bar>i{display:block;height:100%;background:var(--accent)}
.req{max-width:520px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.muted{color:var(--muted)}.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.stages{display:flex;gap:0;margin:4px 0 6px;overflow-x:auto}
.stage{flex:1;min-width:130px;padding:10px 12px;border:1px solid var(--line);border-right:none;background:#fafbfc}
.stage:first-child{border-radius:8px 0 0 8px}.stage:last-child{border-right:1px solid var(--line);border-radius:0 8px 8px 0}
.stage .t{font-weight:600;font-size:13px;margin:6px 0 2px}.stage .d{font-size:12px;color:var(--muted)}
.stage.active{background:var(--run-bg)}.stage.done{background:#f3faf6}.stage.failed{background:var(--bad-bg)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px}
.cell{display:inline-block;min-width:44px;text-align:center}
ul.tasks{margin:0;padding-left:20px}ul.tasks li{margin:4px 0}
pre{background:#0f1720;color:#e6edf3;padding:14px;border-radius:8px;overflow:auto;max-height:480px;font-size:12px;white-space:pre-wrap}
.reports a{margin-right:12px}.empty{color:var(--muted);padding:20px 0;text-align:center}
@media(max-width:900px){.tiles{grid-template-columns:repeat(2,1fr)}.grid2{grid-template-columns:1fr}}
</style></head><body>
<header><h1>Software factory</h1><span id="city" class="pill s-pending"><span class="dot"></span>Gas City: checking</span>
<span class="sp"></span><span class="muted" id="updated"></span><a href="__GC_URL__" target="_blank" rel="noopener">Gas City dashboard ↗</a></header>
<main>
<section class="tiles" id="tiles"></section>
<section class="card"><h2>Runs</h2><table><thead><tr><th>Run</th><th>Status</th><th>Type</th><th>Request</th><th>Current stage</th><th>Progress</th><th>Started</th></tr></thead>
<tbody id="runs"></tbody></table><div id="noruns" class="empty" hidden>No runs yet. Start one with <span class="mono">bin/factory run PATH "request"</span>.</div></section>
<section class="card" id="detail" hidden></section>
</main>
<script>
const $=s=>document.querySelector(s);
function el(tag,attrs={},...kids){const e=document.createElement(tag);for(const[k,v]of Object.entries(attrs)){if(k==='class')e.className=v;else if(k==='text')e.textContent=v;else if(k.startsWith('on'))e.addEventListener(k.slice(2),v);else e.setAttribute(k,v)}for(const c of kids)if(c!=null)e.append(c);return e}
function pill(state,label){return el('span',{class:'pill s-'+state},el('span',{class:'dot'}),label||state)}
let selected=location.hash.slice(1)||null;
const TILES=[['running','Running'],['prepared','Prepared'],['complete','Complete'],['partial','Partial'],['halted','Halted']];
async function overview(){
  const r=await fetch('/api/overview');const d=await r.json();
  const c=d.city;const city=$('#city');city.replaceWith(Object.assign(c.up?pill(c.suspended?'warn':'done',`Gas City ${c.version}: ${c.agents_running}/${c.agents_total} agents running · ${c.rigs} rigs`):pill('failed','Gas City: not reachable'),{id:'city'}));
  $('#tiles').replaceChildren(...TILES.map(([k,l])=>el('div',{class:'tile'},el('div',{class:'n',text:d.counts[k]||0}),el('div',{class:'l',text:l}))));
  $('#noruns').hidden=d.runs.length>0;
  $('#runs').replaceChildren(...d.runs.map(run=>{const tr=el('tr',{class:'row'+(run.run_id===selected?' sel':''),onclick:()=>{selected=run.run_id;location.hash=selected;refresh()}},
    el('td',{class:'mono',text:run.run_id}),el('td',{},pill(run.status)),el('td',{text:run.request_type||''}),
    el('td',{class:'req',title:run.request,text:run.request.split('\n')[0]}),el('td',{text:run.current_stage||'—'}),
    el('td',{},el('div',{class:'bar'},el('i',{style:`width:${run.progress}%`}))),el('td',{class:'muted',text:(run.started_at||'').replace('T',' ')}));return tr}));
  if(!selected&&d.runs.length){selected=d.runs[0].run_id}
  $('#updated').textContent='Updated '+new Date().toLocaleTimeString();
}
async function detail(){
  const box=$('#detail');if(!selected){box.hidden=true;return}
  const r=await fetch('/api/runs/'+selected);if(!r.ok){box.hidden=true;return}const d=await r.json();box.hidden=false;
  const head=el('div',{style:'display:flex;gap:12px;align-items:center;flex-wrap:wrap'},el('h2',{style:'margin:0',text:d.run_id}),pill(d.status),
    el('span',{class:'muted',text:`${d.request_type} · branch `}),el('span',{class:'mono',text:d.branch||''}));
  const req=el('p',{text:d.request});
  const stages=el('div',{class:'stages'},...d.stages.map(s=>el('div',{class:'stage '+s.state},pill(s.state),el('div',{class:'t',text:s.label}),el('div',{class:'d',text:s.detail||''}))));
  const tasks=d.tasks.length?el('ul',{class:'tasks'},...d.tasks.map(t=>el('li',{},t.owner?el('b',{text:t.owner+': '}):null,t.text))):el('div',{class:'muted',text:'No plan yet.'});
  const gateNames=[...new Map(d.attempts.flatMap(a=>a.gates).map(g=>[g.id,g.name])).entries()];
  const attempts=d.attempts.length?el('table',{},el('thead',{},el('tr',{},el('th',{text:'Attempt'}),...gateNames.map(([id,n])=>el('th',{text:`${id} ${n}`})),el('th',{text:'Result'}))),
    el('tbody',{},...d.attempts.map(a=>el('tr',{},el('td',{text:a.attempt}),...gateNames.map(([id])=>{const g=a.gates.find(x=>x.id===id);return el('td',{title:g?g.summary:''},g?el('span',{class:'cell'},pill(g.status)):'—')}),el('td',{},pill(a.passed?'pass':'fail')))))):el('div',{class:'muted',text:'No gate runs yet.'});
  const reviews=d.reviews.length?el('ol',{},...d.reviews.map(v=>el('li',{},pill(v.verdict==='approve'?'pass':'fail',v.verdict),v.findings.length?el('ul',{},...v.findings.map(f=>el('li',{text:f}))):null))):el('div',{class:'muted',text:'No reviews yet.'});
  const prof=d.profile?el('table',{},el('tbody',{},...Object.entries(d.profile.commands).map(([k,c])=>el('tr',{},el('td',{text:k}),el('td',{class:'mono',text:c.cmd}),el('td',{},pill(c.proven===true?'pass':c.proven===false?'fail':'skip',c.proven===true?'proven':c.proven===false?'baseline failure':'not run')))))):el('div',{class:'muted',text:'Not profiled.'});
  const viewer=el('pre',{hidden:''});
  const reps=[...d.reports];if(d.stages.find(s=>s.key==='finalize').state==='done')reps.unshift('FACTORY_REPORT.md');
  const reports=el('div',{class:'reports'},...reps.map(n=>el('a',{href:'#'+selected,onclick:async e=>{e.preventDefault();const t=await (await fetch(`/api/runs/${selected}/reports/${n}`)).text();viewer.textContent=t;viewer.hidden=false}},n)));
  const commits=d.commits.length?el('div',{class:'mono'},...d.commits.map(c=>el('div',{text:c}))):el('div',{class:'muted',text:'No commits on the run branch yet.'});
  box.replaceChildren(head,req,el('h3',{text:'Pipeline'}),stages,el('div',{class:'grid2'},el('div',{},el('h3',{text:'Tasks (from the plan)'}),tasks),el('div',{},el('h3',{text:'Reviews'}),reviews)),
    el('h3',{text:'Gate attempts'}),attempts,el('div',{class:'grid2'},el('div',{},el('h3',{text:'Stack profile'}),prof),el('div',{},el('h3',{text:'Commits on run branch'}),commits)),
    el('h3',{text:'Reports'}),reports,viewer);
}
async function refresh(){try{await overview();await detail()}catch(e){$('#updated').textContent='Dashboard API unreachable'}}
refresh();setInterval(()=>{if($('#detail pre:not([hidden])'))overview();else refresh()},5000);
</script></body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8380)
    port = ap.parse_args().port
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Factory dashboard: http://127.0.0.1:{port}/  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
