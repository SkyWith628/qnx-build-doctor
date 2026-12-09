"""QNX 8.0 porting knowledge: deterministic rules that explain a diagnostic and,
when it is safe, describe a mechanical fix.

Every rule is grounded in a documented difference between QNX Neutrino and
Linux/glibc. Rules never guess: a diagnostic that no rule claims goes to the
LLM node (if configured) or is reported as "unclassified".
"""

from __future__ import annotations

import re

from dataclasses import asdict, dataclass, field
from typing import Callable

from .parse import Diagnostic, SlogEntry

# Socket API lives in libsocket on QNX, not in libc.
SOCKET_SYMS = {
    "socket", "bind", "connect", "listen", "accept", "accept4", "send", "sendto", "sendmsg",
    "recv", "recvfrom", "recvmsg", "setsockopt", "getsockopt", "getsockname", "getpeername",
    "shutdown", "socketpair", "getaddrinfo", "freeaddrinfo", "gai_strerror", "getnameinfo",
    "gethostbyname", "gethostbyaddr", "inet_ntop", "inet_pton", "inet_addr", "inet_ntoa",
    "inet_aton", "if_nametoindex", "if_indextoname", "getifaddrs", "freeifaddrs",
}
MATH_SYMS = {
    "sqrt", "sqrtf", "pow", "powf", "sin", "cos", "tan", "atan2", "exp", "log", "log10",
    "floor", "ceil", "fabs", "fmod", "round", "lround", "hypot", "cbrt", "fmin", "fmax",
}
# These libraries don't exist on QNX: the functions are part of libc.
IN_LIBC = {"rt": "clock_*/timer_*/shm_open/mq_*", "dl": "dlopen/dlsym", "pthread": "pthreads"}

NEUTRINO_API = {
    "ThreadCtl", "ChannelCreate", "ChannelDestroy", "ConnectAttach", "ConnectDetach",
    "MsgSend", "MsgSendv", "MsgReceive", "MsgReceivev", "MsgReply", "MsgError",
    "MsgSendPulse", "InterruptAttach", "InterruptAttachEvent", "InterruptDetach",
    "InterruptWait", "InterruptMask", "InterruptUnmask", "ClockCycles", "TimerTimeout",
    "SchedYield", "_NTO_TCTL_IO", "_NTO_TCTL_IO_PRIV", "_NTO_CHF_FIXED_PRIORITY",
    "_PULSE_CODE_MINAVAIL", "SIGEV_PULSE_INIT",
}
HEADER_FOR = {
    **{s: "sys/neutrino.h" for s in NEUTRINO_API},
    "_syspage_ptr": "sys/syspage.h",
    "SYSPAGE_ENTRY": "sys/syspage.h",
    "mmap_device_memory": "sys/mman.h",
    "mmap_device_io": "hw/inout.h",
    "in8": "hw/inout.h", "out8": "hw/inout.h", "in16": "hw/inout.h", "out16": "hw/inout.h",
    "in32": "hw/inout.h", "out32": "hw/inout.h",
    "name_attach": "sys/dispatch.h", "name_open": "sys/dispatch.h", "name_close": "sys/dispatch.h",
    "dispatch_create": "sys/dispatch.h", "resmgr_attach": "sys/resmgr.h",
    "procmgr_ability": "sys/procmgr.h", "PROCMGR_AID_IO": "sys/procmgr.h",
    "slog2_register": "sys/slog2.h", "slog2f": "sys/slog2.h", "slog2c": "sys/slog2.h",
}

LINUX_HEADERS = {
    "sys/epoll.h": "Use poll()/select(), or QNX ionotify() with a pulse for event-driven I/O.",
    "sys/sysinfo.h": "Use _syspage_ptr->num_cpu (sys/syspage.h) for CPU count; stat(\"/proc\").st_size is free RAM on QNX.",
    "sys/prctl.h": "Use pthread_setname_np() to name threads; QNX has no prctl().",
    "sys/timerfd.h": "Use timer_create() with a SIGEV_PULSE event and MsgReceive(), or timer_create()+signal.",
    "sys/eventfd.h": "Use a pipe() or a QNX pulse (MsgSendPulse) to wake another thread.",
    "sys/signalfd.h": "Use sigwaitinfo() in a dedicated thread.",
    "linux/": "Linux kernel UAPI headers don't exist on QNX; use the POSIX or QNX equivalent.",
}
LINUX_FUNCS = {
    "get_nprocs": "Use _syspage_ptr->num_cpu (#include <sys/syspage.h>) or sysconf(_SC_NPROCESSORS_ONLN).",
    "get_nprocs_conf": "Use _syspage_ptr->num_cpu (#include <sys/syspage.h>).",
    "sysinfo": "Not on QNX. Uptime: clock_gettime(CLOCK_MONOTONIC); free RAM: stat(\"/proc\").st_size.",
    "epoll_create": "Use poll()/select() or ionotify().",
    "epoll_create1": "Use poll()/select() or ionotify().",
    "epoll_ctl": "Use poll()/select() or ionotify().",
    "epoll_wait": "Use poll()/select() or ionotify().",
    "prctl": "Use pthread_setname_np().",
    "timerfd_create": "Use timer_create() with a pulse event.",
    "eventfd": "Use pipe() or MsgSendPulse().",
}
QNX80_VARIANTS = ("gcc_ntox86_64", "gcc_ntoaarch64le")


