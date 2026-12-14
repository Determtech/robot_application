#!/usr/bin/env python
"""Serve an openpi JAX checkpoint on the GB10 GPU. Same options as openpi's scripts/serve_policy.py. Moves nothing.

    JAX_PLATFORMS=cuda XLA_PYTHON_CLIENT_PREALLOCATE=false \\
    .venv-openpi/bin/python scripts/serve_openpi.py --port=8001 \\
        --default-prompt="Grab all the cups on the table then put them into the box" \\
        policy:checkpoint --policy.config=pi05_so101_tableclean \\
        --policy.dir=models/coffee_run_29999/29999

Port 8000 belongs to room-map. A client sends {"images": {"cam_head", "cam_right_wrist"} (HWC uint8 RGB),
"state": 6 joint angles} and gets {"actions": [50, 6]}, absolute joint angles.

What this adds to serve_policy.py, without editing openpi:
  - the training config comes from OPENPI_CONFIG (default: config.py in this repository)
  - the newer orbax that JAX 0.10 needs wraps the checkpoint metadata; it is unwrapped here
  - one prediction before serving, so the first client does not wait for compilation
  - it listens on this machine only, unless OPENPI_HOST says otherwise

.venv-openpi (Python 3.11) exists because openpi's own JAX 0.5.3 crashes on this GPU: jax[cuda13]==0.10.2,
orbax-checkpoint==0.11.33, flax 0.12, transformers==4.53.2, huggingface-hub<1, datasets==3.6.0, jaxtyping==0.2.36,
beartype==0.19.0, and openpi, openpi-client and openpi's pinned lerobot installed with --no-deps.
"""

import importlib.util
import os
import runpy
import socket
import sys
from pathlib import Path

import numpy as np
import openpi.training
import orbax.checkpoint as ocp

ROOT = Path(__file__).resolve().parents[1]
OPENPI = Path(os.environ.get("OPENPI_DIR", "~/determ/openpi")).expanduser()
CONFIG = Path(os.environ.get("OPENPI_CONFIG", ROOT / "config.py"))


HOST = os.environ.get("OPENPI_HOST", "127.0.0.1")


def require_free_port(argv: list[str]) -> None:
    """Fail now rather than after loading the model."""
    port = 8000  # serve_policy.py's default
    for i, arg in enumerate(argv):
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
        elif arg == "--port" and i + 1 < len(argv):
            port = int(argv[i + 1])
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError as e:
            sys.exit(f"cannot listen on {HOST}:{port} ({e.strerror}); is a server already running there?")


def use_training_config(path: Path) -> None:
    spec = importlib.util.spec_from_file_location("openpi.training.config", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["openpi.training.config"] = openpi.training.config = module
    spec.loader.exec_module(module)


def unwrap_checkpoint_metadata() -> None:
    original = ocp.PyTreeCheckpointer.metadata

    def metadata(self, directory):
        result = original(self, directory)
        result = getattr(result, "item_metadata", result)
        return getattr(result, "tree", result)

    ocp.PyTreeCheckpointer.metadata = metadata


def warm_up_and_listen_locally() -> None:
    from openpi.serving import websocket_policy_server

    class Server(websocket_policy_server.WebsocketPolicyServer):
        def __init__(self, policy, host="", port=None, metadata=None):
            super().__init__(policy, HOST, port, metadata)

        def serve_forever(self):
            black = np.zeros((480, 640, 3), dtype=np.uint8)
            self._policy.infer({
                "images": {"cam_head": black, "cam_right_wrist": black},
                "state": np.zeros(6),
                "prompt": "warm up",
            })
            print(f"READY on {self._host}:{self._port}", flush=True)
            super().serve_forever()

    websocket_policy_server.WebsocketPolicyServer = Server


if __name__ == "__main__":
    require_free_port(sys.argv[1:])
    if not CONFIG.is_file():
        sys.exit(f"training config not found: {CONFIG} (set OPENPI_CONFIG)")
    use_training_config(CONFIG)
    unwrap_checkpoint_metadata()
    warm_up_and_listen_locally()
    sys.argv[0] = str(OPENPI / "scripts/serve_policy.py")
    runpy.run_path(sys.argv[0], run_name="__main__")
