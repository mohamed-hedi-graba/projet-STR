"""Node B runtime prediction engine combining loaded ML models, configs, and feature store."""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any

from node_b.service.feature_store import FeatureStore
from node_b.service.models import ModelRegistry
from node_b.service.protocol import (
    PROTOCOL_VERSION,
    InvalidTransferRouteError,
    UnsupportedAirportError,
    ValidationError,
)
from node_b.service.risk_combiner import ProbabilisticRiskCombiner
from node_b.service.routing import AirportRouter, VALID_TRANSFER_TYPES


POLICY_CREDIT_FACTORS = {
    "physical": 1.0,
    "conservative": 0.5,
}


def _require_str(obj: dict[str, Any], key: str, req_id: str | None) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValidationError(f"Field '{key}' must be a non-empty string", req_id)
    return val.strip()


def _require_int_range(obj: dict[str, Any], key: str, lo: int, hi: int, req_id: str | None) -> int:
    val = obj.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
        raise ValidationError(f"Field '{key}' must be an integer in [{lo}, {hi}]", req_id)
    return val


def _require_number(
    obj: dict[str, Any],
    key: str,
    req_id: str | None,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    strictly_positive: bool = False,
) -> float:
    val = obj.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValidationError(f"Field '{key}' must be a finite number", req_id)
    num = float(val)
    if strictly_positive and num <= 0.0:
        raise ValidationError(f"Field '{key}' must be > 0", req_id)
    if min_val is not None and num < min_val:
        raise ValidationError(f"Field '{key}' must be >= {min_val}", req_id)
    if max_val is not None and num > max_val:
        raise ValidationError(f"Field '{key}' must be <= {max_val}", req_id)
    return num