@dataclass
class Fix:
    """A mechanical fix the runner can apply."""

    action: str  # add_include | add_ldlib | remove_ldlib | set_variant | source_env
    value: str
    file: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Finding:
    rule: str
    title: str
    explanation: str
    suggestion: str
    diagnostics: list[Diagnostic] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)
    confidence: str = "high"  # high = rule, medium/low = LLM
    source: str = "rule"

    def to_dict(self) -> dict:
        return {
            "rule": self.rule,
            "title": self.title,
            "explanation": self.explanation,
            "suggestion": self.suggestion,
            "where": [d.where for d in self.diagnostics if d.where],
            "diagnostics": [d.message for d in self.diagnostics],
            "fixes": [f.to_dict() for f in self.fixes],
            "confidence": self.confidence,
            "source": self.source,
        }


Rule = Callable[[Diagnostic], "Finding | None"]
RULES: list[Rule] = []


def rule(fn: Rule) -> Rule:
    RULES.append(fn)
    return fn


@rule
def env_missing(d: Diagnostic) -> Finding | None:
    if d.kind != "env":
        return None
    return Finding(
        "qnx-env",
        "QNX SDP environment is not loaded",
        "qcc, QNX_HOST and QNX_TARGET come from the SDP environment script. Without it the "
        "shell can't find the QNX toolchain or the QNX headers and libraries.",
        "Run `source ~/qnx800/qnxsdp-env.sh` (Linux) or `qnxsdp-env.bat` (Windows) in this shell, then rebuild.",
        [d],
        [Fix("source_env", "qnxsdp-env.sh")],
    )


@rule
def lib_in_libc(d: Diagnostic) -> Finding | None:
    if d.kind == "link" and d.message.startswith("cannot find -l") and d.symbol in IN_LIBC:
        return Finding(
            f"qnx-no-lib{d.symbol}",
            f"-l{d.symbol} doesn't exist on QNX",
            f"On QNX Neutrino, {IN_LIBC[d.symbol]} are part of libc, so there is no separate "
            f"lib{d.symbol} to link. Linux build files often add -l{d.symbol} out of habit.",
            f"Remove -l{d.symbol} from the link flags (LDLIBS / target_link_libraries).",
            [d],
            [Fix("remove_ldlib", d.symbol)],
        )
    return None


@rule
def needs_libsocket(d: Diagnostic) -> Finding | None:
    if d.kind == "link" and d.symbol in SOCKET_SYMS:
        return Finding(
            "qnx-libsocket",
            "Socket functions need -lsocket on QNX",
            "QNX ships the BSD socket API in libsocket instead of libc, so code that links fine "
            f"on Linux fails with an undefined reference to {d.symbol}().",
            "Add -lsocket to the link flags.",
            [d],
            [Fix("add_ldlib", "socket")],
        )
    return None


@rule
def needs_libm(d: Diagnostic) -> Finding | None:
    if d.kind == "link" and d.symbol in MATH_SYMS:
        return Finding(
            "qnx-libm",
            "Math functions need -lm",
            f"{d.symbol}() lives in libm. GCC may inline it on one target and not on another, "
            "so a missing -lm often only shows up when cross-compiling.",
            "Add -lm to the link flags.",
            [d],
            [Fix("add_ldlib", "m")],
        )
    return None


