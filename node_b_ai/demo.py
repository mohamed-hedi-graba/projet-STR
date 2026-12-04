"""Rejoue les quatre cas de la personne 1 et mesure le RTT TCP A↔B."""

import argparse
import json
import socket
import time
from uuid import uuid4

from .predictor import NODE_DIR, timing_summary_ms
from .server import DEFAULT_PORT, MAX_MESSAGE_BYTES, encode_message


def replay(address, repeats):
    scenarios = json.loads((NODE_DIR / "scenarios.json").read_text(encoding="utf-8"))
    run_id = uuid4().hex[:12]
    first_results = []
    durations = []
    with socket.create_connection(address, timeout=3) as connection, connection.makefile("rb") as replies:
        for iteration in range(repeats):
            for scenario in scenarios:
                case = scenario["case"]
                request_id = f"{case}-{run_id}-{iteration}"
                message = {
                    "id": request_id, "type": "FLIGHT_DELAY", "origin": "A",
                    "timestamp_ns": time.monotonic_ns(), "payload": scenario["payload"],
                }
                data = encode_message(message)
                started = time.perf_counter_ns()
                connection.sendall(data)
                raw = replies.readline(MAX_MESSAGE_BYTES + 1)
                durations.append(time.perf_counter_ns() - started)
                if len(raw) > MAX_MESSAGE_BYTES or not raw.endswith(b"\n"):
                    raise RuntimeError(f"Réponse TCP manquante ou incomplète pour {case}")
                result = json.loads(raw)
                if result["id"] != request_id or result["type"] != "RISK_RESULT":
                    raise RuntimeError(f"Réponse inattendue pour {case} : {result}")
                if iteration == 0:
                    first_results.append({"case": case, **result["payload"]})
    return {"cases": first_results, "rtt_ms": timing_summary_ms(durations)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--repeat", type=int, default=1, help="nombre de passages des quatre cas")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat doit être supérieur ou égal à 1")
    try:
        result = replay((args.host, args.port), args.repeat)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"Démonstration : {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
