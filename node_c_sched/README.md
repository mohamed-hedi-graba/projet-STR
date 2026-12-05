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
