"""Rejoue les quatre cas et mesure A↔B, C↔B ou A→B→C via TCP."""

import argparse
import json
import socket
import time
from contextlib import nullcontext
from uuid import uuid4

from .predictor import NODE_DIR, timing_summary_ms
from .server import DEFAULT_PORT, MAX_MESSAGE_BYTES, encode_message


def replay(address, repeats, origin="A", receiver=None):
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
                    "id": request_id, "type": "FLIGHT_DELAY", "origin": origin,
                    "timestamp_ns": time.monotonic_ns(), "payload": scenario["payload"],
                }
                data = encode_message(message)
                started = time.perf_counter_ns()
                connection.sendall(data)
                if receiver is not None:
                    forwarded, _ = receiver.accept()
                    with forwarded, forwarded.makefile("rb") as messages:
                        forwarded.settimeout(3)
                        delivered = messages.readline(MAX_MESSAGE_BYTES + 1)
                        durations.append(time.perf_counter_ns() - started)
                raw = replies.readline(MAX_MESSAGE_BYTES + 1)
                if receiver is None:
                    durations.append(time.perf_counter_ns() - started)
                elif delivered != raw:
                    raise RuntimeError(f"C n'a pas reçu le même résultat que A pour {case}")
                if len(raw) > MAX_MESSAGE_BYTES or not raw.endswith(b"\n"):
                    raise RuntimeError(f"Réponse TCP manquante ou incomplète pour {case}")
                result = json.loads(raw)
                if (result["id"] != request_id or result["type"] != "RISK_RESULT"
                        or result["origin"] != "B"):
                    raise RuntimeError(f"Réponse inattendue pour {case} : {result}")
                if iteration == 0:
                    first_results.append({"case": case, **result["payload"]})
    summary = timing_summary_ms(durations)
    if receiver is None:
        return {"flow": f"{origin}↔B", "cases": first_results, "rtt_ms": summary}
    return {"flow": "A→B→C", "cases": first_results, "a_to_c_ms": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--repeat", type=int, default=1, help="nombre de passages des quatre cas")
    flow = parser.add_mutually_exclusive_group()
    flow.add_argument("--origin", choices=("A", "C"), default="A", help="nœud simulé qui appelle B")
    flow.add_argument("--receive-risk-on", type=int, metavar="PORT", help="écoute locale simulant C pour A→B→C")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat doit être supérieur ou égal à 1")
    if args.receive_risk_on is not None and not 1 <= args.receive_risk_on <= 65535:
        parser.error("--receive-risk-on doit être compris entre 1 et 65535")
    try:
        listener = nullcontext()
        if args.receive_risk_on is not None:
            listener = socket.create_server(("127.0.0.1", args.receive_risk_on))
        with listener as receiver:
            if receiver is not None:
                receiver.settimeout(3)
            result = replay((args.host, args.port), args.repeat, args.origin, receiver)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"Démonstration : {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
