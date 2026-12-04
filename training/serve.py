"""One container for MLflow and the startup training bootstrap.

Replaces the former `mlflow` + one-shot `training` services (they already shared an image):

1. start the MLflow server with the same flags the standalone service used;
2. wait until it answers /health;
3. run `python -m api.bootstrap` - reuse the pinned registered model, or train and register
   one - which writes artifacts/active_model.json;
4. keep serving MLflow. The Compose healthcheck turns healthy only once the manifest exists,
   and the API waits for that.

If MLflow or the bootstrap fails the container exits non-zero with the reason in its logs.
Written in Python (not shell) so Windows line endings cannot break it inside the container.
"""

from __future__ import annotations

import signal
import subprocess
import sys
import time
from urllib.request import urlopen

HEALTH_URL = "http://localhost:5000/health"
MLFLOW_COMMAND = [
    "mlflow", "server",
    "--backend-store-uri", "sqlite:////mlflow/mlflow.db",
    "--serve-artifacts", "--artifacts-destination", "/mlflow/artifacts",
    "--host", "0.0.0.0", "--port", "5000",
    "--allowed-hosts", "mlflow:5000,localhost:*,127.0.0.1:*",
]

_children: list[subprocess.Popen] = []


def _stop(signum, _frame) -> None:
    for child in _children:
        if child.poll() is None:
            child.terminate()


def wait_until_healthy(server: subprocess.Popen, timeout: float = 180.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"MLflow server exited early with code {server.returncode}")
        try:
            urlopen(HEALTH_URL, timeout=2).close()
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError(f"MLflow did not become healthy within {timeout:.0f}s")


def main() -> int:
    server = subprocess.Popen(MLFLOW_COMMAND)
    _children.append(server)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    try:
        wait_until_healthy(server)
        bootstrap = subprocess.Popen([sys.executable, "-m", "api.bootstrap"])
        _children.append(bootstrap)
        if bootstrap.wait() != 0:
            raise RuntimeError(f"api.bootstrap failed with code {bootstrap.returncode}")
    except RuntimeError as exc:
        print(f"[mlflow] startup failed: {exc}", file=sys.stderr, flush=True)
        _stop(signal.SIGTERM, None)
        server.wait()
        return 1

    print("[mlflow] server ready and active model published", flush=True)
    return server.wait()


if __name__ == "__main__":
    sys.exit(main())
