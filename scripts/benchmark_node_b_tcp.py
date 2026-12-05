"""Concurrent TCP load benchmark for Node B (16 clients, 5,000 mixed requests)."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from node_b.client import NodeBClient
from node_b.server import build_server


ROOT = Path(__file__).resolve().parent.parent
BUNDLE_DIR = ROOT / "artifacts" / "node_b" / "phase25" / "phase25"
CONFIGS_DIR = ROOT / "configs" / "airports"
OUT_PATH = ROOT / "experiments" / "node_b_ai" / "tcp_load_benchmark.json"


def _make_cases() -> list[dict]:
    cases = [
        # predep D2D
        {
            "type": "PREDICT",
            "airport_code": "ATL",
            "transfer_type": "D2D",
            "arrival_concourse": "A",
            "departure_concourse": "D",
            "scheduled_layover_min": 50.0,
            "policy_mode": "physical",
            "inbound": {
                "origin": "ORD", "op_unique_carrier": "DL", "distance": 606, "crs_elapsed_time": 118,
                "crs_dep_hour": 9, "crs_arr_hour": 11, "month": 7, "day_of_week": 4,
            },
            "outbound": {
                "dest": "MIA", "op_unique_carrier": "DL", "distance": 594, "crs_dep_hour": 12,
                "month": 7, "day_of_week": 4,
            },
        },
        # postdep D2D
        {
            "type": "PREDICT",
            "airport_code": "ATL",
            "transfer_type": "D2D",
            "arrival_concourse": "T",
            "departure_concourse": "C",
            "scheduled_layover_min": 45.0,
            "policy_mode": "physical",
            "inbound": {
                "origin": "DFW", "op_unique_carrier": "DL", "distance": 731, "crs_elapsed_time": 135,
                "crs_dep_hour": 14, "crs_arr_hour": 17, "month": 7, "day_of_week": 5, "dep_delay": 18.0,
            },
            "outbound": {
                "dest": "BOS", "op_unique_carrier": "DL", "distance": 946, "crs_dep_hour": 18,
                "month": 7, "day_of_week": 5,
            },
        },
        # predep I2D
        {
            "type": "PREDICT",
            "airport_code": "ATL",
            "transfer_type": "I2D",
            "arrival_concourse": "E",
            "departure_concourse": "B",
            "scheduled_layover_min": 90.0,
            "policy_mode": "physical",
            "inbound": {
                "origin": "JFK", "op_unique_carrier": "DL", "distance": 760, "crs_elapsed_time": 150,
                "crs_dep_hour": 13, "crs_arr_hour": 16, "month": 7, "day_of_week": 5,
            },
            "outbound": {
                "dest": "LAX", "op_unique_carrier": "DL", "distance": 1946, "crs_dep_hour": 17,
                "month": 7, "day_of_week": 5,
            },
        },
        # postdep I2D
        {
            "type": "PREDICT",
            "airport_code": "ATL",
            "transfer_type": "I2D",
            "arrival_concourse": "F",
            "departure_concourse": "A",
            "scheduled_layover_min": 80.0,
            "policy_mode": "conservative",
            "inbound": {
                "origin": "MIA", "op_unique_carrier": "DL", "distance": 594, "crs_elapsed_time": 120,
                "crs_dep_hour": 15, "crs_arr_hour": 17, "month": 7, "day_of_week": 6, "dep_delay": 22.0,
            },
            "outbound": {
                "dest": "SFO", "op_unique_carrier": "DL", "distance": 2139, "crs_dep_hour": 18,
                "month": 7, "day_of_week": 6,
            },
        },
    ]
    return cases


def main() -> None:
    server = build_server(host="127.0.0.1", port=0, bundle_dir=BUNDLE_DIR, configs_dir=CONFIGS_DIR)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()

    n_clients = 16
    total_requests = 5000
    base = total_requests // n_clients
    rem = total_requests % n_clients
    counts = [base + (1 if i < rem else 0) for i in range(n_clients)]
    cases = _make_cases()

    def worker(worker_id: int, n_reqs: int) -> tuple[list[float], int]:
        latencies_ms: list[float] = []
        errors = 0
        with NodeBClient("127.0.0.1", port, timeout=10.0) as client:
            for k in range(n_reqs):
                msg = dict(cases[(worker_id + k) % len(cases)])
                msg["request_id"] = f"w{worker_id}-{k}"
                t0 = time.perf_counter_ns()
                resp = client.request(msg)
                dt_ms = (time.perf_counter_ns() - t0) / 1_000_000
                latencies_ms.append(dt_ms)
                if resp.get("type") != "PREDICT_RESULT":
                    errors += 1
        return latencies_ms, errors

    try:
        # Quick warmup connection
        with NodeBClient("127.0.0.1", port) as c:
            assert c.health()["status"] == "ok"

        t_start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=n_clients) as pool:
            futures = [pool.submit(worker, wid, counts[wid]) for wid in range(n_clients)]
            results = [f.result() for f in futures]
        wall_s = time.perf_counter() - t_start

        all_lat = np.array([lat for lats, _ in results for lat in lats], dtype=np.float64)
        total_errors = sum(err for _, err in results)
        p50, p95, p99 = np.percentile(all_lat, [50, 95, 99])
        summary = {
            "concurrent_clients": n_clients,
            "total_requests": int(len(all_lat)),
            "errors": int(total_errors),
            "error_rate": float(total_errors / len(all_lat)),
            "wall_seconds": round(wall_s, 3),
            "throughput_req_per_sec": round(len(all_lat) / wall_s, 1),
            "client_latency_ms": {
                "min": round(float(all_lat.min()), 3),
                "p50": round(float(p50), 3),
                "p95": round(float(p95), 3),
                "p99": round(float(p99), 3),
                "max": round(float(all_lat.max()), 3),
            },
            "sla_budget_ms": 200.0,
            "sla_met": bool(all_lat.max() < 200.0 and total_errors == 0),
        }
        OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        OUT_PATH.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, indent=2))
    finally:
        server.stopping.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


if __name__ == "__main__":
    main()
