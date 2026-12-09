"""FastAPI web UI and JSON API for QNX Build Doctor.

    POST /api/analyze  {"log": "...", "kind": "build" | "slog"}
    POST /api/target   {"dest": "root@IP", "binary": "path/on/host", "seconds": 5}
    GET  /api/env
    GET  /             paste-a-log page
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from . import report, rules, runner
from .agent import diagnose
from .parse import parse_slog

app = FastAPI(title="QNX Build Doctor", version="0.1.0")


class TargetIn(BaseModel):
    dest: str
    binary: str
    args: list[str] = []
    seconds: int = 5
    port: int = 22


class AnalyzeIn(BaseModel):
    log: str
    kind: str = "build"


@app.get("/api/env")
def env() -> dict:
    return runner.env_report()


@app.post("/api/analyze")
def analyze(body: AnalyzeIn) -> dict:
    if body.kind == "slog":
        findings, rest = rules.classify_slog(parse_slog(body.log))
        return {"findings": [f.to_dict() for f in findings], "unexplained": [e.to_dict() for e in rest]}
    state = diagnose(log=body.log)
    out = report.to_json(state)
    out["markdown"] = report.to_markdown(state)
    return out


@app.post("/api/target")
def target_run(body: TargetIn) -> dict:
    from .target import Target, run_on_target, to_markdown

    if body.dest.startswith("-"):
        return {"ok": False, "stage": "copy", "error": "invalid ssh destination", "findings": []}
    res = run_on_target(Target(body.dest, body.port), body.binary, body.args, max(1, min(body.seconds, 60)))
    out = res.to_dict()
    out["markdown"] = to_markdown(res)
    return out


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QNX Build Doctor</title>
<style>
:root{--bg:#0f1115;--panel:#171a21;--line:#262b36;--fg:#e6e8ee;--mut:#9aa3b2;--acc:#4fb3ff;--bad:#ff6b6b;--ok:#4ade80}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg)}
header{padding:20px 28px;border-bottom:1px solid var(--line)}h1{margin:0;font-size:20px}header p{margin:4px 0 0;color:var(--mut)}
main{display:grid;grid-template-columns:1fr 1fr;gap:20px;padding:20px 28px}@media(max-width:900px){main{grid-template-columns:1fr}}
textarea{width:100%;height:60vh;background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:12px;font:13px/1.4 ui-monospace,monospace}
.row{display:flex;gap:8px;margin-top:10px;align-items:center}button,select{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:8px 14px;font:inherit;cursor:pointer}
input{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:8px 10px;font:13px ui-monospace,monospace;flex:1}
button.primary{background:var(--acc);color:#001;border-color:var(--acc);font-weight:600}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin-bottom:12px}
.card h3{margin:0 0 6px;font-size:16px}.where{color:var(--mut);font:12px ui-monospace,monospace}.fix{border-left:3px solid var(--ok);padding-left:10px;margin-top:8px}
.tag{font-size:11px;padding:2px 6px;border-radius:4px;background:#2a3140;color:var(--mut);margin-left:6px}.sum{color:var(--mut);margin-bottom:12px}
</style></head><body>
<header><h1>QNX Build Doctor</h1><p>Paste qcc / make output or slog2info from a QNX 8.0 target, or run a binary on the target. Get the cause and the fix.</p></header>
<main><section><textarea id="log" placeholder="Paste build output here"></textarea>
<div class="row" id="trow" style="display:none"><input id="dest" placeholder="root@192.168.122.10"><input id="bin" placeholder="examples/broken-sensor/sensor"><input id="secs" type="number" value="5" min="1" max="60" style="width:70px"></div>
<div class="row"><select id="kind" onchange="mode()"><option value="build">Build log</option><option value="slog">slog2info</option><option value="target">Run on target</option></select>
<button class="primary" onclick="go()">Diagnose</button><button onclick="sample()">Load example</button></div></section>
<section id="out"><p class="sum">Results appear here.</p></section></main>
<script>
const SAMPLE=`qcc -Vgcc_ntox86_64 -O2 -Wall -o sensor sensor.c -lrt -lpthread
sensor.c:12:10: fatal error: sys/sysinfo.h: No such file or directory
   12 | #include <sys/sysinfo.h>
      |          ^~~~~~~~~~~~~~~
compilation terminated.
sensor.c:27:5: warning: implicit declaration of function 'ThreadCtl' [-Wimplicit-function-declaration]
ld: cannot find -lrt: No such file or directory
ld: sensor.o: in function \\`main':
sensor.c:(.text+0x5c): undefined reference to \\`socket'
make: *** [Makefile:7: sensor] Error 1`;
function sample(){log.value=SAMPLE;kind.value='build'}
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
function mode(){const t=kind.value==='target';trow.style.display=t?'flex':'none';log.placeholder=t?'Program output from the target appears here':'Paste build output here'}
async function go(){out.innerHTML='<p class="sum">Diagnosing…</p>';const t=kind.value==='target';
 const r=t?await fetch('/api/target',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dest:dest.value,binary:bin.value,seconds:+secs.value||5})})
  :await fetch('/api/analyze',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({log:log.value,kind:kind.value})});
 const j=await r.json();let h='';
 if(t){log.value=j.output||j.error||'';
  if(j.error&&(j.stage==='copy'||j.stage==='run')){out.innerHTML=`<div class="card"><h3>Failed at ${esc(j.stage)}</h3><p>${esc(j.error)}</p></div>`;return}
  h+=`<p class="sum">${j.still_running?'Still running after the time limit: healthy daemon.':'Exit status '+esc(j.exit_status)+(j.signal?' ('+esc(j.signal)+')':'')} · ${j.slog.length} slog2 entries · ${j.ok?'<span style="color:var(--ok)">runs cleanly on QNX</span>':j.findings.length+' issue(s)'}</p>`}
 if(j.errors!==undefined)h+=`<p class="sum">${j.errors} error(s), ${j.warnings} warning(s), ${j.findings.length} diagnosis(es)</p>`;
 for(const f of j.findings){h+=`<div class="card"><h3>${esc(f.title)}${f.source==='llm'?`<span class="tag">AI · ${esc(f.confidence)}</span>`:'<span class="tag">QNX rule</span>'}</h3>`+
  (f.where&&f.where.length?`<div class="where">${f.where.map(esc).join(' · ')}</div>`:'')+`<p>${esc(f.explanation)}</p><div class="fix">${esc(f.suggestion)}</div></div>`}
 for(const d of (j.unclassified||[]))h+=`<div class="card"><h3>Not yet explained</h3><div class="where">${esc(d.file||'')}${d.line?':'+d.line:''}</div><p>${esc(d.message)}</p></div>`;
 for(const e of (j.unexplained||[]))h+=`<div class="card"><div class="where">${esc(e.process)}.${e.pid} · ${esc(e.severity)}</div><p>${esc(e.message)}</p></div>`;
 out.innerHTML=h||'<p class="sum">No problems found.</p>'}
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PAGE