@rule
def linux_header(d: Diagnostic) -> Finding | None:
    if d.kind != "compile" or "No such file or directory" not in d.message or not d.symbol:
        return None
    hdr = d.symbol
    hint = LINUX_HEADERS.get(hdr) or (LINUX_HEADERS["linux/"] if hdr.startswith("linux/") else None)
    if not hint:
        return None
    return Finding(
        "qnx-linux-header",
        f"<{hdr}> is Linux-only",
        f"<{hdr}> is a Linux/glibc header and isn't part of the QNX 8.0 target headers.",
        hint + f" Guard Linux code with `#ifdef __linux__` and add a `#ifdef __QNXNTO__` path.",
        [d],
    )


@rule
def linux_function(d: Diagnostic) -> Finding | None:
    if not d.symbol or d.symbol not in LINUX_FUNCS:
        return None
    if d.kind == "link" or "implicit declaration" in d.message or "undeclared" in d.message or "storage size" in d.message:
        return Finding(
            "qnx-linux-api",
            f"{d.symbol}() is a Linux-only API",
            f"{d.symbol}() comes from glibc/Linux and has no QNX implementation.",
            LINUX_FUNCS[d.symbol],
            [d],
        )
    return None


@rule
def missing_qnx_header(d: Diagnostic) -> Finding | None:
    if d.kind != "compile" or not d.symbol or d.symbol not in HEADER_FOR:
        return None
    if not ("implicit declaration" in d.message or "undeclared" in d.message):
        return None
    hdr = HEADER_FOR[d.symbol]
    return Finding(
        "qnx-missing-include",
        f"Missing #include <{hdr}>",
        f"{d.symbol} is part of the QNX Neutrino API and is declared in <{hdr}>.",
        f"Add `#include <{hdr}>` near the top of {d.file or 'the source file'}.",
        [d],
        [Fix("add_include", hdr, d.file)],
    )


@rule
def host_compiler(d: Diagnostic) -> Finding | None:
    if d.kind == "driver" and re.search(r"unrecognized command[- ]line option ['‘]-V", d.message):
        return Finding(
            "qnx-host-compiler",
            "Host compiler used instead of qcc",
            "-V<variant> is a qcc option. The build called the host gcc/cc, which builds for the "
            "host OS rather than QNX (make's default CC is `cc`, so `CC ?= qcc` never takes effect).",
            "Set CC = qcc (and CXX = q++) in the Makefile, or run `make CC=qcc`.",
            [d],
        )
    return None


@rule
def bad_variant(d: Diagnostic) -> Finding | None:
    text = d.raw + " " + d.message
    if d.kind not in ("driver", "compile"):
        return None
    old_variant = re.search(r"nto(x86(?!_64)|armv7|ppc|mips|sh)", text)
    driver_target = d.kind == "driver" and re.search(r"target|variant|-V", text, re.I)
    if not (old_variant or driver_target):
        return None
    return Finding(
        "qnx-variant",
        "Unsupported qcc target variant",
        "QNX SDP 8.0 is 64-bit only. qcc accepts -Vgcc_ntox86_64 (x86-64, QEMU) and "
        "-Vgcc_ntoaarch64le (AArch64, e.g. Raspberry Pi 4/5). 32-bit x86 and ARMv7 were dropped.",
        "Use -Vgcc_ntox86_64 for the QEMU target or -Vgcc_ntoaarch64le for Raspberry Pi. "
        "`qcc -V` lists what your SDP has installed.",
        [d],
        [Fix("set_variant", QNX80_VARIANTS[0])],
    )


def classify(diags: list[Diagnostic]) -> tuple[list[Finding], list[Diagnostic]]:
    """Run every rule; merge findings that share a rule id. Returns (findings, unclassified)."""
    merged: dict[str, Finding] = {}
    unclassified: list[Diagnostic] = []
    for d in diags:
        hit = None
        for r in RULES:
            hit = r(d)
            if hit:
                break
        if hit is None:
            if d.severity == "error":
                unclassified.append(d)
            continue
        key = hit.rule + "|" + hit.title
        if key in merged:
            f = merged[key]
            f.diagnostics.extend(hit.diagnostics)
            for fx in hit.fixes:
                if fx not in f.fixes:
                    f.fixes.append(fx)
            if f.rule == "qnx-missing-include":
                syms = ", ".join(dict.fromkeys(x.symbol for x in f.diagnostics if x.symbol))
                hdr = f.title.split("<", 1)[1].rstrip(">")
                f.explanation = f"{syms} are part of the QNX Neutrino API and are declared in <{hdr}>."
        else:
            merged[key] = hit
    return list(merged.values()), _drop_cascades(unclassified, merged.values())


