"""Run a freshly built binary on a QNX 8.0 target and explain what goes wrong.

The target is reached over plain ssh/scp, which is what a ``mkqnximage``
QEMU image (``--ssh-ident``) or a Raspberry Pi running QNX 8.0 offers:

    1. scp the binary to the target
    2. run it for a few seconds (it may be a daemon), capture its output and exit status
    3. read ``slog2info`` and keep the entries written by that process
    4. explain both with the runtime rules in :mod:`rules`

Nothing here needs the QNX SDP on the host, so it also works from a laptop
that only has an ssh route to the target.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
from dataclasses import asdict, dataclass, field

from . import rules
from .parse import SlogEntry, parse_slog

EXIT_MARK = "__QBD_EXIT="

# QEMU images are rebuilt often and get a new host key each time.
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10"]


@dataclass
class TargetRun:
    target: str
    binary: str
    remote_path: str
    ok: bool = False
    stage: str = "copy"  # copy | run | slog | done
    exit_status: int | None = None
    signal: str | None = None
    still_running: bool = False
    output: str = ""
    slog: list[SlogEntry] = field(default_factory=list)
    findings: list[rules.Finding] = field(default_factory=list)
    unexplained: list[SlogEntry] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["slog"] = [e.to_dict() for e in self.slog]
        d["findings"] = [f.to_dict() for f in self.findings]
        d["unexplained"] = [e.to_dict() for e in self.unexplained]
        return d


class Target:
    """An ssh-reachable QNX target, e.g. ``root@192.168.122.10``."""

    def __init__(self, dest: str, port: int = 22, identity: str | None = None, ssh: str = "ssh", scp: str = "scp", timeout: int = 60):
        self.dest, self.port, self.identity, self.timeout = dest, port, identity, timeout
        self.ssh, self.scp = ssh, scp

    def _opts(self, port_flag: str) -> list[str]:
        o = list(SSH_OPTS) + [port_flag, str(self.port)]
        if self.identity:
            o += ["-i", self.identity]
        return o

    def _call(self, cmd: list[str]) -> tuple[int, str]:
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=self.timeout)
            return p.returncode, p.stdout
        except FileNotFoundError:
            return 127, f"{cmd[0]}: command not found\n"
        except subprocess.TimeoutExpired:
            return 124, f"[qbd] {cmd[0]} timed out after {self.timeout}s\n"

    def copy(self, local: str, remote: str) -> tuple[int, str]:
        return self._call([self.scp, *self._opts("-P"), local, f"{self.dest}:{remote}"])

    def sh(self, script: str) -> tuple[int, str]:
        return self._call([self.ssh, *self._opts("-p"), self.dest, script])


def run_script(remote: str, args: list[str], seconds: int) -> str:
    """Shell for the QNX target (its /bin/sh is ksh): run, wait, stop a daemon, report the status."""
    cmd = " ".join(shlex.quote(a) for a in [remote, *args])
    return (
        f"chmod +x {shlex.quote(remote)}; "
        f"{cmd} 2>&1 & p=$!; "
        f"i=0; while [ $i -lt {int(seconds)} ] && kill -0 $p 2>/dev/null; do sleep 1; i=$((i+1)); done; "
        f"if kill -0 $p 2>/dev/null; then kill $p; wait $p; echo; echo {EXIT_MARK}running; "
        f"else wait $p; s=$?; echo; echo {EXIT_MARK}$s; fi"
    )


def _decode_status(text: str) -> tuple[str, int | None, bool]:
    out, status, running = [], None, False
    for line in text.splitlines():
        if line.startswith(EXIT_MARK):
            v = line[len(EXIT_MARK):].strip()
            running = v == "running"
            status = None if running else int(v) if v.isdigit() else None
            if running and out and out[-1] == "":
                out.pop()
            if running and out and out[-1].strip() == "Terminated":  # the shell's note about our own kill
                out.pop()
        else:
            out.append(line)
    return "\n".join(out).rstrip() + ("\n" if out else ""), status, running


def _signal_name(status: int | None) -> str | None:
    # QNX's ksh reports "killed by signal N" as 128+N
    if status is None or status <= 128:
        return None
    try:
        return signal.Signals(status - 128).name
    except ValueError:
        return None


def _output_entries(output: str, name: str) -> list[SlogEntry]:
    """Treat stderr-ish program output as error-level log lines so the runtime rules see it too."""
    return [SlogEntry("", name, 0, name, 2, ln.strip()) for ln in output.splitlines() if ln.strip()]


def run_on_target(
    target: Target, binary: str, args: list[str] | None = None, seconds: int = 5, remote_dir: str = "/tmp"
) -> TargetRun:
    name = os.path.basename(binary)
    remote = f"{remote_dir.rstrip('/')}/{name}"
    res = TargetRun(target=target.dest, binary=binary, remote_path=remote)
    if not os.path.isfile(binary):
        res.error = f"{binary}: no such file (build it first)"
        return res

    code, out = target.copy(binary, remote)
    if code != 0:
        res.error = "copy to target failed:\n" + out
        return res

    res.stage = "run"
    code, out = target.sh(run_script(remote, args or [], seconds))
    if EXIT_MARK not in out:
        res.error = f"could not run on target (ssh exit {code}):\n" + out
        res.output = out
        return res
    res.output, res.exit_status, res.still_running = _decode_status(out)
    res.signal = _signal_name(res.exit_status)

    res.stage = "slog"
    code, log = target.sh("slog2info")
    entries = parse_slog(log) if code == 0 else []
    # slog2 buffer sets are named after the process; keep what this program wrote
    res.slog = [e for e in entries if e.process == name or e.process.startswith(name[:15])]
    if code != 0:
        res.error = "slog2info failed (is slogger2 running on the target?):\n" + log

    res.findings, res.unexplained = rules.classify_slog(res.slog + _output_entries(res.output, name))
    res.unexplained = [e for e in res.unexplained if e.pid]  # plain output lines aren't "unexplained warnings"
    if res.signal:
        res.findings.append(rules.signal_finding(res.signal, name))
    res.stage = "done"
    res.ok = (res.still_running or res.exit_status == 0) and not res.findings
    return res


def to_markdown(r: TargetRun) -> str:
    lines = [f"# Target run: `{r.binary}` on `{r.target}`\n"]
    if r.error and r.stage in ("copy", "run"):
        lines += [f"**Failed at {r.stage}.**\n", "```", r.error.rstrip(), "```"]
        return "\n".join(lines) + "\n"
    if r.still_running:
        lines.append("Still running after the time limit (stopped by qbd): looks like a healthy daemon.\n")
    else:
        lines.append(f"Exit status **{r.exit_status}**" + (f" ({r.signal})" if r.signal else "") + "\n")
    if r.output.strip():
        out = r.output.strip().splitlines()
        lines += ["## Output", "```", *out[-30:], "```", ""]
    lines.append(f"## Diagnosis: {len(r.findings)} known issue(s), {len(r.slog)} slog2 entries from this process\n")
    for f in r.findings:
        lines += [f"### {f.title}", f.explanation, "", f"**Fix:** {f.suggestion}", ""]
        lines += [f"- {d.message}" for d in f.diagnostics[:5]]
        lines.append("")
    if r.unexplained:
        lines.append("### Other slog2 warnings")
        lines += [f"- [{e.severity}] {e.message}" for e in r.unexplained[:20]]
    if r.error:
        lines += ["", f"> {r.error.strip()}"]
    if r.ok:
        lines.append("Runs cleanly on QNX.")
    return "\n".join(lines).rstrip() + "\n"
