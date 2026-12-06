"""Reference Python TCP NDJSON client for Node B."""

from __future__ import annotations

import json
import socket
import uuid
from typing import Any

from node_b.service.protocol import MAX_FRAME_BYTES, NdjsonLineReader, encode_frame


class NodeBClient:
    """Persistent TCP NDJSON client for Node B health and risk prediction calls."""

    def __init__(self, host: str = "127.0.0.1", port: int = 9102, timeout: float = 10.0) -> None:
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._reader: NdjsonLineReader | None = None

    def connect(self) -> "NodeBClient":
        if self._sock is None:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            self._sock = sock
            self._reader = NdjsonLineReader(sock, max_frame_bytes=MAX_FRAME_BYTES)
        return self

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None
                self._reader = None

    def __enter__(self) -> "NodeBClient":
        return self.connect()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def send_raw(self, raw_bytes: bytes) -> dict[str, Any]:
        if self._sock is None or self._reader is None:
            self.connect()
        assert self._sock is not None and self._reader is not None
        self._sock.sendall(raw_bytes)
        line = self._reader.read_line()
        if line is None:
            raise ConnectionError("Server closed connection without sending a response")
        return json.loads(line.decode("utf-8"))

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.send_raw(encode_frame(payload))

    def health(self, request_id: str | None = None) -> dict[str, Any]:
        return self.request({"type": "HEALTH", "request_id": request_id or f"health-{uuid.uuid4().hex[:8]}"})

    def ping(self, request_id: str | None = None) -> dict[str, Any]:
        return self.request({"type": "PING", "request_id": request_id or f"ping-{uuid.uuid4().hex[:8]}"})

    def predict(
        self,
        *,
        airport_code: str,
        transfer_type: str,
        arrival_concourse: str,
        departure_concourse: str,
        scheduled_layover_min: float,
        inbound: dict[str, Any],
        outbound: dict[str, Any],
        checkpoint: dict[str, Any] | None = None,
        serving_mode: str | None = None,
        policy_mode: str = "physical",
        request_id: str | None = None,
    ) -> dict[str, Any]:
        msg: dict[str, Any] = {
            "type": "PREDICT",
            "request_id": request_id or f"req-{uuid.uuid4().hex[:12]}",
            "airport_code": airport_code,
            "transfer_type": transfer_type,
            "arrival_concourse": arrival_concourse,
            "departure_concourse": departure_concourse,
            "scheduled_layover_min": scheduled_layover_min,
            "inbound": inbound,
            "outbound": outbound,
            "policy_mode": policy_mode,
        }
        if checkpoint is not None:
            msg["checkpoint"] = checkpoint
        if serving_mode is not None:
            msg["serving_mode"] = serving_mode
        return self.request(msg)