def _drop_cascades(unclassified: list[Diagnostic], findings) -> list[Diagnostic]:
    """Errors that are clearly a knock-on effect of a classified one aren't worth an LLM call."""
    known = {d.file for f in findings for d in f.diagnostics if d.file}
    out = []
    for d in unclassified:
        if d.kind == "make" or d.message.startswith("ld returned"):
            continue
        if d.file in known and ("storage size" in d.message or "incomplete type" in d.message):
            continue
        out.append(d)
    return out


# ---- slog2 ----------------------------------------------------------------

SLOG_PATTERNS = [
    (
        r"(Operation not permitted|EPERM).*(ThreadCtl|_NTO_TCTL_IO|InterruptAttach|mmap_device)|(ThreadCtl|InterruptAttach|mmap_device).*(Operation not permitted|EPERM)",
        "qnx-ability",
        "Process lacks the I/O privilege ability",
        "QNX 8.0 gates hardware access behind procmgr abilities. A non-root process (or one that "
        "dropped abilities) gets EPERM from ThreadCtl(_NTO_TCTL_IO), InterruptAttach() or mmap_device_memory().",
        "Run as root, or keep the ability with procmgr_ability(0, PROCMGR_ADN_NONROOT|PROCMGR_AOP_ALLOW|PROCMGR_AID_IO, PROCMGR_AID_EOL) before dropping root.",
    ),
    (
        r"(ENOMEM|Not enough memory|out of memory)",
        "qnx-oom",
        "Out of memory on target",
        "The target ran out of RAM. Images built by mkqnximage start with a small amount of RAM.",
        "Give the VM more memory (see `mkqnximage --help` for your image type) or look for a leak; `pidin mem` shows per-process usage.",
    ),
    (
        r"Could not (load|find) library",
        "qnx-missing-so",
        "Shared library missing on target",
        "The QNX runtime linker could not find a shared object the binary needs, so it never reached main().",
        "Add the library to the image buildfile, or copy it to the target and set LD_LIBRARY_PATH. `use -i <binary>` and `ldd` help confirm.",
    ),
    (
        r"(No such file or directory|ENOENT).*(\.so|lib\w+)|(\.so[.\d]*).*(not found|No such file)",
        "qnx-missing-so",
        "Shared library missing on target",
        "The binary depends on a shared object that isn't in the target image.",
        "Add the library to the image buildfile, or copy it to the target and set LD_LIBRARY_PATH. `use -i <binary>` and `ldd` help confirm.",
    ),
]


def classify_slog(entries: list[SlogEntry], max_level: int = 3) -> tuple[list[Finding], list[SlogEntry]]:
    """Explain slog2 entries at WARNING or worse. Returns (findings, unexplained)."""
    findings: dict[str, Finding] = {}
    rest = []
    for e in entries:
        if e.level > max_level:
            continue
        for pat, rid, title, expl, sugg in SLOG_PATTERNS:
            if re.search(pat, e.message, re.I):
                d = Diagnostic("runtime", e.severity, f"[{e.process}.{e.pid}] {e.message}", raw=e.message)
                if rid in findings:
                    findings[rid].diagnostics.append(d)
                else:
                    findings[rid] = Finding(rid, title, expl, sugg, [d])
                break
        else:
            rest.append(e)
    return list(findings.values()), rest


_SIGNALS = {
    "SIGSEGV": ("Crashed with a memory fault (SIGSEGV)", "The process touched memory it doesn't own: a NULL or stale pointer, or a buffer overrun."),
    "SIGBUS": ("Crashed with a bus error (SIGBUS)", "Usually a misaligned access or a mapping beyond the end of a file or device region."),
    "SIGILL": ("Illegal instruction (SIGILL)", "The binary uses instructions the target CPU lacks; check that the -V variant matches the target (x86_64 QEMU vs aarch64 Pi)."),
    "SIGABRT": ("Aborted (SIGABRT)", "abort() was called, often by a failed assert() or a heap check in the C library."),
    "SIGFPE": ("Arithmetic fault (SIGFPE)", "Integer divide by zero or overflow trap."),
}


def signal_finding(sig: str, process: str) -> Finding:
    title, expl = _SIGNALS.get(sig, (f"Killed by {sig}", "The process ended on a signal instead of exiting."))
    return Finding(
        "qnx-signal",
        title,
        expl,
        "On QNX, start `dumper` on the target so a core file is written to /var/dumps, copy it back and open it "
        "with `ntox86_64-gdb <binary> <core>` (or ntoaarch64-gdb); rebuild with `-g` for line numbers.",
        [Diagnostic("runtime", "error", f"{process} terminated by {sig}")],
    )
