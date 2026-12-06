"""NDJSON wire framing and deterministic error definitions for Node B."""

from __future__ import annotations

import json
import socket
from typing import Any


PROTOCOL_VERSION = "1.0.0"
MAX_FRAME_BYTES = 65_536


class ServiceError(Exception):
    code = "INTERNAL_ERROR"

    def __init__(self, message: str, request_id: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.request_id = request_id


class InvalidJsonError(ServiceError):
    code = "INVALID_JSON"


class FrameTooLargeError(ServiceError):
    code = "FRAME_TOO_LARGE"


class ValidationError(ServiceError):
    code = "VALIDATION_ERROR"


class UnsupportedAirportError(ServiceError):
    code = "UNSUPPORTED_AIRPORT"


class InvalidTransferRouteError(ServiceError):
    code = "INVALID_TRANSFER_ROUTE"


def encode_frame(payload: dict[str, Any]) -> bytes:
    raw = (json.dumps(payload, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > MAX_FRAME_BYTES:
        raise FrameTooLargeError(f"Encoded response exceeds {MAX_FRAME_BYTES} bytes", payload.get("request_id"))
    return raw


def error_payload(err: ServiceError) -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "ERROR",
        "request_id": err.request_id,
        "error": {
            "code": err.code,
            "message": err.message,
        },
    }


def decode_request(line: bytes) -> dict[str, Any]:
    if len(line) > MAX_FRAME_BYTES:
        raise FrameTooLargeError(f"Frame length {len(line)} exceeds max {MAX_FRAME_BYTES} bytes")
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidJsonError(f"Invalid UTF-8 frame: {exc}") from exc
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidJsonError(f"Malformed JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ValidationError("Request JSON root must be an object")
    req_id = obj.get("request_id")
    if req_id is not None and not isinstance(req_id, str):
        raise ValidationError("request_id must be a string if provided")
    return obj


class NdjsonLineReader:
    """Buffered socket line reader enforcing MAX_FRAME_BYTES across partial TCP reads."""

    def __init__(self, sock: socket.socket, max_frame_bytes: int = MAX_FRAME_BYTES) -> None:
        self._sock = sock
        self._max = max_frame_bytes
        self._buf = bytearray()

    def read_line(self) -> bytes | None:
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                line = bytes(self._buf[: nl + 1])
                del self._buf[: nl + 1]
                if len(line) > self._max:
                    raise FrameTooLargeError(f"Request frame exceeds {self._max} bytes")
                return line
            if len(self._buf) > self._max:
                self._buf.clear()
                raise FrameTooLargeError(f"Request frame exceeds {self._max} bytes without newline")
            chunk = self._sock.recv(4096)
            if not chunk:
                if self._buf:
                    trailing = bytes(self._buf)
                    self._buf.clear()
                    if len(trailing) > self._max:
                        raise FrameTooLargeError(f"Request frame exceeds {self._max} bytes")
                    return trailing
                return None
            self._buf.extend(chunk)
