"""End-to-end TCP integration tests for the Node B service."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from node_b.client import NodeBClient
from node_b.server import build_server
from node_b.service.protocol import MAX_FRAME_BYTES


ROOT = Path(__file__).resolve().parent.parent
BUNDLE_DIR = ROOT / "artifacts" / "node_b" / "phase25" / "phase25"
CONFIGS_DIR = ROOT / "configs" / "airports"
JFK_STUB = ROOT / "tests" / "fixtures" / "jfk_stub.json"


def _base_payload(
    *,
    request_id: str = "t-1",
    airport_code: str = "ATL",
    transfer_type: str = "D2D",
    arrival_concourse: str = "A",
    departure_concourse: str = "D",
    layover: float = 65.0,
    dep_delay: float | None = None,
    policy_mode: str = "physical",
) -> dict:
    inbound = {
        "origin": "ORD",
        "op_unique_carrier": "DL",
        "distance": 606,
        "crs_elapsed_time": 118,
        "crs_dep_hour": 9,
        "crs_arr_hour": 11,
        "month": 6,
        "day_of_week": 3,
    }
    if dep_delay is not None:
        inbound["dep_delay"] = dep_delay
    return {
        "type": "PREDICT",
        "request_id": request_id,
        "airport_code": airport_code,
        "transfer_type": transfer_type,
        "arrival_concourse": arrival_concourse,
        "departure_concourse": departure_concourse,
        "scheduled_layover_min": layover,
        "policy_mode": policy_mode,
        "inbound": inbound,
        "outbound": {
            "dest": "MIA",
            "op_unique_carrier": "DL",
            "distance": 594,
            "crs_dep_hour": 12,
            "month": 6,
            "day_of_week": 3,
        },
    }


class NodeBIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.multi_configs = Path(cls._tmpdir.name)
        shutil.copy2(CONFIGS_DIR / "schema.json", cls.multi_configs / "schema.json")
        shutil.copy2(CONFIGS_DIR / "atl.json", cls.multi_configs / "atl.json")
        shutil.copy2(JFK_STUB, cls.multi_configs / "jfk_stub.json")

        cls.server = build_server(
            host="127.0.0.1",
            port=0,
            bundle_dir=BUNDLE_DIR,
            configs_dir=cls.multi_configs,
            socket_timeout=5.0,
        )
        cls.port = cls.server.server_address[1]
        cls._thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stopping.set()
        cls.server.shutdown()
        cls.server.server_close()
        cls._thread.join(timeout=2.0)
        cls._tmpdir.cleanup()

    def test_health_and_ping(self) -> None:
        with NodeBClient("127.0.0.1", self.port) as client:
            h = client.health(request_id="h-1")
            self.assertEqual(h["type"], "HEALTH_RESULT")
            self.assertEqual(h["status"], "ok")
            self.assertEqual(h["model_version"], "phase25-lgbm-v1")
            self.assertEqual(set(h["airport_configs"]), {"ATL", "JFK"})
            self.assertIn("bts_max_flight_date", h["feature_store_as_of"])
            self.assertGreaterEqual(h["uptime_s"], 0.0)

            p = client.ping(request_id="p-1")
            self.assertEqual(p["type"], "HEALTH_RESULT")
            self.assertEqual(p["request_id"], "p-1")

    def test_valid_predep_postdep_across_d2d_d2i_i2d_and_second_airport(self) -> None:
        with NodeBClient("127.0.0.1", self.port) as client:
            # 1) D2D predep (auto-selected because dep_delay omitted)
            r1 = client.request(_base_payload(request_id="d2d-pre", transfer_type="D2D"))
            self.assertEqual(r1["type"], "PREDICT_RESULT")
            self.assertEqual(r1["serving_mode"], "predep")
            self.assertEqual(r1["policy_mode"], "physical")
            self.assertEqual(r1["config_version"], "atl-v1.0.0")
            self.assertEqual(r1["component_breakdown"]["cbp_wait"]["expected_min"], 0.0)

            # 2) D2I postdep (auto-selected because dep_delay provided)
            r2 = client.request(
                _base_payload(
                    request_id="d2i-post",
                    transfer_type="D2I",
                    arrival_concourse="B",
                    departure_concourse="F",
                    dep_delay=25.0,
                )
            )
            self.assertEqual(r2["serving_mode"], "postdep")
            self.assertEqual(r2["component_breakdown"]["boarding_cutoff"]["expected_min"], 20.0)

            # 3) I2D physical vs conservative policy consistency
            phys = client.request(
                _base_payload(
                    request_id="i2d-phys",
                    transfer_type="I2D",
                    arrival_concourse="E",
                    departure_concourse="A",
                    layover=85.0,
                    dep_delay=10.0,
                    policy_mode="physical",
                )
            )
            cons = client.request(
                _base_payload(
                    request_id="i2d-cons",
                    transfer_type="I2D",
                    arrival_concourse="E",
                    departure_concourse="A",
                    layover=85.0,
                    dep_delay=10.0,
                    policy_mode="conservative",
                )
            )
            self.assertEqual(phys["serving_mode"], "postdep")
            self.assertGreater(phys["component_breakdown"]["cbp_wait"]["p90_min"], 0.0)
            self.assertGreaterEqual(cons["miss_probability"], phys["miss_probability"])

            # 4) Second airport (JFK stub) landside D2D & I2D
            jfk_d2d = client.request(
                _base_payload(
                    request_id="jfk-d2d",
                    airport_code="JFK",
                    transfer_type="D2D",
                    arrival_concourse="T4",
                    departure_concourse="T1",
                    layover=75.0,
                )
            )
            self.assertEqual(jfk_d2d["airport_code"], "JFK")
            self.assertEqual(jfk_d2d["config_version"], "jfk-stub-v1.0.0")
            self.assertGreater(jfk_d2d["component_breakdown"]["bag_and_tsa"]["expected_min"], 0.0)

    def test_error_cases_partial_frames_and_hierarchical_fallback(self) -> None:
        # Keep an unrelated persistent client open to confirm server stability across errors
        with NodeBClient("127.0.0.1", self.port) as healthy_client:
            # Malformed JSON
            with NodeBClient("127.0.0.1", self.port) as client:
                err_json = client.send_raw(b"{not-valid-json\n")
                self.assertEqual(err_json["type"], "ERROR")
                self.assertEqual(err_json["error"]["code"], "INVALID_JSON")

                # Partial TCP frame delivered in small chunks
                raw_good = (
                    b'{"type":"PREDICT","request_id":"partial-1","airport_code":"ATL","transfer_type":"D2D",'
                    b'"arrival_concourse":"A","departure_concourse":"B","scheduled_layover_min":55,'
                    b'"inbound":{"origin":"ZZZ","op_unique_carrier":"ZZ","distance":500,"crs_elapsed_time":95,'
                    b'"crs_dep_hour":10,"crs_arr_hour":12,"month":7,"day_of_week":2},'
                    b'"outbound":{"dest":"BOS","op_unique_carrier":"ZZ","distance":946,"crs_dep_hour":13,'
                    b'"month":7,"day_of_week":2}}\n'
                )
                assert client._sock is not None and client._reader is not None
                for start in range(0, len(raw_good), 17):
                    client._sock.sendall(raw_good[start : start + 17])
                    time.sleep(0.002)
                line = client._reader.read_line()
                self.assertIsNotNone(line)
                import json

                res_partial = json.loads(line.decode("utf-8"))
                self.assertEqual(res_partial["type"], "PREDICT_RESULT")
                self.assertEqual(res_partial["request_id"], "partial-1")

                # Invalid I2D arrival concourse (ATL Concourse A has no CBP)
                err_route = client.request(
                    _base_payload(
                        request_id="bad-route",
                        transfer_type="I2D",
                        arrival_concourse="A",
                        departure_concourse="B",
                    )
                )
                self.assertEqual(err_route["type"], "ERROR")
                self.assertEqual(err_route["error"]["code"], "INVALID_TRANSFER_ROUTE")

                # Unknown airport
                err_airport = client.request(_base_payload(request_id="bad-apt", airport_code="XYZ"))
                self.assertEqual(err_airport["error"]["code"], "UNSUPPORTED_AIRPORT")

                # Explicit postdep without dep_delay
                bad_mode = _base_payload(request_id="bad-mode")
                bad_mode["serving_mode"] = "postdep"
                err_mode = client.request(bad_mode)
                self.assertEqual(err_mode["error"]["code"], "VALIDATION_ERROR")

            # Oversized payload (> 64 KB) on a separate socket
            with socket.create_connection(("127.0.0.1", self.port), timeout=5.0) as bad_sock:
                oversized = b'{"type":"PING","pad":"' + (b"x" * (MAX_FRAME_BYTES + 128)) + b'"}\n'
                bad_sock.sendall(oversized)
                resp = bad_sock.recv(4096)
                self.assertIn(b"FRAME_TOO_LARGE", resp)

            # Unrelated healthy client still works cleanly
            ok = healthy_client.health(request_id="still-alive")
            self.assertEqual(ok["status"], "ok")

    def test_subprocess_graceful_sigterm_shutdown(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src")
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "node_b.server",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--bundle-dir",
                str(BUNDLE_DIR),
                "--configs-dir",
                str(CONFIGS_DIR),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            assert proc.stdout is not None
            banner = proc.stdout.readline()
            self.assertIn("Node B TCP server listening on 127.0.0.1:", banner)
            port = int(banner.split("127.0.0.1:", 1)[1].split()[0])
            with NodeBClient("127.0.0.1", port) as client:
                self.assertEqual(client.health()["status"], "ok")
            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=10)
            self.assertEqual(rc, 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
