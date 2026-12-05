"""Simulateur discret RM / DM / EDF (M5) avec diagrammes de Gantt SVG.

Ordonnancement préemptif sur un processeur, pas de temps de 1 ms, activations
synchrones à t = 0 (instant critique). Un travail en retard continue de
s'exécuter : le dépassement est noté, puis son temps de réponse réel est gardé.

Usage, depuis la racine du dépôt :
    python node_c_sched/scheduler_sim.py
"""

import json
import math
from dataclasses import dataclass
from functools import reduce
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "experiments" / "node_c_sched"
GANTT_DIR = OUT_DIR / "gantt"
POLICIES = ("RM", "DM", "EDF")


@dataclass(frozen=True)
class Task:
    name: str
    c: int  # temps d'exécution (ms)
    t: int  # période, ou intervalle minimal entre deux activations (ms)
    d: int  # deadline relative (ms)


# Jeux de tâches étudiés.
EXAMPLE = [Task("T1", 5, 20, 20), Task("T2", 10, 50, 50), Task("T3", 20, 100, 100)]

# Tâches du nœud C (M3). Les tâches sporadiques sont modélisées par leur
# intervalle minimal d'activation. Les C sont des budgets d'étude (pire cas
# supposé sur un calculateur embarqué chargé), pas les temps mesurés en M3.
AIRPORT = [
    Task("T1", 20, 100, 100),     # surveillance des vols
    Task("T4", 15, 200, 100),     # décision et ressources (D < T)
    Task("T3", 30, 250, 200),     # prédiction IA (D < T)
    Task("T2", 40, 500, 500),     # surveillance des files
    Task("ALERTE", 10, 1000, 50), # alerte critique (D << T)
]

EDF_VS_RM = [Task("T1", 2, 5, 5), Task("T2", 4, 7, 7)]

LOAD_TARGETS = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0, 1.1)


# ---------------------------------------------------------------- analyse


def utilization(tasks):
    return sum(x.c / x.t for x in tasks)


def rm_bound(n):
    """Borne de Liu et Layland : RM réussit toujours si U <= n(2^(1/n) - 1)."""
    return n * (2 ** (1 / n) - 1)


def hyperperiod(tasks):
    return reduce(math.lcm, (x.t for x in tasks))


def priority_order(tasks, policy):
    """Indices des tâches, de la plus prioritaire à la moins prioritaire."""
    if policy == "RM":
        return sorted(range(len(tasks)), key=lambda i: (tasks[i].t, i))
    return sorted(range(len(tasks)), key=lambda i: (tasks[i].d, i))


def response_time_analysis(tasks, policy):
    """Test exact à priorités fixes : R = C + somme des ceil(R / Tj) * Cj."""
    order = priority_order(tasks, policy)
    limit = hyperperiod(tasks)  # au-delà, la tâche ne termine pas (surcharge)
    result = {}
    for rank, i in enumerate(order):
        r = tasks[i].c
        while r <= limit:
            nxt = tasks[i].c + sum(math.ceil(r / tasks[j].t) * tasks[j].c for j in order[:rank])
            if nxt == r:
                break
            r = nxt
        result[tasks[i].name] = {"R": r, "ok": r <= tasks[i].d}
    return result


# ------------------------------------------------------------ simulation


def simulate(tasks, policy, horizon):
    rank = {i: r for r, i in enumerate(priority_order(tasks, policy))}
    active, segments, misses = [], [], []
    stats = {x.name: {"jobs": 0, "misses": 0, "worst_response": 0} for x in tasks}
    job_id = 0

    for now in range(horizon):
        for i, x in enumerate(tasks):
            if now % x.t == 0:
                active.append({"id": job_id, "task": i, "release": now, "deadline": now + x.d,
                               "left": x.c, "missed": False})
                stats[x.name]["jobs"] += 1
                job_id += 1
        for job in active:
            if not job["missed"] and now >= job["deadline"]:
                job["missed"] = True
                stats[tasks[job["task"]].name]["misses"] += 1
                misses.append({"task": tasks[job["task"]].name, "release": job["release"],
                               "deadline": job["deadline"]})
        if not active:
            continue
        if policy == "EDF":
            job = min(active, key=lambda j: (j["deadline"], j["task"], j["release"]))
        else:
            job = min(active, key=lambda j: (rank[j["task"]], j["release"]))
        if segments and segments[-1]["end"] == now and segments[-1]["job"] == job["id"]:
            segments[-1]["end"] = now + 1
        else:
            segments.append({"task": job["task"], "job": job["id"], "start": now, "end": now + 1})
        job["left"] -= 1
        if job["left"] == 0:
            name = tasks[job["task"]].name
            response = now + 1 - job["release"]
            stats[name]["worst_response"] = max(stats[name]["worst_response"], response)
            active.remove(job)

    for job in active:  # travaux encore en cours à la fin de l'horizon
        if not job["missed"] and job["deadline"] <= horizon:
            stats[tasks[job["task"]].name]["misses"] += 1
            misses.append({"task": tasks[job["task"]].name, "release": job["release"],
                           "deadline": job["deadline"]})
    return {"segments": segments, "misses": misses, "stats": stats,
            "busy_ms": sum(s["end"] - s["start"] for s in segments)}


