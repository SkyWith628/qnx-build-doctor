"""Run builds and inspect the QNX SDP environment on the host."""

from __future__ import annotations

import os
import shutil
import subprocess


def run(cmd: list[str], cwd: str = ".", timeout: int = 600) -> tuple[int, str]:
    """Run a build command; return (exit code, combined stdout+stderr)."""
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except FileNotFoundError:
        return 127, f"{cmd[0]}: command not found\n"
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        return 124, out + f"\n[qbd] build timed out after {timeout}s\n"


def env_report() -> dict:
    """What a QNX developer needs before the first build."""
    qcc = shutil.which("qcc")
    info = {
        "QNX_HOST": os.environ.get("QNX_HOST"),
        "QNX_TARGET": os.environ.get("QNX_TARGET"),
        "qcc": qcc,
        "mkqnximage": shutil.which("mkqnximage"),
        "variants": [],
        "problems": [],
    }
    if not info["QNX_HOST"] or not info["QNX_TARGET"]:
        info["problems"].append("QNX_HOST/QNX_TARGET not set: source qnxsdp-env.sh (or run qnxsdp-env.bat on Windows).")
    if not qcc:
        info["problems"].append("qcc not on PATH.")
    else:
        code, out = run([qcc, "-V"], timeout=30)
        info["variants"] = sorted({ln.split(",")[-1].strip() for ln in out.splitlines() if "gcc_nto" in ln})
        if info["variants"] and not any(v.startswith(("gcc_ntox86_64", "gcc_ntoaarch64le")) for v in info["variants"]):
            info["problems"].append("No QNX 8.0 64-bit variant found; is this SDP 8.0?")
    if info["QNX_TARGET"] and not os.path.isdir(info["QNX_TARGET"]):
        info["problems"].append(f"QNX_TARGET points to a missing directory: {info['QNX_TARGET']}")
    return info
