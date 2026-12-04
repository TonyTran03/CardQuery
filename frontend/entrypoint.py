"""One container for the search page and the traffic simulator.

Replaces the former `frontend` + one-shot `simulator` services:

* gunicorn serves the Flask page on 0.0.0.0:5000 (unchanged);
* once, in the background, the simulator sends the initial normal-traffic batch to the API and
  stores the labelled logs in PostgreSQL. Disable with SIMULATOR_AUTORUN=0.

Later runs (for example drift traffic) use the same module inside the running container:

    docker compose exec frontend python -m monitoring.simulator --mode drift --count 100

A failing or finished simulator never stops the page.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading

GUNICORN = ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "30", "frontend.app:app"]

_children: list[subprocess.Popen] = []


def _forward(signum, _frame) -> None:
    for child in _children:
        if child.poll() is None:
            child.send_signal(signum)


def main() -> int:
    server = subprocess.Popen(GUNICORN)
    _children.append(server)
    signal.signal(signal.SIGTERM, _forward)
    signal.signal(signal.SIGINT, _forward)

    if os.environ.get("SIMULATOR_AUTORUN", "1") == "1":
        simulator = subprocess.Popen([
            sys.executable, "-m", "monitoring.simulator",
            "--mode", os.environ.get("SIMULATOR_INITIAL_MODE", "normal"),
            "--count", os.environ.get("SIMULATOR_INITIAL_COUNT", "100"),
        ])
        _children.append(simulator)

        def report() -> None:  # also reaps the finished child
            print(f"[frontend] initial simulator run exited with code {simulator.wait()}", flush=True)

        threading.Thread(target=report, daemon=True).start()

    return server.wait()


if __name__ == "__main__":
    sys.exit(main())
