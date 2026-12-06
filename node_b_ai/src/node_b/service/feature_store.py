"""Read-only in-memory feature store with hierarchical fallback and staleness metadata."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class FeatureStore:
    store_version: str
    bts_max_flight_date: str
    cbp_max_flight_date: str
    origin_hist_by_origin: dict[str, float]
    origin_hist_global: float
    origin_taxi_by_origin: dict[str, float]
    origin_taxi_global: float
    origin_recent_by_origin: dict[str, float]
    origin_recent_global: float
    hub_recent_by_hub: dict[str, float]
    hub_recent_global: float
    carrier_by_origin_carrier: dict[str, float]
    carrier_by_origin: dict[str, float]
    carrier_global: float
    cbp_by_atb: dict[str, tuple[float, float]]
    cbp_by_at: dict[str, tuple[float, float]]
    cbp_by_ab: dict[str, tuple[float, float]]
    cbp_by_a: dict[str, tuple[float, float]]
    cbp_global: tuple[float, float]
    terminal_p95: dict[str, float]
    airport_median_p95: dict[str, float]
    global_median_p95: float

    @classmethod
    def load(cls, store_path: Path, checkpoint_manifest_path: Path) -> "FeatureStore":
        raw = json.loads(store_path.read_text(encoding="utf-8"))
        ckpt = json.loads(checkpoint_manifest_path.read_text(encoding="utf-8"))
        stats = ckpt["fitted_statistics"]
        as_of = raw["feature_store_as_of"]
        cbp = raw["cbp_rolling_wait"]

        def _pairs(mapping: dict[str, dict[str, float]]) -> dict[str, tuple[float, float]]:
            return {k: (float(v["p50"]), float(v["p90"])) for k, v in mapping.items()}

        return cls(
            store_version=str(raw["store_version"]),
            bts_max_flight_date=str(as_of["bts_max_flight_date"]),
            cbp_max_flight_date=str(as_of["cbp_max_flight_date"]),
            origin_hist_by_origin={k: float(v) for k, v in raw["origin_hist_delay_rate"]["by_origin"].items()},
            origin_hist_global=float(raw["origin_hist_delay_rate"]["global"]),
            origin_taxi_by_origin={k: float(v) for k, v in raw["origin_prev_day_taxi_out"]["by_origin"].items()},
            origin_taxi_global=float(raw["origin_prev_day_taxi_out"]["global"]),
            origin_recent_by_origin={k: float(v) for k, v in raw["origin_recent_avg_dep_delay"]["by_origin"].items()},
            origin_recent_global=float(raw["origin_recent_avg_dep_delay"]["global"]),
            hub_recent_by_hub={k: float(v) for k, v in raw["hub_recent_avg_dep_delay"]["by_hub"].items()},
            hub_recent_global=float(raw["hub_recent_avg_dep_delay"]["global"]),
            carrier_by_origin_carrier={
                k: float(v) for k, v in raw["carrier_recent_delay_rate"]["by_origin_carrier"].items()
            },
            carrier_by_origin={k: float(v) for k, v in raw["carrier_recent_delay_rate"]["by_origin"].items()},
            carrier_global=float(raw["carrier_recent_delay_rate"]["global"]),
            cbp_by_atb=_pairs(cbp["by_airport_terminal_bucket"]),
            cbp_by_at=_pairs(cbp["by_airport_terminal"]),
            cbp_by_ab=_pairs(cbp["by_airport_bucket"]),
            cbp_by_a=_pairs(cbp["by_airport"]),
            cbp_global=(float(cbp["global"]["p50"]), float(cbp["global"]["p90"])),
            terminal_p95={k: float(v) for k, v in stats["terminal_p95"].items()},
            airport_median_p95={k: float(v) for k, v in stats["airport_median_terminal_p95"].items()},
            global_median_p95=float(stats["global_median_terminal_p95"]),
        )

    def metadata(self) -> dict[str, Any]:
        today = date.today()
        bts_age = (today - date.fromisoformat(self.bts_max_flight_date)).days
        cbp_age = (today - date.fromisoformat(self.cbp_max_flight_date)).days
        return {
            "store_version": self.store_version,
            "bts_max_flight_date": self.bts_max_flight_date,
            "cbp_max_flight_date": self.cbp_max_flight_date,
            "bts_snapshot_age_days": bts_age,
            "cbp_snapshot_age_days": cbp_age,
        }

    def origin_hist_delay_rate(self, origin: str, override: float | None = None) -> float:
        if override is not None:
            return float(override)
        return self.origin_hist_by_origin.get(origin, self.origin_hist_global)

    def origin_prev_day_taxi_out(self, origin: str, override: float | None = None) -> float:
        if override is not None:
            return float(override)
        return self.origin_taxi_by_origin.get(origin, self.origin_taxi_global)

    def origin_recent_avg_dep_delay(self, origin: str, override: float | None = None) -> float:
        if override is not None:
            return float(override)
        return self.origin_recent_by_origin.get(origin, self.origin_recent_global)

    def hub_recent_avg_dep_delay(self, hub: str, override: float | None = None) -> float:
        if override is not None:
            return float(override)
        return self.hub_recent_by_hub.get(hub, self.hub_recent_global)

    def carrier_recent_delay_rate(self, origin: str, carrier: str, override: float | None = None) -> float:
        if override is not None:
            return float(override)
        val = self.carrier_by_origin_carrier.get(f"{origin}|{carrier}")
        if val is not None:
            return val
        return self.carrier_by_origin.get(origin, self.carrier_global)

    def facility_p95_hourly_pax(self, airport_code: str, terminal_id: str) -> float:
        val = self.terminal_p95.get(f"{airport_code}/{terminal_id}")
        if val is not None:
            return val
        return self.airport_median_p95.get(airport_code, self.global_median_p95)

    def cbp_rolling_wait(
        self,
        airport_code: str,
        terminal_id: str,
        target_hour: int,
        override_p50: float | None = None,
        override_p90: float | None = None,
    ) -> tuple[float, float]:
        if override_p50 is not None and override_p90 is not None:
            return float(override_p50), float(override_p90)
        bucket = int(target_hour) // 4
        pair = (
            self.cbp_by_atb.get(f"{airport_code}|{terminal_id}|{bucket}")
            or self.cbp_by_at.get(f"{airport_code}|{terminal_id}")
            or self.cbp_by_ab.get(f"{airport_code}|{bucket}")
            or self.cbp_by_a.get(airport_code)
            or self.cbp_global
        )
        p50 = float(override_p50) if override_p50 is not None else pair[0]
        p90 = float(override_p90) if override_p90 is not None else max(p50, pair[1])
        return p50, p90
