# Nœud C — Decision / Scheduler (Personne 2)

## M3 : tâches temps réel et threads POSIX

`rt_tasks.c` exécute le scénario TU701 avec cinq threads POSIX. Les tâches périodiques se réveillent à date absolue (`clock_nanosleep` + `TIMER_ABSTIME`), sans dérive. Les tâches sporadiques attendent un travail sur une file protégée par mutex et variable de condition.

| Tâche | Rôle | Type | Période | Deadline | Criticité | Priorité (DM) |
|---|---|---|---:|---:|---|---:|
| **ALERTE** | Alerte critique : porte indisponible | Sporadique | — | 50 ms | Critique | 90 |
| **T1** | Surveillance des vols | Périodique | 100 ms | 100 ms | Haute | 80 |
| **T4** | Décision et gestion des ressources | Sporadique | — | 100 ms | Haute | 79 |
| **T3** | Prédiction IA (appel du nœud B) | Sporadique | — | 200 ms | Haute | 70 |
| **T2** | Surveillance des files passagers | Périodique | 500 ms | 500 ms | Moyenne | 60 |

Les priorités suivent l'ordre Deadline Monotonic (deadline la plus courte = priorité la plus haute). Elles sont appliquées avec `SCHED_FIFO` si le programme a les droits root ; sinon, l'ordonnanceur Linux par défaut est utilisé et le programme l'indique.

**Chaînes d'activation**

```
T1 détecte un retard       ->  T3 demande le risque à B  ->  T4 décide (porte + action)
T1 détecte une porte perdue ->  ALERTE ferme la porte     ->  T4 réaffecte une porte
T2 détecte une nouvelle file ->  mise à jour de l'attente au contrôle (file / 10 pers./min)
```

L'état partagé (portes, file de sécurité, dernier risque par vol) est protégé par un mutex.

**Scénario rejoué** (temps compressé)

| Instant | Événement | Résultat |
|---:|---|---|
| 520 ms | 10:05 — TU701 retard 20 min | Risque 88,99 % `CRITICAL`, porte G12 conservée, plan prioritaire |
| 1 030 ms | 10:06 — porte G12 indisponible | Alerte, **G15 réservée** pour TU701 |
| 1 540 ms | 10:07 — file de sécurité à 150 personnes | Attente estimée 15 min |
| 2 050 ms | 10:08 — retard porté à 25 min | Risque 98,81 % `CRITICAL`, G15 conservée |

Si B est injoignable, T3 le signale et T4 décide quand même, par prudence, avec un traitement prioritaire.

## Lancement

Sous Linux ou WSL, depuis la racine du dépôt :

```bash
python -m node_b_ai.server          # terminal 1 : nœud B sur 127.0.0.1:9102
make -C node_c_sched run            # terminal 2 : compile et lance le scénario
```

Options : `node_c_sched/rt_tasks [--duration MS] [--b-host IP] [--b-port PORT] [--out FICHIER]`.

## Mesures

Exécution sous WSL2 (Ubuntu 24.04, gcc 13.3), `SCHED_OTHER`, durée 3 s. Résultats bruts : [`experiments/node_c_sched/m3_threads.json`](../experiments/node_c_sched/m3_threads.json).

| Tâche | Exécutions | C min (ms) | C moy (ms) | C max (ms) | Réponse max (ms) | Latence de démarrage max (ms) | Deadlines manquées |
|---|---:|---:|---:|---:|---:|---:|---:|
| T1 | 31 | 0,000 | 0,006 | 0,057 | 0,106 | 0,106 | 0 |
| T2 | 7 | 0,000 | 0,006 | 0,039 | 0,123 | 0,084 | 0 |
| T3 | 2 | 1,772 | 1,850 | 1,927 | 1,976 | 0,107 | 0 |
| T4 | 3 | 0,001 | 0,001 | 0,002 | 0,051 | 0,049 | 0 |
| ALERTE | 1 | 0,001 | 0,001 | 0,001 | 0,048 | 0,046 | 0 |

- T3 est la tâche la plus longue, car elle attend la réponse réseau de B (~1,9 ms). Cela reste très loin de sa deadline de 200 ms.
- Le temps **événement → décision** est de 52 à 82 ms. Il est dominé par l'attente du prochain réveil de T1 (période de 100 ms), et non par le calcul.
- Ces mesures portent sur un système peu chargé, sans `SCHED_FIFO`. Elles ne constituent pas un pire cas garanti (WCET).

## M5 : ordonnancement RM, DM et EDF

`scheduler_sim.py` est un simulateur discret (pas de 1 ms, un processeur, préemption) qui compare les trois politiques :

| Politique | Qui passe en premier | Priorité |
|---|---|---|
| **RM** (Rate Monotonic) | La période la plus courte | Fixe |
| **DM** (Deadline Monotonic) | La deadline relative la plus courte | Fixe |
| **EDF** (Earliest Deadline First) | La deadline absolue la plus proche | Dynamique |

