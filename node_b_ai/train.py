"""Entraîne, calibre, compare et exporte les modèles de risque."""

import argparse
import csv
import json
import platform
import time
from pathlib import Path

import joblib
import numpy as np
import sklearn
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import StratifiedKFold, train_test_split
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from .predictor import (
    DATASET_PATH,
    EXPERIMENT_DIR,
    FEATURES,
    MODEL_PATH,
    TARGET,
    THRESHOLDS,
    risk_probability,
    timing_summary_ms,
)


SEED = 701


def read_dataset(path):
    with path.open(encoding="utf-8", newline="") as file:
        if tuple(next(csv.reader(file), [])) != (*FEATURES, TARGET):
            raise ValueError(f"Colonnes inattendues dans {path}")
        data = np.loadtxt(file, delimiter=",", ndmin=2)
    if data.shape[1] != len(FEATURES) + 1 or not np.isfinite(data).all():
        raise ValueError("Chaque ligne doit contenir cinq entrées et une cible numériques finies")
    if not np.array_equal(np.unique(data[:, -1]), [0, 1]):
        raise ValueError("La cible doit contenir les classes 0 et 1")
    return data[:, :-1], data[:, -1].astype(int)


def split_dataset(features, target):
    x_fit, x_test, y_fit, y_test = train_test_split(
        features, target, test_size=0.20, random_state=SEED, stratify=target,
    )
    x_train, x_valid, y_train, y_valid = train_test_split(
        x_fit, y_fit, test_size=0.25, random_state=SEED, stratify=y_fit,
    )
    return (x_train, y_train), (x_valid, y_valid), (x_test, y_test)


def fit_candidates(features, target):
    estimators = {
        "logistic_regression": make_pipeline(StandardScaler(), LogisticRegression()),
        "gradient_boosting": HistGradientBoostingClassifier(
            max_iter=120, max_leaf_nodes=15, random_state=SEED,
        ),
        "small_mlp": make_pipeline(
            StandardScaler(),
            MLPClassifier(hidden_layer_sizes=(16, 8), max_iter=300,
                          early_stopping=True, random_state=SEED),
        ),
    }
    folds = StratifiedKFold(n_splits=3, shuffle=True, random_state=SEED)
    return {
        name: CalibratedClassifierCV(estimator, method="sigmoid", cv=folds, ensemble=False)
        .fit(features, target)
        for name, estimator in estimators.items()
    }


def classification_metrics(target, probabilities, threshold=0.5):
    predicted = probabilities >= threshold
    return {
        "accuracy": accuracy_score(target, predicted),
        "precision": precision_score(target, predicted, zero_division=0),
        "recall": recall_score(target, predicted, zero_division=0),
        "f1": f1_score(target, predicted, zero_division=0),
        "roc_auc": roc_auc_score(target, probabilities),
        "brier": brier_score_loss(target, probabilities),
        "confusion_matrix": confusion_matrix(target, predicted, labels=[0, 1]).tolist(),
    }


def calibration_metrics(target, probabilities):
    # Intervalles de largeur 0,1, avec 1,0 dans le dernier intervalle.
    buckets = np.minimum((10 * probabilities).astype(int), 9)
    bins = []
    for index in range(10):
        mask = buckets == index
        count = int(mask.sum())
        if count:
            bins.append({
                "lower_bound": index / 10,
                "count": count,
                "mean_risk": float(probabilities[mask].mean()),
                "observed_rate": float(target[mask].mean()),
            })
    ece = sum(
        item["count"] * abs(item["mean_risk"] - item["observed_rate"]) for item in bins
    ) / len(target)
    return {"ece": ece, "bins": bins}


def threshold_metrics(target, probabilities):
    levels = {}
    for level, threshold in THRESHOLDS.items():
        flagged = probabilities >= threshold
        levels[level] = {
            "threshold": threshold,
            "flagged": int(flagged.sum()),
            "precision": precision_score(target, flagged, zero_division=0),
            "recall": recall_score(target, flagged, zero_division=0),
        }
    return levels


def benchmark_inference(model, features, repetitions):
    for row in features[:100]:
        risk_probability(model, row)
    durations = []
    for index in range(repetitions):
        row = features[index % len(features)]
        started = time.perf_counter_ns()
        risk_probability(model, row)
        durations.append(time.perf_counter_ns() - started)
    return timing_summary_ms(durations)


def run_experiment(dataset_path, repetitions=3000):
    features, target = read_dataset(dataset_path)
    train, validation, test = split_dataset(features, target)
    x_valid, y_valid = validation
    x_test, y_test = test
    majority_class = int(np.bincount(train[1]).argmax())
    majority_probabilities = np.full(y_test.shape, majority_class, dtype=float)

    with threadpool_limits(limits=1):
        models = fit_candidates(*train)
        validation_probabilities = {
            name: model.predict_proba(x_valid)[:, 1] for name, model in models.items()
        }
        validation_brier = {
            name: brier_score_loss(y_valid, scores)
            for name, scores in validation_probabilities.items()
        }
        selected = min(validation_brier, key=validation_brier.get)
        test_probabilities = {name: model.predict_proba(x_test)[:, 1] for name, model in models.items()}
        inference = benchmark_inference(models[selected], x_test, repetitions)

    metrics = {
        "split_seed": SEED,
        "dataset_rows": len(target),
        "positive_rate": float(target.mean()),
        "split_rows": dict(zip(("train", "validation", "test"), map(len, (train[1], y_valid, y_test)))),
        "selected_model": selected,
        "validation_brier": validation_brier,
        "majority_baseline": {
            "predicted_class": majority_class,
            "test_metrics": classification_metrics(y_test, majority_probabilities),
        },
        "test_metrics": {
            name: classification_metrics(y_test, scores) for name, scores in test_probabilities.items()
        },
        "test_calibration": calibration_metrics(y_test, test_probabilities[selected]),
        "thresholds_on_validation": threshold_metrics(y_valid, validation_probabilities[selected]),
        "thresholds_on_test": threshold_metrics(y_test, test_probabilities[selected]),
        "inference": inference,
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "scikit_learn": sklearn.__version__,
            "numpy": np.__version__,
            "threadpool_limit": 1,
        },
    }
    artifact = {
        "model": models[selected], "name": selected, "features": FEATURES, "thresholds": THRESHOLDS,
    }
    return artifact, metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--model", type=Path, default=MODEL_PATH)
    parser.add_argument("--results", type=Path, default=EXPERIMENT_DIR / "results.json")
    parser.add_argument("--repetitions", type=int, default=3000)
    args = parser.parse_args()
    if args.repetitions < 30:
        parser.error("au moins 30 mesures sont nécessaires")

    artifact, metrics = run_experiment(args.dataset, args.repetitions)
    args.model.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, args.model, compress=3)
    args.results.parent.mkdir(parents=True, exist_ok=True)
    args.results.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    inference = metrics["inference"]
    print(f"Modèle retenu : {artifact['name']} → {args.model}")
    print(f"Inférence unitaire : p99={inference['p99_ms']:.3f} ms → {args.results}")


if __name__ == "__main__":
    main()
