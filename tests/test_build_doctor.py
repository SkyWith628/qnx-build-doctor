import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from qnx_build_doctor import report, rules
from qnx_build_doctor.agent import diagnose
from qnx_build_doctor.cli import main
from qnx_build_doctor.parse import parse_build_log, parse_slog

HERE = Path(__file__).parent
FIX = HERE / "fixtures"


def test_parse_gcc_and_ld_lines():
    diags = parse_build_log((FIX / "sensor_build.log").read_text())
    msgs = [d.message for d in diags]
    assert "cannot find -lrt" in msgs
    assert "undefined reference to 'socket'" in msgs
    hdr = next(d for d in diags if d.symbol == "sys/sysinfo.h")
    assert (hdr.file, hdr.line, hdr.col, hdr.severity) == ("sensor.c", 12, 10, "error")
    # GCC notes and source excerpts attach to the previous diagnostic
    tctl = next(d for d in diags if d.symbol == "_NTO_TCTL_IO")
    assert any("note:" in c for c in tctl.context)
    # driver "ld error 1" noise and collect2 aren't reported as separate problems
    assert not any("ld error" in m for m in msgs)


def test_rules_cover_known_qnx_porting_issues():
    findings, unclassified = rules.classify(parse_build_log((FIX / "sensor_build.log").read_text()))
    ids = {f.rule for f in findings}
    assert {"qnx-linux-header", "qnx-linux-api", "qnx-missing-include", "qnx-no-librt", "qnx-no-libpthread", "qnx-libm", "qnx-libsocket"} <= ids
    inc = next(f for f in findings if f.rule == "qnx-missing-include")
    assert len(inc.diagnostics) == 2 and inc.fixes[0].value == "sys/neutrino.h"
    sock = next(f for f in findings if f.rule == "qnx-libsocket")
    assert len(sock.diagnostics) == 2 and len(sock.fixes) == 1  # socket + sendto merged
    # the unrelated struct error is left for the AI / the developer
    assert [d.message for d in unclassified] == ["'struct sensor_cfg' has no member named 'rate_hz'"]


REAL = FIX / "real"


@pytest.mark.parametrize(
    "log, rule, fix",
    [
        ("1-linux-header.log", "qnx-linux-header", None),
        ("2-neutrino-call.log", "qnx-missing-include", "sys/neutrino.h"),
        ("3-librt-libpthread.log", "qnx-no-librt", "rt"),
        ("4-libsocket.log", "qnx-libsocket", "socket"),
    ],
)
def test_rules_on_real_sdp8_logs(log, rule, fix):
    """Logs captured from QNX SDP 8.0 (qcc 12.2.0) building examples/broken-sensor, one per stage."""
    findings, unclassified = rules.classify(parse_build_log((REAL / log).read_text()))
    assert unclassified == []
    hit = next(f for f in findings if f.rule == rule)
    if fix:
        assert any(fix in str(fx.value) for fx in hit.fixes)


def test_real_link_errors_use_sdp8_linker_name():
    diags = parse_build_log((REAL / "4-libsocket.log").read_text())
    undef = [d.message for d in diags if d.message.startswith("undefined reference")]
    assert undef == ["undefined reference to 'socket'", "undefined reference to 'sendto'"]


def test_env_and_variant_rules():
    findings, _ = rules.classify(parse_build_log("bash: qcc: command not found\ncc: unknown target variant: gcc_ntox86\n"))
    assert {f.rule for f in findings} == {"qnx-env", "qnx-variant"}
    findings, _ = rules.classify(parse_build_log("gcc: error: unrecognized command-line option '-Vgcc_ntox86_64'\n"))
    assert [f.rule for f in findings] == ["qnx-host-compiler"]


def test_slog():
    entries = parse_slog((FIX / "slog.txt").read_text())
    assert len(entries) == 6 and entries[2].process == "sensor" and entries[2].severity == "error"
    findings, rest = rules.classify_slog(entries)
    assert {f.rule for f in findings} == {"qnx-ability", "qnx-oom"}
    assert [e.message for e in rest] == ["sample queue 80% full"]


