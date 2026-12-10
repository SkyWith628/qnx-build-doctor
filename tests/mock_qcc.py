"""A stand-in for QNX qcc, used only by the tests (the real SDP isn't on CI).

It reproduces the QNX 8.0 behaviours Build Doctor knows about, with the same
GCC/ld message formats: Linux-only headers are missing, librt/libdl/libpthread
don't exist, sockets need -lsocket, math needs -lm, Neutrino calls need
<sys/neutrino.h>, and only 64-bit variants are installed.
"""

import re
import sys

LINUX = {"sys/epoll.h", "sys/sysinfo.h", "sys/prctl.h", "sys/timerfd.h", "sys/eventfd.h"}
SOCK = {"socket", "sendto", "bind", "connect", "recvfrom"}
MATH = {"sqrt", "pow", "sin", "cos"}
LD = "/opt/qnx800/host/linux/x86_64/usr/bin/x86_64-pc-nto-qnx8.0.0-ld"  # linker name in SDP 8.0

args = sys.argv[1:]
variant = next((a[2:] for a in args if a.startswith("-V")), "gcc_ntox86_64")
if variant not in ("gcc_ntox86_64", "gcc_ntoaarch64le"):
    print(f"cc: unknown target variant: {variant}")
    sys.exit(1)
srcs = [a for a in args if a.endswith(".c")]
out = args[args.index("-o") + 1] if "-o" in args else "a.out"
libs = {a[2:] for a in args if a.startswith("-l")}
failed = False
for src in srcs:
    text = open(src).read()
    lines = text.splitlines()
    for i, ln in enumerate(lines, 1):
        m = re.match(r"\s*#\s*include\s*<([^>]+)>", ln)
        if m and m.group(1) in LINUX:
            print(f"{src}:{i}:10: fatal error: {m.group(1)}: No such file or directory")
            print(f"{i:5} | {ln}")
            print("compilation terminated.")
            sys.exit(1)
    if "sys/neutrino.h" not in text:
        for i, ln in enumerate(lines, 1):
            if "ThreadCtl(" in ln:
                print(f"{src}:{i}:5: warning: implicit declaration of function 'ThreadCtl' [-Wimplicit-function-declaration]")
            if "_NTO_TCTL_IO" in ln:
                print(f"{src}:{i}:15: error: '_NTO_TCTL_IO' undeclared (first use in this function)")
                failed = True
if failed:
    sys.exit(1)
link_err = False
for lib in sorted(libs & {"rt", "dl", "pthread"}):
    print(f"{LD}: cannot find -l{lib}: No such file or directory")
    link_err = True
if link_err:  # like the real SDP 8.0 ld: a missing -l stops the link before symbols are resolved
    sys.exit(1)
body ="\n".join(open(s).read() for s in srcs)
used = set(re.findall(r"\b(\w+)\s*\(", body))
missing = sorted((used & SOCK) if "socket" not in libs else set()) + sorted((used & MATH) if "m" not in libs else set())
if missing:
    print(f"{LD}: /tmp/cc1234.o: in function `main':")
    for sym in missing:
        print(f"{srcs[0]}:(.text+0x10): undefined reference to `{sym}'")
    link_err = True
if link_err:
    print("collect2: error: ld returned 1 exit status")
    sys.exit(1)
open(out, "w").write("QNX ELF (mock)\n")
