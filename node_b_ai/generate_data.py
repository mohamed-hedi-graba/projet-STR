"""Génération reproductible des situations simulées (une ligne par groupe)."""

import argparse
import csv
from pathlib import Path

import numpy as np

from .predictor import DATASET_PATH, FEATURES, TARGET


def generate(rows=12_000, seed=701):
    rng = np.random.default_rng(seed)
    delayed = rng.random(rows) < 0.82
    delay = np.clip(np.rint(rng.gamma(2.2, 10.0, rows)), 0, 90).astype(int)
    delay *= delayed
    group = rng.triangular(1, 20, 150, rows).astype(int)
    planned_gap = rng.integers(40, 121, rows)
    remaining = planned_gap - delay
    distance = rng.integers(75, 1201, rows)
    wait = np.clip(np.rint(rng.gamma(2.4, 5.0, rows)), 0, 60).astype(int)

    # De l'arrivée estimée à la fermeture de la porte du vol suivant.
    deplaning = 8.0
    boarding_cutoff = 12.0
    group_overhead = 0.10 * group
    walking = distance / 75.0
    uncertainty = rng.logistic(loc=0.0, scale=3.6, size=rows)
    required = deplaning + boarding_cutoff + group_overhead + walking + wait + uncertainty
    missed = (required > remaining).astype(int)
    return np.column_stack((delay, group, remaining, distance, wait, missed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=12_000)
    parser.add_argument("--seed", type=int, default=701)
    parser.add_argument("--output", type=Path, default=DATASET_PATH)
    args = parser.parse_args()
    if not 5000 <= args.rows <= 20_000:
        parser.error("--rows doit être compris entre 5000 et 20000")
    if args.seed < 0:
        parser.error("--seed doit être positif ou nul")

    data = generate(args.rows, args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow((*FEATURES, TARGET))
        writer.writerows(data)
    print(f"{len(data)} lignes, {data[:, -1].mean():.1%} d'échecs : {args.output}")


if __name__ == "__main__":
    main()
