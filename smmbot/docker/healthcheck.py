"""Docker healthcheck: the heartbeat worker touches data/heartbeat every 30 seconds."""

import os
import sys
import time

path = os.path.join(os.environ.get("DATA_DIR", "/app/data"), "heartbeat")
try:
    age = time.time() - os.path.getmtime(path)
except OSError:
    print("no heartbeat file yet")
    sys.exit(1)
if age > 120:
    print(f"heartbeat is {age:.0f}s old")
    sys.exit(1)
print(f"ok ({age:.0f}s)")
