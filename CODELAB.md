# Codelab: Port a Linux sensor daemon to QNX 8.0 and run it in QEMU

**Time:** about 45 minutes · **Level:** you know C and a Linux shell; no QNX experience needed
**You will:** build Linux-style C code with the QNX 8.0 toolchain, let QNX Build Doctor explain and fix the porting errors, boot a QNX 8.0 virtual machine, and run and debug the daemon on it.

> Draft: the outputs below will be replaced with ones captured from QNX SDP 8.0 on an x86_64 Linux host with a QEMU target.

---

## 1. What you need

| | |
|---|---|
| Host | Linux x86_64 or Windows (QNX SDP 8.0 does not support macOS hosts). On Windows, run the Linux steps inside WSL2 Ubuntu |
| QNX license | Free non-commercial license from QNX Everywhere: https://qnx.com/getqnx |
| QNX SDP 8.0 | Installed with QNX Software Center (see the [installation guide](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.qnxsdp.quickstart/topic/install_host.html)) |
| QEMU | `sudo apt install qemu-system-x86` (Ubuntu) |
| Python | 3.10 or newer |

## 2. Load the QNX environment

Every new shell needs the SDP environment. The path depends on where Software Center installed the SDP:

```bash
source ~/qnx800/qnxsdp-env.sh
echo $QNX_HOST $QNX_TARGET
qcc -V          # lists the installed variants, e.g. gcc_ntox86_64 and gcc_ntoaarch64le
```

`qcc` is the QNX compiler driver. It wraps GCC and picks the target with `-V<variant>`: `gcc_ntox86_64` for the QEMU VM, `gcc_ntoaarch64le` for a Raspberry Pi.

## 3. Install QNX Build Doctor

```bash
git clone https://github.com/SkyWith628/qnx-build-doctor
cd qnx-build-doctor
python -m venv .venv && . .venv/bin/activate
pip install -e .
qbd env
```

`qbd env` checks `QNX_HOST`, `QNX_TARGET`, `qcc` and `mkqnximage`. Fix anything it reports before going on: it is almost always a shell where step 2 wasn't run.

## 4. Boot a QNX 8.0 virtual machine

`mkqnximage` ships with the SDP and builds a ready-to-run QNX image in the current directory.

```bash
mkdir -p ~/qnxvm && cd ~/qnxvm
mkqnximage --type=qemu --arch=x86_64 --build --run=-h &   # -h: headless
mkqnximage --getip                                         # waits for boot, prints the VM's IP
```

The image has the users `root`, `qnxuser` and `user1`…`user6`; each password is the same as the user name. Check that you can log in:

```bash
ssh root@<vm-ip> uname -a      # should print QNX and the 8.0 release
```

Tip: rebuild the image with `--ssh-ident=<your ssh key>` (see `mkqnximage --help`) so ssh doesn't ask for a password every time.

## 5. Build the Linux-style daemon (and watch it fail)

`examples/broken-sensor/sensor.c` is a small daemon written the way most Linux code is: `<sys/sysinfo.h>`, `get_nprocs()`, `-lrt -lpthread`, sockets without `-lsocket`, and a Neutrino kernel call without its header.

```bash
cd ~/qnx-build-doctor
qbd run --cwd examples/broken-sensor -- make
```

Build Doctor runs `make`, parses every compiler and linker line, and explains each failure in QNX terms. The first stop is:

```
sys/sysinfo.h: No such file or directory
→ Linux-only header. On QNX read the CPU count from _syspage_ptr->num_cpu ...
```

This one needs a human decision, so fix it yourself. Replace the `sysinfo` block in `sensor.c`:

```c
#include <sys/syspage.h>
#include <time.h>
...
    struct timespec up;
    clock_gettime(CLOCK_MONOTONIC, &up);
    printf("cpus=%d uptime=%ld\n", _syspage_ptr->num_cpu, (long)up.tv_sec);
```

and delete `#include <sys/sysinfo.h>`.

## 6. Let Build Doctor fix the rest

```bash
qbd run --fix --cwd examples/broken-sensor -- make
```

Now every remaining error has a safe, mechanical fix, so Build Doctor applies them and rebuilds until the build passes:

| Error | What QNX Build Doctor did | Why |
|---|---|---|
| `implicit declaration of 'ThreadCtl'` | added `#include <sys/neutrino.h>` | Neutrino kernel calls live there |
| `cannot find -lrt`, `-lpthread` | removed the flags | on QNX these functions are in libc |
| `undefined reference to 'socket'` | added `-lsocket` | QNX keeps BSD sockets in libsocket |
| `undefined reference to 'sqrt'` | added `-lm` | math library |

Every edited file keeps a `.qbd.bak` copy, and the report shows the diff of each round. Check the result is a QNX binary:

```bash
file examples/broken-sensor/sensor     # an x86-64 ELF executable built for QNX
```

## 7. Run it on the target

```bash
qbd target qnxuser@<vm-ip> examples/broken-sensor/sensor
```

`qbd target` copies the binary to `/tmp` on the VM, runs it, stops it after `--seconds` if it keeps running, reads `slog2info`, and explains what went wrong. As `qnxuser` you get:

```
ThreadCtl(_NTO_TCTL_IO): Operation not permitted
→ Process lacks the I/O privilege ability.
  QNX 8.0 gates hardware access behind procmgr abilities ...
```

QNX doesn't treat "root vs. not root" as all-or-nothing: each privileged operation has an **ability**. Either run as root:

```bash
qbd target root@<vm-ip> examples/broken-sensor/sensor
```

or, better for a real daemon, keep just the I/O ability before dropping root (see `procmgr_ability()` in the QNX docs):

```c
procmgr_ability(0, PROCMGR_ADN_NONROOT | PROCMGR_AOP_ALLOW | PROCMGR_AID_IO, PROCMGR_AID_EOL);
```

## 8. When it crashes

If the program dies on a signal, `qbd target` says which one and how to debug it on QNX: start `dumper` on the target so a core file is written to `/var/dumps`, copy it back, and open it with `ntox86_64-gdb <binary> <core>`. If the runtime linker can't find a shared library, you get the missing name and how to add it to the image.

## 9. Use it in CI or from the browser

```bash
make 2>&1 | qbd analyze - --json        # non-zero exit when errors remain
qbd serve                               # http://127.0.0.1:8765: paste a log, or "Run on target"
```

Set `ANTHROPIC_API_KEY` to have errors that no rule explains triaged by Claude. AI suggestions are labelled and never applied automatically.

## What you learned

- `qcc -V<variant>` selects the QNX target; `qnxsdp-env.sh` must be loaded in every shell.
- Common Linux → QNX differences: no librt/libpthread, sockets need `-lsocket`, Linux-only headers have QNX equivalents (`_syspage_ptr`, `CLOCK_MONOTONIC`).
- `mkqnximage` gives you a QNX 8.0 VM in one command; `slog2info` is the system log.
- QNX privileges are fine-grained **procmgr abilities**, not just root.
