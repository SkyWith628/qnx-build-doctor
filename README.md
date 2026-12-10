# QNX Build Doctor

**Port Linux C code to QNX 8.0 without guessing.** QNX Build Doctor runs your build with the QNX SDP 8.0 toolchain, explains every error in QNX terms, applies the safe fixes itself, and rebuilds until the code compiles for QNX — then helps you read `slog2info` output from the running target.

Category: **Developer Tooling & Host Tools** · Host: Linux / Windows (Python 3.10+) · Target: QNX SDP 8.0, x86_64 QEMU (aarch64 / Raspberry Pi also supported by qcc)

## Why

Most code that ends up on QNX was first written for Linux. The first `qcc` build of that code fails in ways that are obvious to a QNX veteran and opaque to everyone else:

| What you see | What it means on QNX 8.0 |
|---|---|
| `cannot find -lrt` / `-lpthread` / `-ldl` | Those functions are in QNX libc; drop the flag |
| `undefined reference to 'socket'` | QNX keeps BSD sockets in `libsocket`: add `-lsocket` |
| `sys/epoll.h: No such file or directory` | Linux-only API: use `poll()` or `ionotify()` |
| `'_NTO_TCTL_IO' undeclared` | Neutrino kernel call: `#include <sys/neutrino.h>` |
| `get_nprocs()` / `sysinfo()` | Read `_syspage_ptr->num_cpu`; free RAM is `stat("/proc").st_size` |
| `unrecognized command-line option '-Vgcc_ntox86_64'` | Your Makefile called host `cc`, not `qcc` |
| slog2: `ThreadCtl(_NTO_TCTL_IO) ... Operation not permitted` | Process lacks `PROCMGR_AID_IO` |

Build Doctor encodes this knowledge as deterministic rules and uses an LLM only for what the rules don't cover.

## How it works

```
        ┌───────┐   ┌───────┐   ┌──────────┐   ┌────────┐  fixable?  ┌─────────────┐
START → │ build │ → │ parse │ → │ classify │ → │ triage │ ─────────→ │ apply_fixes │ ─┐
        └───────┘   └───────┘   └──────────┘   └────────┘            └─────────────┘  │
            ↑         qcc/ld/     QNX 8.0        Claude, only for           │          │
            │         make lines  porting rules  unexplained errors         │          │
            └───────────────────────── rebuild ─────────────────────────────┘          │
                                         done → Markdown / JSON report ← ──────────────┘
```

* A **LangGraph** state machine (`qnx_build_doctor/agent.py`) drives the loop.
* **Rules first** (`rules.py`): every explanation and every automatic edit comes from a documented QNX/Linux difference, so fixes are reproducible and safe. AI suggestions are labelled as such and never applied automatically.
* **Edits are visible and reversible**: each changed file gets a `.qbd.bak` copy and the report shows a unified diff per round.
* **On-target runs**: `qbd target` copies the binary to a QNX 8.0 target over ssh, runs it, and explains crashes, missing shared libraries and slog2 errors; `qbd slog` explains saved slog2 logs.

## Install

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[ai]"        # installs the `qbd` command; drop [ai] to skip the Anthropic SDK
# optional, for AI triage of errors no rule explains:
export ANTHROPIC_API_KEY=...
```

Install QNX SDP 8.0 with QNX Software Center (free non-commercial QNX Everywhere license), then load its environment in the same shell:

```bash
source ~/qnx800/qnxsdp-env.sh        # Windows: C:\Users\<you>\qnx800\qnxsdp-env.bat
python -m qnx_build_doctor env       # checks QNX_HOST, QNX_TARGET, qcc and installed variants
```

## Use

```bash
# Diagnose and auto-fix a build, rebuilding up to 5 times (--rounds)
python -m qnx_build_doctor run --fix --cwd examples/broken-sensor -- make

# Only diagnose (no edits)
python -m qnx_build_doctor run -- qcc -Vgcc_ntox86_64 -o app app.c

# A saved log, or CI output (exit code is non-zero when errors remain)
make 2>&1 | python -m qnx_build_doctor analyze -
python -m qnx_build_doctor analyze build.log --json

# Run the fixed binary on the QNX 8.0 target (QEMU or Pi) and explain what happens:
# copies it over ssh, runs it (daemons are stopped after --seconds), reads slog2info,
# and explains crashes (SIGSEGV → dumper + gdb), missing .so files and EPERM from procmgr abilities
python -m qnx_build_doctor target root@<qemu-ip> examples/broken-sensor/sensor --seconds 5