# ---------------------------------------------------------------- Gantt

COLORS = ("#4C78A8", "#F58518", "#54A24B", "#B279A2", "#72B7B2", "#9D755D")


def tick_step(horizon):
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500):
        if horizon / step <= 20:
            return step
    return 1000


def gantt_svg(title, tasks, runs, horizon, path):
    left, width, row, top, gap = 70, 900, 26, 40, 34
    scale = width / horizon
    panel = len(tasks) * row + 40
    height = top + len(runs) * (panel + gap)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{left + width + 20}" height="{height}" '
           f'font-family="Segoe UI, Helvetica, Arial, sans-serif" font-size="12">',
           f'<rect width="100%" height="100%" fill="#ffffff"/>',
           f'<text x="{left}" y="22" font-size="15" font-weight="600" fill="#222">{title}</text>']
    step = tick_step(horizon)
    for p, (policy, result) in enumerate(runs.items()):
        y0 = top + p * (panel + gap)
        missed = sum(s["misses"] for s in result["stats"].values())
        verdict = "aucun dépassement" if not missed else f"{missed} deadline(s) manquée(s)"
        color = "#2e7d32" if not missed else "#c62828"
        out.append(f'<text x="{left}" y="{y0 + 12}" font-weight="600" fill="#222">{policy}'
                   f'<tspan fill="{color}" font-weight="400"> — {verdict}</tspan></text>')
        for i, x in enumerate(tasks):
            y = y0 + 20 + i * row
            out.append(f'<text x="{left - 8}" y="{y + 15}" text-anchor="end" fill="#333">{x.name}</text>')
            out.append(f'<line x1="{left}" y1="{y + 20}" x2="{left + width}" y2="{y + 20}" stroke="#ddd"/>')
            for k in range(0, horizon, x.t):  # activations (flèche vers le haut)
                X = left + k * scale
                out.append(f'<path d="M{X:.1f},{y + 20} v-18 m-3,4 l3,-4 l3,4" stroke="#555" fill="none"/>')
                D = left + (k + x.d) * scale  # deadline (trait vertical)
                if k + x.d <= horizon:
                    out.append(f'<line x1="{D:.1f}" y1="{y + 2}" x2="{D:.1f}" y2="{y + 20}" '
                               f'stroke="#888" stroke-dasharray="2,2"/>')
        for s in result["segments"]:
            y = y0 + 20 + s["task"] * row
            out.append(f'<rect x="{left + s["start"] * scale:.2f}" y="{y + 6}" '
                       f'width="{(s["end"] - s["start"]) * scale:.2f}" height="14" '
                       f'fill="{COLORS[s["task"] % len(COLORS)]}"/>')
        for m in result["misses"]:
            i = next(n for n, x in enumerate(tasks) if x.name == m["task"])
            X, y = left + m["deadline"] * scale, y0 + 20 + i * row
            out.append(f'<path d="M{X - 5:.1f},{y + 3} l10,10 m0,-10 l-10,10" stroke="#c62828" stroke-width="2.5"/>')
        axis_y = y0 + 20 + len(tasks) * row + 4
        for k in range(0, horizon + 1, step):
            X = left + k * scale
            out.append(f'<line x1="{X:.1f}" y1="{axis_y - 4}" x2="{X:.1f}" y2="{axis_y}" stroke="#999"/>')
            out.append(f'<text x="{X:.1f}" y="{axis_y + 12}" text-anchor="middle" fill="#666" font-size="10">{k}</text>')
    out.append(f'<text x="{left + width}" y="{height - 6}" text-anchor="end" fill="#666" font-size="10">'
               f'temps (ms) · ↑ activation · ┆ deadline · ✕ deadline manquée</text>')
    out.append("</svg>")
    path.write_text("\n".join(out), encoding="utf-8")


