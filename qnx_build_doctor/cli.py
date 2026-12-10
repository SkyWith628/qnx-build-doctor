"""qbd: QNX Build Doctor command line.

    qbd env                         check the QNX SDP environment
    qbd run [--fix] -- make         run a build, diagnose it, optionally fix + rebuild
    qbd analyze build.log           diagnose a saved log ("-" reads stdin)
    qbd slog slog.txt               explain slog2info output from the target
    qbd target root@IP ./app        copy to the QNX target, run it, explain crashes and slog2
    qbd serve                       web UI + JSON API on http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import json
import sys

from . import report, rules, runner
from .parse import parse_slog


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="qbd", description="QNX Build Doctor: explain and fix QNX 8.0 build errors.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("env", help="check the QNX SDP environment").add_argument("--json", action="store_true")

    r = sub.add_parser("run", help="run a build and diagnose it")
    r.add_argument("--fix", action="store_true", help="apply safe fixes and rebuild")
    r.add_argument("--rounds", type=int, default=5, help="max builds (QNX stops at the first failing stage, so each stage costs one)")
    r.add_argument("--cwd", default=".")
    r.add_argument("--json", action="store_true")
    r.add_argument("build", nargs=argparse.REMAINDER, help="build command after --")

    a = sub.add_parser("analyze", help="diagnose a saved build log")
    a.add_argument("log")
    a.add_argument("--cwd", default=".", help="source root, for AI context")
    a.add_argument("--json", action="store_true")

    s = sub.add_parser("slog", help="explain slog2info output")
    s.add_argument("log")
    s.add_argument("--json", action="store_true")

    t = sub.add_parser("target", help="run a binary on a QNX target over ssh and explain the result")
    t.add_argument("dest", help="ssh destination, e.g. root@192.168.122.10")
    t.add_argument("binary", help="binary built for the target")
    t.add_argument("--port", type=int, default=22)
    t.add_argument("-i", "--identity", help="ssh private key")
    t.add_argument("--seconds", type=int, default=5, help="stop the program after this long (daemons)")
    t.add_argument("--remote-dir", default="/tmp")
    t.add_argument("--json", action="store_true")
    t.add_argument("args", nargs="*", help="program arguments, after --")

    sv = sub.add_parser("serve", help="start the web UI")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)

    args = ap.parse_args(argv)

    if args.cmd == "env":
        info = runner.env_report()
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            for k in ("QNX_HOST", "QNX_TARGET", "qcc", "mkqnximage"):
                print(f"{k:11} {info[k] or '-'}")
            print(f"{'variants':11} {', '.join(info['variants']) or '-'}")
            for p in info["problems"]:
                print(f"! {p}")
            if not info["problems"]:
                print("OK: ready to build for QNX 8.0")
        return 1 if info["problems"] else 0

    if args.cmd == "serve":
        import uvicorn

        from .server import app

        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.cmd == "slog":
        entries = parse_slog(_read(args.log))
        findings, rest = rules.classify_slog(entries)
        if args.json:
            print(json.dumps({"findings": [f.to_dict() for f in findings], "unexplained": [e.to_dict() for e in rest]}, indent=2))
        else:
            print(f"# slog2 report: {len(entries)} entries, {len(findings)} known issue(s)\n")
            for f in findings:
                print(f"## {f.title}\n{f.explanation}\n\n**Fix:** {f.suggestion}\n")
                for d in f.diagnostics[:5]:
                    print(f"- {d.message}")
                print()
            if rest:
                print("## Other warnings and errors")
                for e in rest[:20]:
                    print(f"- [{e.severity}] {e.process}.{e.pid}: {e.message}")
        return 1 if findings else 0

    if args.cmd == "target":
        from .target import Target, run_on_target, to_markdown

        prog_args = args.args[1:] if args.args[:1] == ["--"] else args.args
        res = run_on_target(Target(args.dest, args.port, args.identity), args.binary, prog_args, args.seconds, args.remote_dir)
        print(json.dumps(res.to_dict(), indent=2) if args.json else to_markdown(res))
        return 0 if res.ok else 1

    from .agent import diagnose

    if args.cmd == "run":
        build = args.build[1:] if args.build[:1] == ["--"] else args.build
        if not build:
            ap.error("give the build command after --, e.g. qbd run -- make")
        state = diagnose(cmd=build, cwd=args.cwd, fix=args.fix, max_rounds=args.rounds)
    else:
        state = diagnose(log=_read(args.log), cwd=args.cwd)

    print(json.dumps(report.to_json(state), indent=2) if args.json else report.to_markdown(state))
    code = state.get("exit_code")
    if code is None:
        return 1 if any(d.severity == "error" for d in state.get("diagnostics", [])) else 0
    return code


if __name__ == "__main__":
    sys.exit(main())