# Or explain runtime logs you already have
ssh root@<qemu-ip> slog2info | python -m qnx_build_doctor slog -

# Web UI and JSON API (POST /api/analyze)
python -m qnx_build_doctor serve     # http://127.0.0.1:8765
```

## Codelab

[CODELAB.md](CODELAB.md) walks through porting the demo daemon to QNX 8.0 and running it in a QEMU VM, step by step.

## Demo project

`examples/broken-sensor/` is a small UDP sensor daemon written "the Linux way" (`sys/sysinfo.h`, `get_nprocs()`, `-lrt -lpthread`, sockets without `-lsocket`, Neutrino calls without headers). Running Build Doctor on it:

1. Round 1 stops on `<sys/sysinfo.h>` and explains the QNX replacement (`_syspage_ptr`, `CLOCK_MONOTONIC`).
2. After that change, `--fix` adds `#include <sys/neutrino.h>`, removes `-lrt -lpthread`, adds `-lsocket`, and the build passes. With the real SDP 8.0 this takes 4 builds, because qcc and ld stop at the first failing stage (compile, then missing `-l`, then undefined symbols).
3. `qbd target qnxuser@<qemu-ip> sensor` copies the binary to the QEMU target and runs it. Run as a non-root user, it gets EPERM from `ThreadCtl(_NTO_TCTL_IO)`; Build Doctor finds that in the program's output (and in `slog2info` when the program logs there) and explains the procmgr ability fix. As root it runs cleanly.

## Evidence of QNX use

Captured on 2026-12-10 with QNX SDP 8.0 (Software Center 2.0.4, qcc 12.2.0) on Ubuntu 24.04 under WSL2, and a QNX 8.0 x86_64 QEMU VM built with `mkqnximage`.

- `qbd env`:
  ```
  qcc         ~/qnx800/host/linux/x86_64/usr/bin/qcc
  mkqnximage  ~/qnx800/host/common/bin/mkqnximage
  variants    gcc_ntoaarch64le, gcc_ntoaarch64le_cxx, gcc_ntoaarch64le_gpp, gcc_ntox86_64 (default), gcc_ntox86_64_cxx, gcc_ntox86_64_gpp
  OK: ready to build for QNX 8.0
  ```
- `qbd run --fix --cwd examples/broken-sensor -- make` (after the manual `sysinfo` change): `PASS after 4 round(s)`, with these edits: `#include <sys/neutrino.h>`, `-lrt -lpthread` removed, `-lsocket` added.
- `file sensor`: `ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), dynamically linked, interpreter /usr/lib/ldqnx-64.so.2`
- On the VM (`uname -a`: `QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64`):
  - `qbd target qnxuser@<vm> sensor` → output `ThreadCtl(_NTO_TCTL_IO): Operation not permitted`, explained as *Process lacks the I/O privilege ability*
  - `qbd target root@<vm> sensor` → `cpus=2 uptime=1460`, *Runs cleanly on QNX*
- The raw qcc/ld output of each stage is in [`tests/fixtures/real/`](tests/fixtures/real/), and the tests check every rule against it.
- The rules target QNX-specific APIs: `ThreadCtl`, `_syspage_ptr`, `procmgr_ability`, `libsocket`, `slog2`.

## Tests

```bash
python -m pytest tests
```

The tests use `tests/mock_qcc.py`, a stand-in that reproduces QNX 8.0 toolchain behaviour with the same GCC/ld message formats, so CI runs without the SDP. `tests/fixtures/real/` holds output captured from SDP 8.0 itself (one log per failing stage of the demo), and the tests run the rules on it; the mock stops at the first failing link stage the same way the real `ld` does.

## Limitations

* Rules cover the most common Linux → QNX porting failures, not everything. Unknown errors go to the AI triage (when a key is set) or are listed as "Not yet explained".
* Rules are written from QNX documentation and porting guides. The ones the demo hits are checked against real SDP 8.0 output; the others (`epoll`, `-ldl`, `-lm`, crash and slog2 rules) are checked only against the mock and saved fixtures so far.
* Automatic edits are limited to includes, link libraries and the `-V` variant, in direct `qcc` commands or simple Makefiles. CMake projects get the diagnosis but not the edit.

## Project history

Built for the QNX Global Hackathon 2026 (Developer Tooling & Host Tools). All code was written during the submission period: it was prototyped from 2026-12-08 in the author's private planning notes and moved to this public repository on 2026-12-09. No earlier project or third-party code is reused; dependencies are listed in `pyproject.toml`.

## License

MIT — see [LICENSE](LICENSE).
