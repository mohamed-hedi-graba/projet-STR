"""Multi-threaded TCP NDJSON server entrypoint for Node B."""

from __future__ import annotations

import argparse
import os
import signal
import socket
import socketserver
import sys
import threading
from pathlib import Path
from typing import Any

from node_b.service.engine import NodeBEngine
from node_b.service.protocol import (
    MAX_FRAME_BYTES,
    FrameTooLargeError,
    NdjsonLineReader,
    ServiceError,
    decode_request,
    encode_frame,
    error_payload,
)


DEFAULT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BUNDLE_DIR = Path(
    os.environ.get("NODE_B_BUNDLE_DIR", DEFAULT_ROOT / "artifacts" / "node_b" / "phase25" / "phase25")
)
DEFAULT_CONFIGS_DIR = Path(
    os.environ.get("NODE_B_CONFIGS_DIR", DEFAULT_ROOT / "configs" / "airports")
)


class _RequestHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        sock: socket.socket = self.request
        server: NodeBTcpServer = self.server  # type: ignore[assignment]
        sock.settimeout(server.socket_timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        reader = NdjsonLineReader(sock, max_frame_bytes=MAX_FRAME_BYTES)
        while not server.stopping.is_set():
            try:
                line = reader.read_line()
            except FrameTooLargeError as err:
                self._send_safe(sock, error_payload(err))
                return
            except TimeoutError:
                return
            except OSError:
                return

            if line is None:
                return
            if not line.strip():
                continue

            req_id: str | None = None
            try:
                payload = decode_request(line)
                if isinstance(payload.get("request_id"), str):
                    req_id = payload["request_id"]
                response = server.engine.handle_message(payload)
            except ServiceError as err:
                response = error_payload(err)
            except Exception as exc:  # pragma: no cover - defensive guard
                response = error_payload(ServiceError(f"Unexpected server error: {exc}", request_id=req_id))

            if not self._send_safe(sock, response):
                return

    @staticmethod
    def _send_safe(sock: socket.socket, payload: dict[str, Any]) -> bool:
        try:
            sock.sendall(encode_frame(payload))
            return True
        except OSError:
            return False


class NodeBTcpServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(
        self,
        server_address: tuple[str, int],
        engine: NodeBEngine,
        *,
        socket_timeout: float = 10.0,
    ) -> None:
        self.engine = engine
        self.socket_timeout = float(socket_timeout)
        self.stopping = threading.Event()
        super().__init__(server_address, _RequestHandler)


def build_server(
    *,
    host: str = "127.0.0.1",
    port: int = 9102,
    bundle_dir: Path = DEFAULT_BUNDLE_DIR,
    configs_dir: Path = DEFAULT_CONFIGS_DIR,
    socket_timeout: float = 10.0,
) -> NodeBTcpServer:
    engine = NodeBEngine.from_paths(bundle_dir=bundle_dir, configs_dir=configs_dir)
    return NodeBTcpServer((host, port), engine, socket_timeout=socket_timeout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9102)
    parser.add_argument("--bundle-dir", type=Path, default=DEFAULT_BUNDLE_DIR)
    parser.add_argument("--configs-dir", type=Path, default=DEFAULT_CONFIGS_DIR)
    parser.add_argument("--socket-timeout", type=float, default=10.0)
    args = parser.parse_args(argv)

    server = build_server(
        host=args.host,
        port=args.port,
        bundle_dir=args.bundle_dir,
        configs_dir=args.configs_dir,
        socket_timeout=args.socket_timeout,
    )
    stop_event = threading.Event()

    def _signal_handler(_signum: int, _frame: Any) -> None:
        server.stopping.set()
        stop_event.set()

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    bind_host, bind_port = server.server_address[:2]
    health = server.engine.health(request_id="startup")
    print(
        f"Node B TCP server listening on {bind_host}:{bind_port} "
        f"(model={health['model_version']}, airports={health['airport_configs']})",
        file=sys.stdout,
        flush=True,
    )

    try:
        while not stop_event.is_set():
            stop_event.wait(timeout=0.5)
    finally:
        server.stopping.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
