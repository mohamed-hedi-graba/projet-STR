"""Contrat des entrées et prédiction commune au serveur et au benchmark."""

from pathlib import Path

import numpy as np


NODE_DIR = Path(__file__).resolve().parent
MODEL_PATH = NODE_DIR / "model.joblib"
DATASET_PATH = NODE_DIR / "dataset.csv"
EXPERIMENT_DIR = NODE_DIR.parent / "experiments" / "node_b_ai"

# Ordre d'entraînement et bornes des valeurs acceptées par le nœud B.
FEATURE_LIMITS = {
    "delay_min": (0, 180),
    "connecting_passengers": (1, 500),
    "remaining_min": (-180, 240),
    "gate_distance_m": (0, 3000),
    "security_wait_min": (0, 120),
}
FEATURES = tuple(FEATURE_LIMITS)
TARGET = "missed_connection"
THRESHOLDS = {"ELEVATED": 0.40, "CRITICAL": 0.75}


def read_features(payload):
    values = []
    for name, (minimum, maximum) in FEATURE_LIMITS.items():
        value = payload.get(name)
        if type(value) not in (int, float) or not minimum <= value <= maximum:
            raise ValueError(f"{name} doit être un nombre entre {minimum} et {maximum}")
        if name == "connecting_passengers" and value != int(value):
            raise ValueError(f"{name} doit être entier")
        values.append(value)
    return values


def risk_probability(model, features):
    return float(model.predict_proba(np.asarray([features], dtype=float))[0, 1])


def risk_level(probability, thresholds=THRESHOLDS):
    if probability >= thresholds["CRITICAL"]:
        return "CRITICAL"
    if probability >= thresholds["ELEVATED"]:
        return "ELEVATED"
    return "NORMAL"


def timing_summary_ms(durations_ns):
    times_ms = np.asarray(durations_ns) / 1e6
    return {
        "count": len(times_ms),
        "min_ms": float(times_ms.min()),
        "mean_ms": float(times_ms.mean()),
        "p95_ms": float(np.percentile(times_ms, 95)),
        "p99_ms": float(np.percentile(times_ms, 99)),
        "max_ms": float(times_ms.max()),
    }
