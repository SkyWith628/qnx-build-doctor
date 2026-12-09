"""LangGraph agent: build -> parse -> classify -> (LLM triage) -> fix -> rebuild ... -> report.

    START -> build -> parse -> classify -> triage -> decide --fix--> apply_fixes -> build
                                                         \\--done--> report -> END

* ``build`` runs the user's build command (skipped when a log is given).
* ``classify`` applies the deterministic QNX rules in rules.py.
* ``triage`` sends only the errors no rule explains to Claude, together with
  the surrounding source lines, and asks for a QNX-aware explanation. Without
  ANTHROPIC_API_KEY it is a no-op and those errors are listed as unclassified.
* ``apply_fixes`` applies rule fixes (never LLM output) and loops back to
  ``build`` until the build passes, nothing more can be fixed, or the round
  limit is hit.
"""

from __future__ import annotations

import json
import os
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from . import fixer, rules, runner
from .parse import Diagnostic, parse_build_log

MODEL = os.environ.get("QBD_MODEL", "claude-sonnet-5-5")

SYSTEM = """You are QNX Build Doctor, an expert in porting C/C++ code to QNX Neutrino 8.0 (SDP 8.0).
Facts you can rely on: qcc wraps GCC; targets are -Vgcc_ntox86_64 and -Vgcc_ntoaarch64le (64-bit only);
sockets need -lsocket; pthreads, librt and libdl functions are in libc; Neutrino kernel calls are in
<sys/neutrino.h>; system info is in _syspage_ptr (<sys/syspage.h>); hardware access needs the
PROCMGR_AID_IO ability. Explain each build error briefly and concretely for a developer coming from Linux.
If you are not sure an API exists on QNX 8.0, say so instead of guessing."""


class State(TypedDict, total=False):
    cmd: list[str]
    cwd: str
    log: str
    exit_code: int | None
    fix: bool
    max_rounds: int
    round: int
    diagnostics: list[Diagnostic]
    findings: list[rules.Finding]
    unclassified: list[Diagnostic]
    changes: list[fixer.Change]
    history: list[dict]
    llm_used: bool


def _llm():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic

        return anthropic.Anthropic()
    except ImportError:
        return None


def _source_excerpt(cwd: str, d: Diagnostic, radius: int = 3) -> str:
    if not d.file or not d.line:
        return ""
    path = os.path.join(cwd or ".", d.file)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return ""
    lo, hi = max(0, d.line - 1 - radius), min(len(lines), d.line + radius)
    return "".join(f"{i + 1:5}| {lines[i]}" for i in range(lo, hi))


def build_graph(client=None):
    client = client if client is not None else _llm()

    def build(state: State) -> State:
        if not state.get("cmd"):
            return {"exit_code": state.get("exit_code")}
        code, out = runner.run(state["cmd"], state.get("cwd") or ".")
        return {"log": out, "exit_code": code, "round": state.get("round", 0) + 1}

    def parse(state: State) -> State:
        return {"diagnostics": parse_build_log(state.get("log", ""))}

    def classify(state: State) -> State:
        findings, unclassified = rules.classify(state["diagnostics"])
        return {"findings": findings, "unclassified": unclassified}

    def triage(state: State) -> State:
        todo = state.get("unclassified") or []
        if not todo or client is None:
            return {}
        items = []
        for i, d in enumerate(todo[:12]):
            items.append(
                f"[{i}] {d.where} {d.severity}: {d.message}\n{_source_excerpt(state.get('cwd', '.'), d)}"
            )
        prompt = (
            "These QNX 8.0 build errors were not matched by any known rule. For each, reply with a JSON "
            'array of objects: {"index": int, "title": str, "explanation": str, "suggestion": str, '
            '"confidence": "medium"|"low"}. JSON only.\n\n' + "\n".join(items)
        )
        msg = client.messages.create(
            model=MODEL, max_tokens=1500, system=SYSTEM, messages=[{"role": "user", "content": prompt}]
        )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        try:
            data = json.loads(text[text.find("[") : text.rfind("]") + 1])
        except ValueError:
            return {"llm_used": True}
        found = list(state["findings"])
        left = list(todo)
        for item in data if isinstance(data, list) else []:
            try:
                d = todo[int(item["index"])]
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            found.append(
                rules.Finding(
                    "llm",
                    str(item.get("title", "Build error")),
                    str(item.get("explanation", "")),
                    str(item.get("suggestion", "")),
                    [d],
                    confidence=item.get("confidence", "low") if item.get("confidence") in ("medium", "low") else "low",
                    source="llm",
                )
            )
            if d in left:
                left.remove(d)
        return {"findings": found, "unclassified": left, "llm_used": True}

    def decide(state: State) -> str:
        if not state.get("fix") or not state.get("cmd"):
            return "done"
        if state.get("exit_code") == 0:
            return "done"
        if state.get("round", 0) >= state.get("max_rounds", 3):
            return "done"
        applicable = [fx for f in state["findings"] for fx in f.fixes if fx.action != "source_env"]
        return "fix" if applicable else "done"

    def apply_fixes(state: State) -> State:
        fixes = [fx for f in state["findings"] for fx in f.fixes]
        cmd, changes, diffs = fixer.apply(fixes, state["cmd"], state.get("cwd") or ".")
        history = list(state.get("history", []))
        history.append(
            {
                "round": state.get("round", 0),
                "exit_code": state.get("exit_code"),
                "errors": sum(1 for d in state["diagnostics"] if d.severity == "error"),
                "findings": [f.title for f in state["findings"]],
                "changes": [c.to_dict() for c in changes],
                "diffs": diffs,
            }
        )
        if not any(c.applied for c in changes):
            # Nothing could be applied; stop the loop by pretending we're at the limit.
            return {"history": history, "changes": changes, "max_rounds": state.get("round", 0)}
        return {"cmd": cmd, "history": history, "changes": changes}

    g = StateGraph(State)
    g.add_node("build", build)
    g.add_node("parse", parse)
    g.add_node("classify", classify)
    g.add_node("triage", triage)
    g.add_node("apply_fixes", apply_fixes)
    g.add_edge(START, "build")
    g.add_edge("build", "parse")
    g.add_edge("parse", "classify")
    g.add_edge("classify", "triage")
    g.add_conditional_edges("triage", decide, {"fix": "apply_fixes", "done": END})
    g.add_conditional_edges(
        "apply_fixes", lambda s: "done" if s.get("round", 0) >= s.get("max_rounds", 3) else "again",
        {"again": "build", "done": END},
    )
    return g.compile()


def diagnose(
    log: str | None = None,
    cmd: list[str] | None = None,
    cwd: str = ".",
    fix: bool = False,
    max_rounds: int = 3,
    client=None,
) -> State:
    """Analyze a build log, or run ``cmd`` (optionally fixing and re-running)."""
    graph = build_graph(client)
    init: State = {"cwd": cwd, "fix": fix, "max_rounds": max_rounds, "round": 0, "history": []}
    if cmd:
        init["cmd"] = cmd
    else:
        init["log"] = log or ""
        init["exit_code"] = None
    return graph.invoke(init, {"recursion_limit": 10 + 6 * max_rounds})