def _optional_number(
    obj: dict[str, Any],
    key: str,
    req_id: str | None,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float | None:
    if key not in obj or obj[key] is None:
        return None
    return _require_number(obj, key, req_id, min_val=min_val, max_val=max_val)


def _flag_int(value: Any, default: int, key: str, req_id: str | None) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ValidationError(f"Field '{key}' must be boolean or 0/1", req_id)


class NodeBEngine:
    def __init__(
        self,
        models: ModelRegistry,
        feature_store: FeatureStore,
        routers: dict[str, AirportRouter],
        combiners: dict[str, ProbabilisticRiskCombiner],
    ) -> None:
        self.models = models
        self.feature_store = feature_store
        self.routers = routers
        self.combiners = combiners
        self.started_monotonic = time.monotonic()

    @classmethod
    def from_paths(cls, bundle_dir: Path, configs_dir: Path) -> "NodeBEngine":
        models = ModelRegistry(bundle_dir)
        feature_store = FeatureStore.load(
            bundle_dir / "feature_store.json",
            bundle_dir / "manifests" / "checkpoint.json",
        )
        schema_path = configs_dir / "schema.json"
        if not schema_path.is_file():
            raise FileNotFoundError(f"Missing airport schema at {schema_path}")

        routers: dict[str, AirportRouter] = {}
        combiners: dict[str, ProbabilisticRiskCombiner] = {}
        for cfg_path in sorted(configs_dir.glob("*.json")):
            if cfg_path.name == "schema.json":
                continue
            router = AirportRouter.from_json(cfg_path, schema_path=schema_path)
            routers[router.airport_code] = router
            combiners[router.airport_code] = ProbabilisticRiskCombiner(router)

        if not routers:
            raise RuntimeError(f"No airport configs loaded from {configs_dir}")

        engine = cls(models=models, feature_store=feature_store, routers=routers, combiners=combiners)
        engine.warm_up()
        return engine

    def warm_up(self) -> None:
        first_code = sorted(self.routers)[0]
        router = self.routers[first_code]
        dep_conc = router.concourses[0]
        cbp_concs = [c for c in router.concourses if router.nodes[c]["has_cbp"]]
        if cbp_concs:
            arr_conc = cbp_concs[0]
            ttype = "I2D"
        else:
            arr_conc = router.concourses[0]
            ttype = "D2D"

        base = {
            "request_id": "warmup",
            "type": "PREDICT",
            "airport_code": first_code,
            "transfer_type": ttype,
            "arrival_concourse": arr_conc,
            "departure_concourse": dep_conc,
            "scheduled_layover_min": 75,
            "inbound": {
                "origin": "ORD",
                "op_unique_carrier": "DL",
                "distance": 606,
                "crs_elapsed_time": 115,
                "crs_dep_hour": 8,
                "crs_arr_hour": 10,
                "month": 6,
                "day_of_week": 3,
            },
            "outbound": {
                "dest": "MIA",
                "op_unique_carrier": "DL",
                "distance": 594,
                "crs_dep_hour": 11,
                "month": 6,
                "day_of_week": 3,
            },
        }
        self.predict(base)
        post = dict(base)
        post["inbound"] = dict(base["inbound"], dep_delay=15.0)
        self.predict(post)

    def health(self, request_id: str | None = None) -> dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "type": "HEALTH_RESULT",
            "request_id": request_id,
            "status": "ok",
            "model_version": self.models.model_version,
            "airport_configs": {code: r.config_version for code, r in sorted(self.routers.items())},
            "feature_store_as_of": self.feature_store.metadata(),
            "uptime_s": round(time.monotonic() - self.started_monotonic, 3),
        }

    def predict(self, payload: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter_ns()
        req_id = _require_str(payload, "request_id", payload.get("request_id") if isinstance(payload.get("request_id"), str) else None)
        airport_code = _require_str(payload, "airport_code", req_id).upper()
        if airport_code not in self.routers:
            raise UnsupportedAirportError(
                f"Unsupported airport_code '{airport_code}'; loaded: {sorted(self.routers)}",
                req_id,
            )
        router = self.routers[airport_code]
        combiner = self.combiners[airport_code]

        ttype = _require_str(payload, "transfer_type", req_id).upper()
        if ttype not in VALID_TRANSFER_TYPES:
            raise ValidationError(f"transfer_type must be one of {VALID_TRANSFER_TYPES}", req_id)

        arr_conc = _require_str(payload, "arrival_concourse", req_id)
        dep_conc = _require_str(payload, "departure_concourse", req_id)
        try:
            resolved = router.resolve(arr_conc, dep_conc, ttype)
        except ValueError as exc:
            raise InvalidTransferRouteError(str(exc), req_id) from exc

        layover = _require_number(payload, "scheduled_layover_min", req_id, strictly_positive=True, max_val=720.0)

        inbound_raw = payload.get("inbound")
        outbound_raw = payload.get("outbound")
        if not isinstance(inbound_raw, dict):
            raise ValidationError("Field 'inbound' must be an object", req_id)
        if not isinstance(outbound_raw, dict):
            raise ValidationError("Field 'outbound' must be an object", req_id)

        policy_mode = payload.get("policy_mode", "physical")
        if not isinstance(policy_mode, str) or policy_mode not in POLICY_CREDIT_FACTORS:
            raise ValidationError(f"policy_mode must be one of {tuple(POLICY_CREDIT_FACTORS)}", req_id)
        credit_factor = POLICY_CREDIT_FACTORS[policy_mode]

        dep_delay = _optional_number(inbound_raw, "dep_delay", req_id, min_val=-60.0, max_val=600.0)
        explicit_mode = payload.get("serving_mode")
        if explicit_mode is None:
            serving_mode = "postdep" if dep_delay is not None else "predep"
        else:
            if not isinstance(explicit_mode, str) or explicit_mode not in ("predep", "postdep"):
                raise ValidationError("serving_mode must be 'predep' or 'postdep'", req_id)
            if explicit_mode == "postdep" and dep_delay is None:
                raise ValidationError("serving_mode='postdep' requires inbound.dep_delay", req_id)
            serving_mode = explicit_mode

        # Validate inbound fields
        in_origin = _require_str(inbound_raw, "origin", req_id).upper()
        in_carrier = _require_str(inbound_raw, "op_unique_carrier", req_id).upper()
        in_dist = _require_number(inbound_raw, "distance", req_id, strictly_positive=True, max_val=10000.0)
        in_elapsed = _require_number(inbound_raw, "crs_elapsed_time", req_id, strictly_positive=True, max_val=1500.0)
        in_dep_hr = _require_int_range(inbound_raw, "crs_dep_hour", 0, 23, req_id)
        in_arr_hr = _require_int_range(inbound_raw, "crs_arr_hour", 0, 23, req_id)
        in_month = _require_int_range(inbound_raw, "month", 1, 12, req_id)
        in_dow = _require_int_range(inbound_raw, "day_of_week", 1, 7, req_id)
        in_weekend = _flag_int(inbound_raw.get("is_weekend"), 1 if in_dow >= 6 else 0, "inbound.is_weekend", req_id)
        in_holiday = _flag_int(inbound_raw.get("is_holiday_window"), 0, "inbound.is_holiday_window", req_id)
        arr_wave = _optional_number(inbound_raw, "arrivals_scheduled_prev_30m", req_id, min_val=0.0, max_val=500.0)
        if arr_wave is None:
            arr_wave = 0.0

        hist_rate = self.feature_store.origin_hist_delay_rate(
            in_origin, _optional_number(inbound_raw, "origin_hist_delay_rate", req_id, min_val=0.0, max_val=1.0)
        )
        prev_taxi = self.feature_store.origin_prev_day_taxi_out(
            in_origin, _optional_number(inbound_raw, "origin_prev_day_taxi_out", req_id, min_val=0.0, max_val=300.0)
        )

        if serving_mode == "postdep":
            in_features = {
                "origin": in_origin,
                "dest": airport_code,
                "op_unique_carrier": in_carrier,
                "month": in_month,
                "day_of_week": in_dow,
                "is_weekend": in_weekend,
                "is_holiday_window": in_holiday,
                "distance": in_dist,
                "crs_elapsed_time": in_elapsed,
                "crs_arr_hour": in_arr_hr,
                "dep_delay": dep_delay,
                "arrivals_scheduled_prev_30m": arr_wave,
                "origin_hist_delay_rate": hist_rate,
                "origin_prev_day_taxi_out": prev_taxi,
            }
            in_quantiles = self.models.predict("inbound_postdep", airport_code, in_features)
        else:
            in_recent_delay = self.feature_store.origin_recent_avg_dep_delay(
                in_origin, _optional_number(inbound_raw, "origin_recent_avg_dep_delay", req_id, min_val=-60.0, max_val=600.0)
            )
            in_carrier_rate = self.feature_store.carrier_recent_delay_rate(
                in_origin, in_carrier, _optional_number(inbound_raw, "carrier_recent_delay_rate", req_id, min_val=0.0, max_val=1.0)
            )
            in_features = {
                "origin": in_origin,
                "dest": airport_code,
                "op_unique_carrier": in_carrier,
                "month": in_month,
                "day_of_week": in_dow,
                "is_weekend": in_weekend,
                "is_holiday_window": in_holiday,
                "distance": in_dist,
                "crs_elapsed_time": in_elapsed,
                "crs_dep_hour": in_dep_hr,
                "crs_arr_hour": in_arr_hr,
                "arrivals_scheduled_prev_30m": arr_wave,
                "origin_hist_delay_rate": hist_rate,
                "origin_prev_day_taxi_out": prev_taxi,
                "origin_recent_avg_dep_delay": in_recent_delay,
                "carrier_recent_delay_rate": in_carrier_rate,
            }
            in_quantiles = self.models.predict("inbound_predep", airport_code, in_features)

        # Validate outbound fields
        out_dest = _require_str(outbound_raw, "dest", req_id).upper()
        out_carrier = _require_str(outbound_raw, "op_unique_carrier", req_id).upper()
        out_dist = _require_number(outbound_raw, "distance", req_id, strictly_positive=True, max_val=10000.0)
        out_dep_hr = _require_int_range(outbound_raw, "crs_dep_hour", 0, 23, req_id)
        out_month = _require_int_range(outbound_raw, "month", 1, 12, req_id)
        out_dow = _require_int_range(outbound_raw, "day_of_week", 1, 7, req_id)
        out_weekend = _flag_int(outbound_raw.get("is_weekend"), 1 if out_dow >= 6 else 0, "outbound.is_weekend", req_id)
        out_holiday = _flag_int(outbound_raw.get("is_holiday_window"), in_holiday, "outbound.is_holiday_window", req_id)
        dep_wave = _optional_number(outbound_raw, "departures_scheduled_prev_30m", req_id, min_val=0.0, max_val=500.0)
        if dep_wave is None:
            dep_wave = 0.0

        hub_recent_delay = self.feature_store.hub_recent_avg_dep_delay(
            airport_code, _optional_number(outbound_raw, "hub_recent_avg_dep_delay", req_id, min_val=-60.0, max_val=600.0)
        )
        out_carrier_rate = self.feature_store.carrier_recent_delay_rate(
            airport_code, out_carrier, _optional_number(outbound_raw, "carrier_recent_delay_rate", req_id, min_val=0.0, max_val=1.0)
        )
        out_features = {
            "origin": airport_code,
            "dest": out_dest,
            "op_unique_carrier": out_carrier,
            "month": out_month,
            "day_of_week": out_dow,
            "is_weekend": out_weekend,
            "is_holiday_window": out_holiday,
            "distance": out_dist,
            "crs_dep_hour": out_dep_hr,
            "departures_scheduled_prev_30m": dep_wave,
            "hub_recent_avg_dep_delay": hub_recent_delay,
            "carrier_recent_delay_rate": out_carrier_rate,
        }
        out_quantiles = self.models.predict("outbound", airport_code, out_features)

        cbp_quantiles = None
        if resolved.requires_cbp:
            ckpt_raw = payload.get("checkpoint") or {}
            if not isinstance(ckpt_raw, dict):
                raise ValidationError("Field 'checkpoint' must be an object if provided", req_id)
            if "target_hour" in ckpt_raw and ckpt_raw["target_hour"] is not None:
                ckpt_hour = _require_int_range(ckpt_raw, "target_hour", 0, 23, req_id)
            else:
                ckpt_hour = (in_arr_hr + int(round((in_quantiles.p50 + 12.0) / 60.0))) % 24
            ckpt_month = (
                _require_int_range(ckpt_raw, "month", 1, 12, req_id)
                if ckpt_raw.get("month") is not None
                else in_month
            )
            ckpt_dow = (
                _require_int_range(ckpt_raw, "day_of_week", 1, 7, req_id)
                if ckpt_raw.get("day_of_week") is not None
                else in_dow
            )
            ckpt_weekend = _flag_int(ckpt_raw.get("is_weekend"), 1 if ckpt_dow >= 6 else 0, "checkpoint.is_weekend", req_id)
            ckpt_holiday = _flag_int(ckpt_raw.get("is_holiday_window"), in_holiday, "checkpoint.is_holiday_window", req_id)
            terminal_id = resolved.cbp_terminal_id or ""
            p95_pax = self.feature_store.facility_p95_hourly_pax(airport_code, terminal_id)
            roll_p50, roll_p90 = self.feature_store.cbp_rolling_wait(
                airport_code,
                terminal_id,
                ckpt_hour,
                _optional_number(ckpt_raw, "roll28d_lag14_wait_p50", req_id, min_val=0.0, max_val=300.0),
                _optional_number(ckpt_raw, "roll28d_lag14_wait_p90", req_id, min_val=0.0, max_val=300.0),
            )
            ckpt_features = {
                "airport_code": airport_code,
                "terminal_id": terminal_id,
                "month": ckpt_month,
                "day_of_week": ckpt_dow,
                "is_weekend": ckpt_weekend,
                "is_holiday_window": ckpt_holiday,
                "target_hour": ckpt_hour,
                "terminal_p95_hourly_pax": p95_pax,
                "roll28d_lag14_wait_p50": roll_p50,
                "roll28d_lag14_wait_p90": roll_p90,
            }
            cbp_quantiles = self.models.predict("checkpoint", airport_code, ckpt_features)

        combined = combiner.combine(
            arrival_concourse=arr_conc,
            departure_concourse=dep_conc,
            transfer_type=ttype,
            scheduled_layover_min=layover,
            inbound_delay=in_quantiles,
            outbound_delay=out_quantiles,
            cbp_wait=cbp_quantiles,
            serving_mode=serving_mode,
            outbound_delay_credit_factor=credit_factor,
        )
        latency_ms = round((time.perf_counter_ns() - t0) / 1_000_000, 3)

        return {
            "protocol_version": PROTOCOL_VERSION,
            "type": "PREDICT_RESULT",
            "request_id": req_id,
            "airport_code": combined["airport_code"],
            "transfer_type": combined["transfer_type"],
            "serving_mode": serving_mode,
            "policy_mode": policy_mode,
            "config_version": combined["config_version"],
            "model_version": self.models.model_version,
            "miss_probability": combined["miss_probability"],
            "risk_tier": combined["risk_tier"],
            "slack_minutes": combined["slack_minutes"],
            "component_breakdown": combined["component_breakdown"],
            "feature_store_as_of": self.feature_store.metadata(),
            "server_latency_ms": latency_ms,
        }

    def handle_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        req_id = payload.get("request_id") if isinstance(payload.get("request_id"), str) else None
        msg_type = payload.get("type")
        if not isinstance(msg_type, str) or not msg_type.strip():
            raise ValidationError("Field 'type' must be a non-empty string", req_id)
        upper = msg_type.strip().upper()
        if upper in ("HEALTH", "PING"):
            return self.health(request_id=req_id)
        if upper == "PREDICT":
            return self.predict(payload)
        raise ValidationError(f"Unsupported message type '{msg_type}'", req_id)