# ------------------------------------------------------------- scénarios


def study(key, title, tasks, horizon=None):
    horizon = horizon or hyperperiod(tasks)
    u = utilization(tasks)
    runs = {p: simulate(tasks, p, horizon) for p in POLICIES}
    gantt_svg(f"{title} — U = {u:.3f}", tasks, runs, horizon, GANTT_DIR / f"{key}.svg")
    return {
        "title": title,
        "tasks": [x.__dict__ for x in tasks],
        "utilization": round(u, 4),
        "rm_bound": round(rm_bound(len(tasks)), 4),
        "horizon_ms": horizon,
        "response_time_analysis": {p: response_time_analysis(tasks, p) for p in ("RM", "DM")},
        "simulation": {p: {"stats": r["stats"], "misses": r["misses"][:20]} for p, r in runs.items()},
        "gantt": f"gantt/{key}.svg",
    }


def scaled(tasks, target):
    factor = target / utilization(tasks)
    return [Task(x.name, max(1, round(x.c * factor)), x.t, x.d) for x in tasks]


def load_sweep(tasks):
    rows = []
    for target in LOAD_TARGETS:
        loaded = scaled(tasks, target)
        horizon = hyperperiod(loaded)
        row = {"target": target, "utilization": round(utilization(loaded), 4),
               "c_ms": {x.name: x.c for x in loaded}}
        for p in POLICIES:
            stats = simulate(loaded, p, horizon)["stats"]
            row[p] = {name: s["misses"] for name, s in stats.items() if s["misses"]}
        rows.append(row)
    return rows


def print_study(result):
    print(f"\n== {result['title']}  (U = {result['utilization']:.3f}, "
          f"borne RM = {result['rm_bound']:.3f}, horizon {result['horizon_ms']} ms)")
    print(f"{'Tâche':<8}{'C':>4}{'T':>6}{'D':>6}" + "".join(f"{p + ' Rmax':>11}" for p in POLICIES)
          + f"{'RTA RM':>9}{'RTA DM':>9}")
    for x in result["tasks"]:
        sims = "".join(
            f"{str(result['simulation'][p]['stats'][x['name']]['worst_response']) + ('!' if result['simulation'][p]['stats'][x['name']]['misses'] else ''):>11}"
            for p in POLICIES)
        rta = "".join(f"{result['response_time_analysis'][p][x['name']]['R']:>9}" for p in ("RM", "DM"))
        print(f"{x['name']:<8}{x['c']:>4}{x['t']:>6}{x['d']:>6}{sims}{rta}")
    print("(Rmax = pire temps de réponse simulé en ms ; ! = deadline manquée ; RTA = analyse exacte)")


def main():
    GANTT_DIR.mkdir(parents=True, exist_ok=True)
    studies = {
        "exemple": study("exemple", "Exemple de l'énoncé", EXAMPLE),
        "aeroport": study("aeroport", "Tâches du nœud C", AIRPORT),
        "edf_vs_rm": study("edf_vs_rm", "Deux tâches, charge élevée", EDF_VS_RM),
        "charge_090": study("charge_090", "Tâches du nœud C, charge ≈ 0,90", scaled(AIRPORT, 0.90)),
        "charge_095": study("charge_095", "Tâches du nœud C, charge ≈ 0,95", scaled(AIRPORT, 0.95)),
    }
    for result in studies.values():
        print_study(result)

    sweep = load_sweep(AIRPORT)
    print("\n== Montée en charge des tâches du nœud C (C multipliés, T et D fixes)")
    print(f"{'U visé':>7}{'U réel':>8}   " + "".join(f"{p:<26}" for p in POLICIES))
    for row in sweep:
        cells = "".join(f"{(', '.join(f'{k}:{v}' for k, v in row[p].items()) or 'OK'):<26}" for p in POLICIES)
        print(f"{row['target']:>7.2f}{row['utilization']:>8.3f}   {cells}")
    print("(nom:n = n deadlines manquées sur l'hyperpériode de 1000 ms)")

    out = OUT_DIR / "m5_scheduling.json"
    out.write_text(json.dumps({"studies": studies, "load_sweep": sweep}, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(f"\nRésultats : {out.relative_to(ROOT)} ; diagrammes : {GANTT_DIR.relative_to(ROOT)}/")


if __name__ == "__main__":
    main()