Toutes les tâches sont activées ensemble à t = 0 (instant critique). Un travail en retard continue son exécution : le dépassement est compté et son temps de réponse réel est conservé. Pour RM et DM, chaque résultat est vérifié par l'**analyse du temps de réponse** (RTA, R = C + Σ ⌈R/Tj⌉·Cj) ; simulation et analyse donnent les mêmes valeurs dans tous les cas étudiés.

```bash
python node_c_sched/scheduler_sim.py   # depuis la racine, Python standard uniquement
```

Sorties : [`experiments/node_c_sched/m5_scheduling.json`](../experiments/node_c_sched/m5_scheduling.json) et les diagrammes de Gantt dans [`experiments/node_c_sched/gantt/`](../experiments/node_c_sched/gantt/).

### 1. Exemple de l'énoncé : validation manuelle

T1 (C=5, T=20), T2 (C=10, T=50), T3 (C=20, T=100), avec D = T.

U = 5/20 + 10/50 + 20/100 = **0,65** ≤ 3·(2^(1/3) − 1) = **0,78** : RM est garanti.

Calcul à la main (RM) : R1 = 5 ; R2 = 10 + ⌈15/20⌉·5 = 15 ; R3 = 20 + ⌈40/20⌉·5 + ⌈40/50⌉·10 = **40**. Le simulateur trouve les mêmes valeurs. Comme D = T, DM et EDF donnent ici exactement le même ordre que RM.

![Exemple de l'énoncé](../experiments/node_c_sched/gantt/exemple.svg)

### 2. Tâches du nœud C : pourquoi DM plutôt que RM

Les tâches sporadiques sont modélisées par leur intervalle minimal d'activation. Les C sont des **budgets d'étude** (pire cas supposé sur un calculateur embarqué chargé), bien plus grands que les temps mesurés en M3.

| Tâche | C | T | D | RM : réponse max | DM : réponse max | EDF : réponse max |
|---|---:|---:|---:|---:|---:|---:|
| T1 | 20 | 100 | 100 | 20 | 30 | 30 |
| T4 | 15 | 200 | 100 | 35 | 45 | 45 |
| T3 | 30 | 250 | 200 | 65 | 75 | 75 |
| T2 | 40 | 500 | 500 | 125 | 135 | 135 |
| ALERTE | 10 | 1000 | **50** | **135 ✕** | 10 | 10 |

U = 0,485 seulement, et pourtant **RM rate l'alerte**. RM classe les tâches par période : l'alerte, rare (T = 1000 ms), passe en dernier alors que sa deadline est de 50 ms. DM et EDF la traitent en premier, et toutes les deadlines sont respectées. Avec des deadlines inférieures aux périodes, la borne de RM ne suffit plus : c'est la deadline qui doit fixer la priorité.

![Tâches du nœud C](../experiments/node_c_sched/gantt/aeroport.svg)

### 3. Charge élevée : quand EDF fait mieux que DM

T1 (C=2, T=D=5) et T2 (C=4, T=D=7) : U = **0,971**, au-dessus de la borne RM (0,83) mais sous 1.

- **RM / DM** : T1 interrompt toujours T2, qui finit à 8 ms et manque sa deadline de 7 ms.
- **EDF** : à t = 5, la deadline de T2 (7) est plus proche que celle du nouveau T1 (10). T2 continue et finit à 6, puis T1 finit à 8, avant sa deadline de 10. Aucun dépassement.

Avec D = T, EDF est optimal jusqu'à U = 1.

![Deux tâches, charge élevée](../experiments/node_c_sched/gantt/edf_vs_rm.svg)

### 4. Montée en charge des tâches du nœud C

Les C sont multipliés pour viser une charge U, avec T et D fixes. Nombre de deadlines manquées sur 1 000 ms :

| U | RM | DM | EDF |
|---:|---|---|---|
| 0,50 – 0,95 | ALERTE : 1 | OK | OK |
| 1,00 | T2 : 1, ALERTE : 1 | T2 : 1 | T2 : 1 |
| 1,10 | T2 : 2, ALERTE : 1 | T4 : 1, T3 : 2, T2 : 2 | T1 : 3, T4 : 2, T3 : 3, T2 : 2 |

- **RM** rate l'alerte critique dès la plus faible charge.
- **DM et EDF** tiennent toutes les deadlines jusqu'à U ≈ 0,95. À U ≈ 0,90, la tâche la plus exposée sous DM est T2 (474 ms pour une deadline de 500 ms).
- À U ≈ 1,00, même EDF manque une deadline. Avec D < T, la condition U ≤ 1 ne suffit plus.
- En **surcharge** (U = 1,10) :
  - DM sacrifie les tâches les moins prioritaires (T2, T3, T4) mais protège T1 et l'alerte.
  - EDF répartit les dépassements sur presque toutes les tâches (effet domino).
  - C'est pourquoi DM est retenu pour le nœud C : le comportement en surcharge reste prévisible pour les tâches critiques.

Diagrammes sous forte charge : [U ≈ 0,90](../experiments/node_c_sched/gantt/charge_090.svg) · [U ≈ 0,95](../experiments/node_c_sched/gantt/charge_095.svg).
