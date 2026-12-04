"""Serveur TCP du nœud B (JSON UTF-8, un message par ligne)."""

import argparse
import json
import logging
import socket
import socketserver
import time
from pathlib import Path

import joblib

from .predictor import FEATURES, MODEL_PATH, read_features, risk_level, risk_probability


DEFAULT_PORT = 9102
MAX_MESSAGE_BYTES = 8192
CLIENT_IDLE_TIMEOUT_S = 10
SCHEDULER_TIMEOUT_S = 0.10
LOGGER = logging.getLogger(__name__)


def encode_message(message):
    return (json.dumps(message, ensure_ascii=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def response(request_id, event, payload):
    return {
        "id": request_id,
        "type": event,
        "origin": "B",
        "timestamp_ns": time.monotonic_ns(),
        "payload": payload,
    }


def valid_identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and bool(value.strip())


def predict_event(message, artifact):
    if not valid_identifier(message.get("id")) or not valid_identifier(message.get("origin")):
        raise ValueError("id et origin doivent être des chaînes non vides (128 caractères maximum)")
    stamp = message.get("timestamp_ns")
    if type(stamp) is not int or not 0 <= stamp < 2**63:
        raise ValueError("timestamp_ns doit être un entier positif ou nul sur 63 bits")
    if message.get("type") != "FLIGHT_DELAY":
        raise ValueError("le nœud B attend un événement FLIGHT_DELAY")
    payload = message.get("payload")
    if not isinstance(payload, dict) or not valid_identifier(payload.get("flight_id")):
        raise ValueError("payload doit inclure un flight_id non vide (128 caractères maximum)")

    features = read_features(payload)
    started = time.perf_counter_ns()
    probability = risk_probability(artifact["model"], features)
    inference_ns = time.perf_counter_ns() - started
    risk = risk_level(probability, artifact["thresholds"])
    return response(message["id"], "RISK_RESULT", {
        "flight_id": payload["flight_id"],
        "risk": probability,
        "risk_level": risk,
        "estimated_delay_min": payload["delay_min"],
        "delay_source": "FLIGHT_DELAY",
        "inference_ns": inference_ns,
    })


class PredictionHandler(socketserver.StreamRequestHandler):
    timeout = CLIENT_IDLE_TIMEOUT_S

    def handle(self):
        try:
            while raw := self.rfile.readline(MAX_MESSAGE_BYTES + 1):
                if len(raw) > MAX_MESSAGE_BYTES or not raw.endswith(b"\n"):
                    self.send_error(None, "BAD_FRAME", "ligne incomplète ou supérieure à 8192 octets")
                    return
                self.handle_message(raw)
        except (ConnectionError, TimeoutError):
            return  # Le client est parti ou n'envoie plus de données.

    def send_error(self, request_id, code, description):
        self.wfile.write(encode_message(response(request_id, "ERROR", {
            "code": code, "message": description,
        })))

    def handle_message(self, raw):
        request_id = None
        try:
            message = json.loads(raw.decode("utf-8"))
            if not isinstance(message, dict):
                raise ValueError("le message doit être un objet JSON")
            if valid_identifier(message.get("id")):
                request_id = message["id"]
            result = predict_event(message, self.server.artifact)
        except (ValueError, RecursionError) as error:
            self.send_error(request_id, "INVALID_REQUEST", str(error))
            return

        encoded = encode_message(result)
        if self.server.scheduler is not None:
            try:
                with socket.create_connection(self.server.scheduler, timeout=SCHEDULER_TIMEOUT_S) as downstream:
                    downstream.sendall(encoded)
            except OSError as error:
                LOGGER.warning("Transmission à C impossible pour %r : %s", request_id, error)
                self.send_error(request_id, "SCHEDULER_UNAVAILABLE", "transmission à C impossible")
                return
        self.wfile.write(encoded)


class PredictionServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, artifact, scheduler=None):
        self.artifact = artifact
        self.scheduler = scheduler
        super().__init__(address, PredictionHandler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--model", type=Path, default=MODEL_PATH)
    parser.add_argument("--scheduler", nargs=2, metavar=("HOST", "PORT"), help="transmet aussi les résultats à C")
    args = parser.parse_args()
    scheduler = None
    if args.scheduler:
        host, port = args.scheduler
        if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
            parser.error("le port de C doit être un entier entre 1 et 65535")
        scheduler = (host, int(port))
    if not 0 <= args.port <= 65535:
        parser.error("--port doit être compris entre 0 et 65535")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    artifact = joblib.load(args.model)
    if artifact["features"] != FEATURES:
        parser.error("l'ordre des variables du modèle exporté ne correspond pas au protocole")
    with PredictionServer((args.host, args.port), artifact, scheduler) as server:
        LOGGER.info("Nœud B prêt sur %s:%d (%s), destination C : %s", *server.server_address,
                    artifact["name"], scheduler)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            LOGGER.info("Arrêt du nœud B")


if __name__ == "__main__":
    main()
