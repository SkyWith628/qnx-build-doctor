"""Turn raw qcc / q++ / ld / make output and slog2info logs into structured records.

qcc is a driver around GCC, so compiler diagnostics use the GCC format
(``file:line:col: severity: message``). The driver itself and the linker
add their own lines, which are handled separately.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

_GCC = re.compile(
    r"^(?P<file>[^\s:][^:]*?):(?P<line>\d+):(?:(?P<col>\d+):)?\s*"
    r"(?P<sev>fatal error|error|warning|note):\s*(?P<msg>.*)$"
)
_UNDEF = re.compile(r"undefined reference to [`'\"](?P<sym>[^'`\"]+)['`\"]")
_UNDEF_LOC = re.compile(r"^(?P<file>[^\s:]+):\(\.text[^)]*\):\s*undefined reference")
_CANNOT_FIND_LIB = re.compile(r"cannot find -l(?P<lib>[\w.+-]+)")
_DRIVER = re.compile(r"^(?P<tool>q?cc|q\+\+|gcc|g\+\+|clang|ntox86_64-\S+|ntoaarch64-\S+):\s*(?P<msg>.+)$")
_CMD_NOT_FOUND = re.compile(r"(?P<cmd>q?cc|q\+\+|mkqnximage|mkifs)\S*:?\s*(?:command )?not found", re.I)
_MAKE = re.compile(r"^make(?:\[\d+\])?: \*\*\* (?P<msg>.+)$")


@dataclass
class Diagnostic:
    """One problem found in build output."""

    kind: str  # compile | link | driver | env | make
    severity: str  # error | warning | note
    message: str
    file: str | None = None
    line: int | None = None
    col: int | None = None
    symbol: str | None = None  # undefined symbol or missing lib/header
    raw: str = ""
    context: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def where(self) -> str:
        if not self.file:
            return ""
        loc = self.file
        if self.line:
            loc += f":{self.line}"
            if self.col:
                loc += f":{self.col}"
        return loc


def parse_build_log(text: str) -> list[Diagnostic]:
    """Parse combined stdout/stderr of a QNX build into diagnostics.

    Notes are attached to the previous error/warning as context rather than
    reported on their own. Duplicate lines are dropped.
    """
    out: list[Diagnostic] = []
    seen: set[tuple] = set()
    pending_file: str | None = None  # file named in "in function" line before undefined ref

    def add(d: Diagnostic) -> None:
        key = (d.kind, d.severity, d.message, d.file, d.line, d.symbol)
        if key not in seen:
            seen.add(key)
            out.append(d)

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue

        m = _CMD_NOT_FOUND.search(line)
        if m and ("not found" in line.lower()):
            add(Diagnostic("env", "error", f"{m.group('cmd')}: command not found", symbol=m.group("cmd"), raw=line))
            continue

        if re.search(r"QNX_(HOST|TARGET)", line) and re.search(r"not set|undefined|unset|missing", line, re.I):
            add(Diagnostic("env", "error", line.strip(), raw=line))
            continue

        m = _CANNOT_FIND_LIB.search(line)
        if m:
            lib = m.group("lib")
            add(Diagnostic("link", "error", f"cannot find -l{lib}", symbol=lib, raw=line))
            continue

        m = _UNDEF.search(line)
        if m:
            loc = _UNDEF_LOC.match(line)
            add(
                Diagnostic(
                    "link",
                    "error",
                    f"undefined reference to '{m.group('sym')}'",
                    file=loc.group("file") if loc else pending_file,
                    symbol=m.group("sym"),
                    raw=line,
                )
            )
            continue
        if "in function" in line and line.endswith(":"):
            fm = re.search(r"([^\s:/]+\.(?:c|cc|cpp|cxx|o))", line)
            pending_file = fm.group(1) if fm else None
            continue

        m = _GCC.match(line)
        if m:
            sev = "error" if m.group("sev") == "fatal error" else m.group("sev")
            msg = m.group("msg").strip()
            if sev == "note" and out:
                out[-1].context.append(f"{m.group('file')}:{m.group('line')}: note: {msg}")
                continue
            sym = None
            hm = re.match(r"(?P<h>[\w./+-]+\.h\w*): No such file or directory", msg)
            if hm:
                sym = hm.group("h")
            else:
                sm = re.search(r"['‘`](?P<s>[\w:~]+)['’`]", msg)
                sym = sm.group("s") if sm else None
            add(
                Diagnostic(
                    "compile",
                    sev,
                    msg,
                    file=m.group("file"),
                    line=int(m.group("line")),
                    col=int(m.group("col")) if m.group("col") else None,
                    symbol=sym,
                    raw=line,
                )
            )
            continue

        m = _MAKE.match(line)
        if m:
            add(Diagnostic("make", "error", m.group("msg"), raw=line))
            continue

        m = _DRIVER.match(line)
        if m and not line.startswith(("collect2", "compilation terminated")):
            msg = m.group("msg")
            if re.search(r"\bld error \d+|returned \d+ exit status", msg):
                continue
            if re.search(r"error|unknown|invalid|unable|cannot|no such|not supported", msg, re.I):
                add(Diagnostic("driver", "error", msg, symbol=m.group("tool"), raw=line))
            continue

        # Source excerpts printed by GCC (" 27 |  code") belong to the last diagnostic.
        if out and re.match(r"^\s+\d*\s*\|", line):
            out[-1].context.append(line)

    return out


# ---- slog2info -------------------------------------------------------------

# slog2 severities (sys/slog2.h): SHUTDOWN=0 CRITICAL=1 ERROR=2 WARNING=3
# NOTICE=4 INFO=5 DEBUG1=6 DEBUG2=7
SLOG2_LEVELS = {0: "shutdown", 1: "critical", 2: "error", 3: "warning", 4: "notice", 5: "info", 6: "debug1", 7: "debug2"}

_SLOG = re.compile(
    r"^(?P<ts>(?:\w{3}\s+\d+\s+)?\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+"
    r"(?P<proc>[^\s]+?)\.(?P<pid>\d+)\s+"
    r"(?P<buf>\S+?)\*?\s+"
    r"(?P<sev>\d)\s+"
    r"(?P<msg>.*)$"
)


@dataclass
class SlogEntry:
    ts: str
    process: str
    pid: int
    buffer: str
    level: int
    message: str

    @property
    def severity(self) -> str:
        return SLOG2_LEVELS.get(self.level, str(self.level))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["severity"] = self.severity
        return d


def parse_slog(text: str) -> list[SlogEntry]:
    """Parse ``slog2info`` output. Lines that don't match are skipped."""
    out = []
    for line in text.splitlines():
        m = _SLOG.match(line.strip())
        if m:
            out.append(
                SlogEntry(
                    ts=m.group("ts"),
                    process=m.group("proc"),
                    pid=int(m.group("pid")),
                    buffer=m.group("buf"),
                    level=int(m.group("sev")),
                    message=m.group("msg").strip(),
                )
            )
    return out
