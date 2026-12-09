"""A stand-in for ssh/scp to a QNX 8.0 target, used only by the tests.

Invoked as ``mock_target.py scp ...`` or ``mock_target.py ssh ...``. The
scenario comes from QBD_MOCK_SCENARIO: daemon | crash | nolib | eperm | down.
Output formats follow the QNX target: ksh status 128+signal, slog2info columns,
and the runtime linker's "Could not load library" message.
"""

import os
import shutil
import sys

tool, args = sys.argv[1], sys.argv[2:]
scenario = os.environ.get("QBD_MOCK_SCENARIO", "daemon")
root = os.environ["QBD_MOCK_ROOT"]

if scenario == "down":
    print("ssh: connect to host 10.0.2.15 port 22: Connection refused")
    sys.exit(255)

if tool == "scp":
    local, remote = args[-2], args[-1]
    shutil.copy(local, os.path.join(root, os.path.basename(remote.split(":", 1)[1])))
    sys.exit(0)

script = args[-1]
if script == "slog2info":
    print("Jan 01 00:00:01.004              slogger2.4099                    slogger2  4  started")
    if scenario == "eperm":
        print("Jan 01 00:00:09.871                 sensor.86034                    sensor*  2  ThreadCtl(_NTO_TCTL_IO) failed: Operation not permitted")
        print("Jan 01 00:00:09.950                 sensor.86034                    sensor*  3  falling back to polling")
    print("Jan 01 00:00:10.100                  telem.86040                     telem   1  malloc: ENOMEM while allocating ring buffer")
    sys.exit(0)

assert "__QBD_EXIT=" in script and "chmod +x /tmp/sensor" in script, script
if scenario == "daemon":
    print('{"cpus":2,"procs":31,"free_mb":412}\n{"cpus":2,"procs":31,"free_mb":412}\n\n__QBD_EXIT=running')
elif scenario == "crash":
    print("sensor: starting\nMemory fault (core dumped)\n\n__QBD_EXIT=139")
elif scenario == "nolib":
    print("ldd:FATAL: Could not load library libsensorhal.so.1\n\n__QBD_EXIT=1")
elif scenario == "eperm":
    print("sensor: started\n\n__QBD_EXIT=0")
