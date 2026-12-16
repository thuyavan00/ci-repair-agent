"""PID 1 for sandbox containers: idles and reaps orphaned processes.

`sleep infinity` as PID 1 never reaps, so processes killed after a command
(e.g. a fork bomb's children) stay as zombies and keep holding PIDs.
PID 1 ignores SIGKILL sent from inside the container, so `kill -9 -1` is safe.
"""
import os
import time

while True:
    try:
        os.wait()
    except ChildProcessError:
        time.sleep(1)