def test_llm_triage_only_gets_unclassified(monkeypatch):
    calls = []

    class Msg:
        content = [type("B", (), {"type": "text", "text": '[{"index":0,"title":"Struct field renamed","explanation":"x","suggestion":"y","confidence":"medium"}]'})()]

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                calls.append(kw)
                return Msg()

    state = diagnose(log=(FIX / "sensor_build.log").read_text(), client=Client())
    assert len(calls) == 1 and "rate_hz" in calls[0]["messages"][0]["content"]
    assert "socket" not in calls[0]["messages"][0]["content"]  # rule-explained errors aren't sent
    assert state["unclassified"] == []
    ai = [f for f in state["findings"] if f.source == "llm"]
    assert ai[0].title == "Struct field renamed" and ai[0].confidence == "medium"


@pytest.fixture
def qnx_project(tmp_path, monkeypatch):
    """A Linux-style project plus a mock qcc on PATH."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    qcc = bindir / "qcc"
    qcc.write_text(f"#!/bin/sh\nexec {sys.executable} {HERE / 'mock_qcc.py'} \"$@\"\n")
    qcc.chmod(qcc.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "beacon.c").write_text(
        "#include <math.h>\n#include <stdio.h>\n#include <sys/socket.h>\n\n"
        "int main(void) {\n    ThreadCtl(_NTO_TCTL_IO, 0);\n"
        "    int fd = socket(2, 2, 0);\n    printf(\"%f\\n\", sqrt(2.0));\n    return fd < 0;\n}\n"
    )
    (proj / "Makefile").write_text(
        "CC = qcc\nCFLAGS = -Vgcc_ntox86_64 -O2\nLDLIBS = -lrt -lpthread\n\n"
        "beacon: beacon.c\n\t$(CC) $(CFLAGS) -o $@ $< $(LDLIBS)\n"
    )
    return proj


def test_fix_loop_reaches_clean_build(qnx_project):
    if not shutil.which("make"):
        pytest.skip("make not installed")
    state = diagnose(cmd=["make"], cwd=str(qnx_project), fix=True)  # default rounds must cover every stage
    assert state["exit_code"] == 0, report.to_markdown(state)
    assert (qnx_project / "beacon").exists()
    src = (qnx_project / "beacon.c").read_text()
    assert "#include <sys/neutrino.h>" in src
    mk = (qnx_project / "Makefile").read_text()
    assert "-lrt" not in mk and "-lpthread" not in mk and "-lsocket" in mk and "-lm" in mk
    assert (qnx_project / "Makefile.qbd.bak").exists()
    md = report.to_markdown(state)
    assert "PASS" in md and "```diff" in md


def test_fix_loop_on_direct_qcc_command(qnx_project):
    cmd = ["qcc", "-Vgcc_ntox86", "-o", "beacon", "beacon.c", "-lrt"]
    state = diagnose(cmd=cmd, cwd=str(qnx_project), fix=True, max_rounds=5)
    assert state["exit_code"] == 0, report.to_markdown(state)
    assert "-Vgcc_ntox86_64" in state["cmd"] and "-lrt" not in state["cmd"] and "-lsocket" in state["cmd"]


def test_without_fix_nothing_changes(qnx_project):
    before = (qnx_project / "Makefile").read_text()
    state = diagnose(cmd=["qcc", "-o", "b", "beacon.c"], cwd=str(qnx_project))
    assert state["exit_code"] != 0 and state["round"] == 1
    assert (qnx_project / "Makefile").read_text() == before


def test_cli_analyze_json(capsys):
    code = main(["analyze", str(FIX / "sensor_build.log"), "--json"])
    out = capsys.readouterr().out
    assert code == 1 and '"qnx-libsocket"' in out


def test_server_roundtrip():
    from fastapi.testclient import TestClient

    from qnx_build_doctor.server import app

    c = TestClient(app)
    assert "QNX Build Doctor" in c.get("/").text
    j = c.post("/api/analyze", json={"log": (FIX / "sensor_build.log").read_text()}).json()
    assert any(f["rule"] == "qnx-libsocket" for f in j["findings"]) and "markdown" in j
    j = c.post("/api/analyze", json={"log": (FIX / "slog.txt").read_text(), "kind": "slog"}).json()
    assert {f["rule"] for f in j["findings"]} == {"qnx-ability", "qnx-oom"}


# ---- target runs (ssh/scp mocked) -----------------------------------------


@pytest.fixture
def qnx_target(tmp_path, monkeypatch):
    from qnx_build_doctor.target import Target

    root = tmp_path / "target"
    root.mkdir()
    monkeypatch.setenv("QBD_MOCK_ROOT", str(root))
    bins = tmp_path / "bin"
    bins.mkdir()
    for tool in ("ssh", "scp"):
        w = bins / tool
        w.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "mock_target.py"}" {tool} "$@"\n')
        w.chmod(w.stat().st_mode | stat.S_IEXEC)
    binary = tmp_path / "sensor"
    binary.write_bytes(b"\x7fELF")

    def make(scenario):
        monkeypatch.setenv("QBD_MOCK_SCENARIO", scenario)
        return Target("root@10.0.2.15", ssh=str(bins / "ssh"), scp=str(bins / "scp")), str(binary), root

    return make


def test_target_daemon_runs_cleanly(qnx_target):
    from qnx_build_doctor.target import run_on_target, to_markdown

    t, binary, root = qnx_target("daemon")
    r = run_on_target(t, binary, seconds=1)
    assert (root / "sensor").exists()  # copied to /tmp on the target
    assert r.ok and r.still_running and r.exit_status is None
    assert '"free_mb":412' in r.output and "__QBD_EXIT" not in r.output
    assert r.slog == []  # telem's ENOMEM belongs to another process
    assert "healthy daemon" in to_markdown(r)


def test_target_explains_crash_missing_lib_and_eperm(qnx_target):
    from qnx_build_doctor.target import run_on_target

    r = run_on_target(*qnx_target("crash")[:2])
    assert r.exit_status == 139 and r.signal == "SIGSEGV" and not r.ok
    assert [f.rule for f in r.findings] == ["qnx-signal"] and "dumper" in r.findings[0].suggestion

    r = run_on_target(*qnx_target("nolib")[:2])
    assert [f.rule for f in r.findings] == ["qnx-missing-so"]

    r = run_on_target(*qnx_target("eperm")[:2])
    assert r.exit_status == 0 and not r.ok
    assert [f.rule for f in r.findings] == ["qnx-ability"]
    assert [e.message for e in r.unexplained] == ["falling back to polling"]


def test_target_unreachable_and_cli(qnx_target, capsys, monkeypatch):
    from qnx_build_doctor import target as tgt

    t, binary, _ = qnx_target("down")
    r = tgt.run_on_target(t, binary)
    assert r.stage == "copy" and "Connection refused" in r.error and not r.ok

    t, binary, _ = qnx_target("crash")
    monkeypatch.setattr(tgt, "Target", lambda dest, port, ident: t)
    assert main(["target", "root@10.0.2.15", binary, "--json"]) == 1
    out = capsys.readouterr().out
    assert '"signal": "SIGSEGV"' in out


def test_server_target(qnx_target, monkeypatch):
    from fastapi.testclient import TestClient

    from qnx_build_doctor import target as tgt
    from qnx_build_doctor.server import app

    t, binary, _ = qnx_target("eperm")
    monkeypatch.setattr(tgt, "Target", lambda dest, port: t)
    j = TestClient(app).post("/api/target", json={"dest": "root@10.0.2.15", "binary": binary}).json()
    assert j["exit_status"] == 0 and [f["rule"] for f in j["findings"]] == ["qnx-ability"]
    assert "procmgr_ability" in j["markdown"]
    assert TestClient(app).post("/api/target", json={"dest": "-oProxyCommand=x", "binary": binary}).json()["ok"] is False
