"""Model registry loading all 12 locked Phase 2.5 LightGBM quantile boosters once at startup."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np

from node_b.service.routing import QuantileTriple


Q_NAMES = ("p10", "p50", "p90")
SUITES = ("inbound_predep", "inbound_postdep", "outbound", "checkpoint")


def _read_model_text(path: Path) -> str:
    """Read a booster file with LF line endings: LightGBM rejects CRLF files on Linux."""
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


class SuiteModel:
    def __init__(self, bundle_dir: Path, suite_name: str) -> None:
        manifest_path = bundle_dir / "manifests" / f"{suite_name}.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.suite_name = suite_name
        self.features: list[str] = list(manifest["features_in_order"])
        self.cat_maps: dict[str, dict[Any, float]] = {
            feat: {val: float(idx) for idx, val in enumerate(levels)}
            for feat, levels in manifest["categorical_levels_by_zero_based_code"].items()
        }
        self.clip_nonneg: bool = bool(manifest["clip_nonneg"])
        self.boosters: tuple[lgb.Booster, ...] = tuple(
            lgb.Booster(model_str=_read_model_text(bundle_dir / manifest["models"][q]["path"]))
            for q in Q_NAMES
        )
        cal = manifest["calibration"]
        self.global_offset = np.array([cal["global_offsets_min"][q] for q in Q_NAMES], dtype=np.float32)
        self.hub_offsets: dict[str, np.ndarray] = {
            hub: np.array([vals[q] for q in Q_NAMES], dtype=np.float32)
            for hub, vals in cal["per_hub_offsets_min"].items()
        }

    def predict(self, hub_code: str, row_values: dict[str, Any]) -> QuantileTriple:
        arr = np.empty((1, len(self.features)), dtype=np.float32)
        for j, feat in enumerate(self.features):
            val = row_values.get(feat)
            cmap = self.cat_maps.get(feat)
            if cmap is not None:
                arr[0, j] = cmap.get(val, -1.0)
            else:
                arr[0, j] = np.nan if val is None else float(val)

        raw = np.array([b.predict(arr, num_threads=1)[0] for b in self.boosters], dtype=np.float32)
        raw.sort()
        if self.clip_nonneg:
            np.maximum(0.0, raw, out=raw)
        offset = self.hub_offsets.get(hub_code, self.global_offset)
        cal = raw + offset
        cal.sort()
        if self.clip_nonneg:
            np.maximum(0.0, cal, out=cal)
        return QuantileTriple(float(cal[0]), float(cal[1]), float(cal[2]))


class ModelRegistry:
    model_version = "phase25-lgbm-v1"

    def __init__(self, bundle_dir: Path) -> None:
        self.bundle_dir = bundle_dir
        self.suites: dict[str, SuiteModel] = {
            name: SuiteModel(bundle_dir, name) for name in SUITES
        }

    def predict(self, suite_name: str, hub_code: str, row_values: dict[str, Any]) -> QuantileTriple:
        return self.suites[suite_name].predict(hub_code, row_values)
