# Codelab: Port a Linux sensor daemon to QNX 8.0 and run it in QEMU

**Time:** about 45 minutes · **Level:** you know C and a Linux shell; no QNX experience needed
**You will:** build Linux-style C code with the QNX 8.0 toolchain, let QNX Build Doctor explain and fix the porting errors, boot a QNX 8.0 virtual machine, and run and debug the daemon on it.

> The outputs below were captured with QNX SDP 8.0 (qcc 12.2.0) on Ubuntu 24.04 under WSL2 on Windows 11, with a QNX 8.0 x86_64 QEMU target.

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

`qbd env` checks `QNX_HOST`, `QNX_TARGET`, `qcc` and `mkqnximage`. Fix anything it reports before going on: it is almost always a shell where step 2 wasn't run. A working setup looks like this:

```
QNX_HOST    /home/you/qnx800/host/linux/x86_64
QNX_TARGET  /home/you/qnx800/target/qnx
qcc         /home/you/qnx800/host/linux/x86_64/usr/bin/qcc
mkqnximage  /home/you/qnx800/host/common/bin/mkqnximage
variants    gcc_ntoaarch64le, gcc_ntoaarch64le_cxx, gcc_ntoaarch64le_gpp, gcc_ntox86_64 (default), gcc_ntox86_64_cxx, gcc_ntox86_64_gpp
OK: ready to build for QNX 8.0
```

If Software Center says `Cannot find com.qnx.qnx800` or `License key is not activated`, the license isn't ready yet: in the myQNX License Manager click **Accept License** and deploy it to your own email, then run `qnxsoftwarecenter_clt -syncLicenseKeys` and `-activateLicenseKey <key>` (with your myQNX login) before installing.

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

You should see `QNX noname 8.0.0 ... x86pc x86_64`.

Tip: build the image with `--ssh-ident=$HOME/.ssh/id_ed25519.pub` so ssh doesn't ask for a password every time. The key is installed for `root` only; for step 7 copy it to `qnxuser` too:

```bash
ssh root@<vm-ip> 'mkdir -p /data/home/qnxuser/.ssh && cp /data/home/root/.ssh/authorized_keys /data/home/qnxuser/.ssh/ && chown -R qnxuser /data/home/qnxuser/.ssh'
```

### On Windows (WSL2)

The steps above work in WSL2 Ubuntu (KVM is available there on Windows 11), with two catches in `mkqnximage --run`:

1. **The VM gets no IP.** `--run` starts `dnsmasq` on the `br0` bridge, but it also tries to bind WSL's DNS address and fails with `failed to create listening socket for 10.255.255.254: Address already in use`. The VM boots, but nobody answers its DHCP request. Start the DHCP server yourself without DNS:

   ```bash
   sudo dnsmasq --interface=br0 --bind-interfaces --except-interface=lo --port=0 --dhcp-range=172.31.1.2,172.31.1.254
   ```

2. **The VM disappears.** `--run` starts QEMU in the background and returns, so QEMU is killed when that WSL shell closes. Copy the `QEMU Command:` line that `--run` prints and run it in a terminal you keep open (or as a systemd unit), with `-display none` instead of `-nographic`.

`mkqnximage --getip` reads the address from the VM's console log; with the DHCP server above it is `172.31.1.x`.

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

Now every remaining error has a safe, mechanical fix, so Build Doctor applies them and rebuilds until the build passes. The toolchain stops at the first stage that fails, so each fix uncovers the next error, one build per row:

| Build | Error from qcc / ld | What QNX Build Doctor did | Why |
|---|---|---|---|
| 1 | `'_NTO_TCTL_IO' undeclared`, `implicit declaration of function 'ThreadCtl'` | added `#include <sys/neutrino.h>` | Neutrino kernel calls live there |
| 2 | `x86_64-pc-nto-qnx8.0.0-ld: cannot find -lrt`, `-lpthread` | removed the flags | on QNX these functions are in libc |
| 3 | `undefined reference to 'socket'`, `'sendto'` | added `-lsocket` | QNX keeps BSD sockets in libsocket |
| 4 | | | build passes |

The report ends with `PASS after 4 round(s)` and `Build is clean for QNX 8.0.` (`--rounds` defaults to 5; raise it for code with more stages to get through.)

Every edited file keeps a `.qbd.bak` copy, and the report shows the diff of each round. Check the result is a QNX binary:

```bash
file examples/broken-sensor/sensor
# sensor: ELF 64-bit LSB pie executable, x86-64, ... interpreter /usr/lib/ldqnx-64.so.2
```

`ldqnx-64.so.2` is the QNX runtime linker, so this binary is for QNX, not Linux.

## 7. Run it on the target

```bash
qbd target qnxuser@<vm-ip> examples/broken-sensor/sensor
```

`qbd target` copies the binary to `/tmp` on the VM, runs it, stops it after `--seconds` if it keeps running, reads `slog2info`, and explains what went wrong. As `qnxuser` you get:

```
# Target run: `examples/broken-sensor/sensor` on `qnxuser@172.31.1.42`

Exit status **0**

## Output
ThreadCtl(_NTO_TCTL_IO): Operation not permitted
cpus=2 uptime=1458

## Diagnosis: 1 known issue(s), 0 slog2 entries from this process

### Process lacks the I/O privilege ability
QNX 8.0 gates hardware access behind procmgr abilities. A non-root process (or one that
dropped abilities) gets EPERM from ThreadCtl(_NTO_TCTL_IO), InterruptAttach() or mmap_device_memory().
```

Here the error came from the program's own `perror()` output; a daemon that logs through slog2 is diagnosed from `slog2info` the same way.

QNX doesn't treat "root vs. not root" as all-or-nothing: each privileged operation has an **ability**. Either run as root:

```bash
qbd target root@<vm-ip> examples/broken-sensor/sensor
# Output: cpus=2 uptime=1460 ... Runs cleanly on QNX.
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
