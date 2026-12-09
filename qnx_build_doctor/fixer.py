"""Apply mechanical fixes to sources, Makefiles, or the build command.

Only fixes produced by deterministic rules are applied. Every edited file gets
a ``.qbd.bak`` copy next to it the first time it is touched, and each change is
returned as a unified diff so the report shows exactly what was done.
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
from dataclasses import dataclass

from .rules import Fix

COMPILERS = {"qcc", "q++", "gcc", "g++", "cc", "c++", "clang", "clang++"}
MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
LIBVARS = r"(?:LDLIBS|LIBS|LDFLAGS|LDADD)"


@dataclass
class Change:
    fix: Fix
    applied: bool
    detail: str
    diff: str = ""

    def to_dict(self) -> dict:
        return {"fix": self.fix.to_dict(), "applied": self.applied, "detail": self.detail, "diff": self.diff}


def _is_compiler(cmd: list[str]) -> bool:
    return bool(cmd) and os.path.basename(cmd[0]) in COMPILERS


def _is_make(cmd: list[str]) -> bool:
    return bool(cmd) and os.path.basename(cmd[0]) in ("make", "gmake")


def _makefile(cwd: str) -> str | None:
    for name in MAKEFILES:
        p = os.path.join(cwd, name)
        if os.path.isfile(p):
            return p
    return None


_ORIGINALS: dict[str, str] = {}  # path -> text before the current apply() call


def _write(path: str, old: str, new: str, cwd: str) -> str:
    bak = path + ".qbd.bak"
    if not os.path.exists(bak):
        shutil.copy2(path, bak)
    _ORIGINALS.setdefault(path, old)
    with open(path, "w", encoding="utf-8") as f:
        f.write(new)
    rel = os.path.relpath(path, cwd)
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{rel}", f"b/{rel}"))


def _combined_diffs(cwd: str) -> dict[str, str]:
    out = {}
    for path, old in _ORIGINALS.items():
        rel = os.path.relpath(path, cwd)
        new = _read(path)
        out[rel] = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{rel}", f"b/{rel}"))
    return out


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def add_include(path: str, header: str, cwd: str) -> tuple[bool, str, str]:
    if not os.path.isfile(path):
        return False, f"{path} not found", ""
    old = _read(path)
    if re.search(rf"#\s*include\s*[<\"]{re.escape(header)}[>\"]", old):
        return False, f"<{header}> already included", ""
    lines = old.splitlines(True)
    last = max((i for i, ln in enumerate(lines) if re.match(r"\s*#\s*include\b", ln)), default=-1)
    lines.insert(last + 1, f"#include <{header}>\n")
    new = "".join(lines)
    return True, f"added #include <{header}> to {os.path.relpath(path, cwd)}", _write(path, old, new, cwd)


def _edit_makefile_libs(mk: str, cwd: str, lib: str, add: bool) -> tuple[bool, str, str]:
    old = _read(mk)
    token = f"-l{lib}"
    lines = old.splitlines(True)
    changed = False
    for i, ln in enumerate(lines):
        if not re.match(rf"\s*{LIBVARS}\s*[:+?]?=", ln):
            continue
        if add:
            if re.match(r"\s*LDLIBS\s*[:+?]?=", ln) and token not in ln.split():
                lines[i] = ln.rstrip("\n") + f" {token}\n"
                changed = True
                break
        elif re.search(rf"(?<!\S){re.escape(token)}(?!\S)", ln):
            lines[i] = re.sub(rf"\s?(?<!\S){re.escape(token)}(?!\S)", "", ln)
            changed = True
    if add and not changed:
        # No LDLIBS line yet: append one rather than guessing at recipe lines.
        lines.append(f"LDLIBS += {token}\n")
        changed = True
    if not changed:
        return False, f"{token} not found in {os.path.basename(mk)}", ""
    new = "".join(lines)
    verb = "added" if add else "removed"
    return True, f"{verb} {token} in {os.path.relpath(mk, cwd)}", _write(mk, old, new, cwd)


def _set_variant_makefile(mk: str, cwd: str, variant: str) -> tuple[bool, str, str]:
    old = _read(mk)
    new = re.sub(r"-V\s*gcc_nto(?!x86_64\b|aarch64le\b)\w+", f"-V{variant}", old)
    if new == old:
        return False, "no unsupported -V variant in Makefile", ""
    return True, f"set -V{variant} in {os.path.relpath(mk, cwd)}", _write(mk, old, new, cwd)


def apply(fixes: list[Fix], cmd: list[str], cwd: str) -> tuple[list[str], list[Change], dict[str, str]]:
    """Apply fixes. Returns the (possibly rewritten) build command, each change,
    and one unified diff per edited file covering all changes of this call."""
    _ORIGINALS.clear()
    cmd = list(cmd)
    changes: list[Change] = []
    mk = _makefile(cwd) if _is_make(cmd) else None
    for fx in fixes:
        ok, detail, diff = False, "not applicable to this build", ""
        if fx.action == "add_include" and fx.file:
            ok, detail, diff = add_include(os.path.join(cwd, fx.file), fx.value, cwd)
        elif fx.action in ("add_ldlib", "remove_ldlib"):
            token = f"-l{fx.value}"
            add = fx.action == "add_ldlib"
            if _is_compiler(cmd):
                if add and token not in cmd:
                    cmd.append(token)
                    ok, detail = True, f"appended {token} to the compile command"
                elif not add and token in cmd:
                    cmd = [a for a in cmd if a != token]
                    ok, detail = True, f"removed {token} from the compile command"
            elif mk:
                ok, detail, diff = _edit_makefile_libs(mk, cwd, fx.value, add)
        elif fx.action == "set_variant":
            if _is_compiler(cmd):
                new = [f"-V{fx.value}" if a.startswith("-Vgcc_nto") else a for a in cmd]
                ok, detail = new != cmd, f"set -V{fx.value}"
                cmd = new
            elif mk:
                ok, detail, diff = _set_variant_makefile(mk, cwd, fx.value)
        elif fx.action == "source_env":
            detail = "load the QNX SDP environment yourself, then re-run"
        changes.append(Change(fx, ok, detail, diff))
    return cmd, changes, _combined_diffs(cwd)
