import os
import signal


def run(payload, progress):
    # SIGKILL, not os.abort(): an uncatchable crash that does not open the macOS "quit unexpectedly" dialog on dev machines
    os.kill(os.getpid(), signal.SIGKILL)
