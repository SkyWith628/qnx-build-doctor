"""Render agent results as Markdown (terminal) or JSON (CI, web UI)."""

from __future__ import annotations

from .agent import State


def to_json(state: State) -> dict:
    return {
        "exit_code": state.get("exit_code"),
        "rounds": state.get("round", 0),
        "errors": sum(1 for d in state.get("diagnostics", []) if d.severity == "error"),
        "warnings": sum(1 for d in state.get("diagnostics", []) if d.severity == "warning"),
        "findings": [f.to_dict() for f in state.get("findings", [])],
        "unclassified": [d.to_dict() for d in state.get("unclassified", [])],
        "history": state.get("history", []),
        "llm_used": bool(state.get("llm_used")),
        "cmd": state.get("cmd"),
    }


def to_markdown(state: State) -> str:
    j = to_json(state)
    out = ["# QNX Build Doctor report", ""]
    code = j["exit_code"]
    if code is not None:
        status = "PASS" if code == 0 else f"FAIL (exit {code})"
        out.append(f"**Build:** {status} after {j['rounds']} round(s)  ")
        if j["cmd"]:
            out.append(f"**Command:** `{' '.join(j['cmd'])}`  ")
    out.append(f"**Errors:** {j['errors']} · **Warnings:** {j['warnings']}")
    out.append("")

    for h in j["history"]:
        applied = [c for c in h["changes"] if c["applied"]]
        if not applied:
            continue
        out.append(f"## Round {h['round']}: fixed {len(applied)} thing(s) ({h['errors']} errors before)")
        for c in applied:
            out.append(f"- {c['detail']}")
        out.append("")
        for diff in h.get("diffs", {}).values():
            if diff:
                out += ["```diff", diff.rstrip(), "```", ""]

    if j["findings"]:
        out.append("## Diagnosis" if code != 0 else "## Remaining notes")
        for i, f in enumerate(j["findings"], 1):
            tag = "" if f["source"] == "rule" else f" _(AI, {f['confidence']} confidence)_"
            out.append(f"### {i}. {f['title']}{tag}")
            if f["where"]:
                out.append("At: " + ", ".join(f"`{w}`" for w in dict.fromkeys(f["where"])))
            out += ["", f["explanation"], "", f"**Fix:** {f['suggestion']}", ""]
    if j["unclassified"]:
        out.append("## Not yet explained")
        for d in j["unclassified"]:
            loc = f"`{d['file']}:{d['line']}` " if d.get("file") else ""
            out.append(f"- {loc}{d['message']}")
        if not j["llm_used"]:
            out.append("")
            out.append("_Set ANTHROPIC_API_KEY to let the AI triage these._")
    if code == 0 and not j["findings"]:
        out.append("Build is clean for QNX 8.0.")
    return "\n".join(out).rstrip() + "\n"
