# Nœud C : décision et ordonnancement

Le nœud C reçoit les événements de l'aéroport et le risque calculé par le nœud B. Il choisit la porte et l'action pour chaque vol, puis transmet sa décision au nœud A. Ses traitements sont des threads POSIX à priorités fixes, avec des deadlines vérifiées à chaque exécution.

| Fichier | Contenu |
|---|---|
| `rt_tasks.c` | Le nœud C : threads T1 à T4, alerte critique, réception réseau, décision |
| `scheduler_sim.py` | Simulateur RM / DM / EDF avec diagrammes de Gantt (M5) |
| `Makefile` | Compilation (`gcc -pthread`) |

Résultats bruts : [`experiments/node_c_sched/`](../experiments/node_c_sched/).

## Lancement

Depuis la racine du dépôt. Compiler une fois :

```bash
make -C node_c_sched
```

| Usage | Commandes |
|---|---|
| Scénario TU701 joué par C (M3) | `python -m node_b_ai.server`, puis `make -C node_c_sched run` |
| Ordre fixe ou ordre guidé par l'IA (M6) | `python -m node_b_ai.server`, puis `node_c_sched/rt_tasks --m6 --priority ia --t4-work 30` |
| Système distribué A → B → C (M7) | `python -m node_b_ai.server --scheduler 127.0.0.1 9103`, puis `node_c_sched/rt_tasks --listen 9103 --a-port 9101 --priority ia` |
| Étude RM / DM / EDF (M5) | `python node_c_sched/scheduler_sim.py` |

| Option | Effet |
|---|---|
| `--listen PORT` | Reçoit les messages de A et de B sur ce port au lieu de jouer le scénario interne |
| `--a-port PORT` | Envoie chaque nouvelle décision au nœud A (`--a-host` pour une autre machine) |
| `--m6` | Trois retards simultanés : TU702, TU703, puis TU701 |
| `--priority fixe` ou `ia` | Ordre de la file de T4 : arrivée, ou niveau de risque puis risque |
| `--t4-work MS` | Durée simulée d'une décision (recherche de porte, trajet, notification) |
| `--duration MS`, `--out FICHIER` | Durée de l'exécution et fichier de résultats JSON |
| `--b-host IP`, `--b-port PORT` | Adresse du nœud B (127.0.0.1:9102 par défaut) |

Ctrl+C arrête le nœud proprement et écrit les résultats.

## Tâches

| Tâche | Rôle | Type | Période | Deadline | Priorité |
|---|---|---|---:|---:|---:|
| ALERTE | Ferme une porte indisponible et demande la réaffectation du vol | Sporadique | | 50 ms | 90 |
| T1 | Surveille les vols : retards, portes perdues | Périodique | 100 ms | 100 ms | 80 |
| T4 | Choisit la porte et l'action, informe le nœud A | Sporadique | | 100 ms | 79 |
| T3 | Demande le risque au nœud B | Sporadique | | 200 ms | 70 |
| T2 | Met à jour la file du contrôle de sécurité (10 personnes par minute) | Périodique | 500 ms | 500 ms | 60 |
| RX | Reçoit les messages de A et de B, ignore les doublons | Sporadique | | | |

Les priorités suivent Deadline Monotonic : la deadline la plus courte passe en premier. Elles s'appliquent avec `SCHED_FIFO` quand le programme a les droits root, sinon avec l'ordonnanceur par défaut, ce que le programme affiche au démarrage. T1 et T2 se réveillent à date absolue (`clock_nanosleep`), donc leurs périodes ne dérivent pas. Les tâches sporadiques attendent leur travail dans une file protégée par un mutex et une variable de condition. Un second mutex protège l'état partagé : portes, file de sécurité et dossier de chaque vol.

```
T1 : retard détecté        -> T3 interroge B   -> T4 décide
T1 ou A : porte fermée     -> ALERTE           -> T4 réaffecte le vol
A : nouvelle file          -> T2 recalcule l'attente au contrôle
B : risque poussé sur 9103 -> RX               -> T4 décide
```

En mode distribué, A surveille les vols et B envoie lui-même le risque : T1 et T3 restent actifs mais n'ont rien à traiter.

## Décision de T4

La porte change seulement si la porte du vol est fermée : T4 réserve alors la première porte libre. Un vol dont C ne suit pas la porte garde la sienne, gérée par A.

| Niveau reçu de B | Action |
|---|---|
| `CRITICAL` (risque ≥ 0,75) | Plan prioritaire : trajet guidé et notification immédiate des passagers |
| `ELEVATED` (0,40 à 0,75) | Surveillance renforcée et notification |
| `NORMAL` (< 0,40) | Suivi normal |
| Pas de réponse de B | Traitement prioritaire par prudence |

T4 garde le plan en cours de chaque vol. Un nouveau niveau démarre, renforce ou allège le plan ; le même niveau laisse le plan actif. A n'est prévenu que si quelque chose change : nouveau plan, nouveau niveau ou nouvelle porte.

## Messages échangés

Une ligne JSON par connexion TCP, avec l'enveloppe commune `id`, `type`, `origin`, `timestamp_ns` et `payload`.

| Sens | Port | Types |
|---|---|---|
| B → C | 9103 | `RISK_RESULT` |
| A → C | 9103 | `GATE_UNAVAILABLE` (`gate`), `QUEUE_UPDATE` (`queue_people`) |
| C → A | 9101 | `DECISION` |

```json
{"id":"A-GATE-1","type":"GATE_UNAVAILABLE","origin":"A","timestamp_ns":1,"payload":{"gate":"G12"}}
{"id":"A-GATE-1-DEC","type":"DECISION","origin":"C","timestamp_ns":18608881569059,"payload":{"flight_id":"TU701","gate_action":"REASSIGN","gate":"G15","action":"PRIORITY_PLAN","plan":"ACTIVE","risk":0.988090,"risk_level":"CRITICAL","connecting_passengers":35}}
```

`gate_action` vaut `KEEP`, `REASSIGN`, `UNCHANGED` ou `NO_FREE_GATE`. `plan` vaut `NEW`, `ACTIVE`, `ESCALATED` ou `DOWNGRADED`.

## Résultats

Mesures sans `SCHED_FIFO`, sur une machine peu chargée. Ce sont des temps observés, pas des pires cas garantis (WCET).

### M3 : scénario TU701

| Instant | Événement | Décision |
|---:|---|---|
| 520 ms | 10:05, TU701 retardé de 20 min | Risque 88,99 % `CRITICAL` : plan prioritaire, porte G12 conservée |
| 1 030 ms | 10:06, porte G12 indisponible | Alerte, puis G15 réservée pour TU701 |
| 1 540 ms | 10:07, file de 150 personnes | Attente au contrôle portée à 15 min |
| 2 050 ms | 10:08, retard porté à 25 min | Risque 98,81 % `CRITICAL` : plan déjà actif, G15 conservée |

| Tâche | Exécutions | C moyen (ms) | C max (ms) | Réponse max (ms) | Deadlines manquées |
|---|---:|---:|---:|---:|---:|
| T1 | 31 | 0,006 | 0,057 | 0,106 | 0 |
| T2 | 7 | 0,006 | 0,039 | 0,123 | 0 |
| T3 | 2 | 1,850 | 1,927 | 1,976 | 0 |
| T4 | 3 | 0,001 | 0,002 | 0,051 | 0 |
| ALERTE | 1 | 0,001 | 0,001 | 0,048 | 0 |

T3 est la tâche la plus longue parce qu'elle attend la réponse de B, environ 1,9 ms pour une deadline de 200 ms. Entre l'événement et la décision, il s'écoule 52 à 82 ms. Ce délai vient presque entièrement de l'attente du prochain réveil de T1 (période de 100 ms) ; le calcul lui-même prend environ 2 ms. Raccourcir la période de T1 réduirait ce délai, au prix de plus de réveils.

### M5 : RM, DM ou EDF

`scheduler_sim.py` simule un processeur pas à pas (1 ms), avec préemption, toutes les tâches activées à t = 0. Pour RM et DM, chaque temps de réponse est recalculé par l'analyse exacte R = C + Σ ⌈R/Tj⌉·Cj ; simulation et calcul donnent les mêmes valeurs partout.

Exemple de l'énoncé, T1 (5/20), T2 (10/50), T3 (20/100) : U = 0,65, sous la borne RM de 0,78. Le calcul à la main donne R3 = 20 + 2·5 + 1·10 = 40 ms, comme la simulation. Avec D = T, les trois politiques produisent le même ordre.

![Exemple de l'énoncé](../experiments/node_c_sched/gantt/exemple.svg)

Pour les tâches du nœud C, les temps d'exécution C sont des budgets d'étude, bien plus grands que les temps mesurés en M3, afin de charger le processeur :

| Tâche | C | T | D | Réponse max RM | Réponse max DM | Réponse max EDF |
|---|---:|---:|---:|---:|---:|---:|
| T1 | 20 | 100 | 100 | 20 | 30 | 30 |
| T4 | 15 | 200 | 100 | 35 | 45 | 45 |
| T3 | 30 | 250 | 200 | 65 | 75 | 75 |
| T2 | 40 | 500 | 500 | 125 | 135 | 135 |
| ALERTE | 10 | 1000 | 50 | 135 (manquée) | 10 | 10 |

Le processeur n'est occupé qu'à 48,5 %, et RM manque pourtant l'alerte. RM classe les tâches par période ; l'alerte est rare (une fois par seconde au plus), donc elle passe en dernier malgré sa deadline de 50 ms. DM et EDF la traitent d'abord et respectent toutes les deadlines.

![Tâches du nœud C](../experiments/node_c_sched/gantt/aeroport.svg)

Avec deux tâches très chargées, T1 (2/5) et T2 (4/7), U = 0,971 : RM et DM manquent la deadline de T2 (fin à 8 ms pour 7), alors qu'EDF laisse T2 finir à 6 ms parce que sa deadline absolue est plus proche que celle du nouveau T1.

![Deux tâches, charge élevée](../experiments/node_c_sched/gantt/edf_vs_rm.svg)

En augmentant les C des tâches du nœud C (T et D fixes), sur 1 000 ms :

| Charge U | RM | DM | EDF |
|---:|---|---|---|
| 0,50 à 0,95 | ALERTE manquée | Aucun dépassement | Aucun dépassement |
| 1,00 | T2 et ALERTE manquées | T2 manquée | T2 manquée |
| 1,10 | T2 (2) et ALERTE | T4, T3 (2), T2 (2) | T1 (3), T4 (2), T3 (3), T2 (2) |

DM et EDF se valent jusqu'à 0,95. En surcharge, DM abandonne les tâches les moins urgentes et protège T1 et l'alerte, tandis qu'EDF fait manquer presque toutes les tâches. Le nœud C utilise donc DM : son comportement en surcharge reste prévisible pour les tâches critiques. Diagrammes à forte charge : [U ≈ 0,90](../experiments/node_c_sched/gantt/charge_090.svg), [U ≈ 0,95](../experiments/node_c_sched/gantt/charge_095.svg).

### M6 : ordre fixe ou ordre guidé par l'IA

TU702, TU703 et TU701 sont retardés au même instant et arrivent à T4 dans cet ordre, le plus défavorable pour TU701. Toutes les décisions de T4 ont la même priorité DM : l'IA ne fait que départager des travaux de même urgence. Temps de réponse de T4, pour une deadline de 100 ms :

| Coût d'une décision | Ordre | 1er | 2e | 3e |
|---|---|---|---|---|
| 30 ms | Fixe | TU702 : 30 ms | TU703 : 60 ms | TU701 : 90 ms |
| 30 ms | IA | TU701 : 30 ms | TU703 : 60 ms | TU702 : 90 ms |
| 40 ms | Fixe | TU702 : 40 ms | TU703 : 80 ms | TU701 : 120 ms (manquée) |
| 40 ms | IA | TU701 : 40 ms | TU703 : 80 ms | TU702 : 120 ms (manquée) |

À 30 ms par décision, TU701 (89 % de risque) obtient sa décision en 30 ms au lieu de 90. À 40 ms, trois décisions demandent 120 ms et une deadline est manquée dans les deux cas. L'ordre fixe fait manquer le vol critique ; l'ordre IA fait manquer TU702, dont le risque n'est que de 22 %. La priorité guidée par l'IA ne crée pas de temps de calcul : elle choisit quel vol subit le retard. Seuls l'ordonnancement et une charge maîtrisée garantissent les deadlines.

### M7 : réception et envoi des décisions

Essai avec un nœud A simulé : 16 résultats de B, une porte fermée et une nouvelle file envoyées par A, puis un doublon et un message invalide.

| Mesure | Valeur |
|---|---|
| Messages acceptés | 16 `RISK_RESULT`, 1 `GATE_UNAVAILABLE`, 1 `QUEUE_UPDATE` |
| Doublon et message invalide | Ignorés tous les deux |
| Décisions envoyées à A | 4 sur 17 décisions, aucun échec d'envoi |
| Réception → décision | 0,10 ms en moyenne, 0,37 ms au maximum |
| Deadlines manquées | 0 |

Les 13 décisions non envoyées répétaient un plan déjà actif. Quand A a signalé la fermeture de G12, C a réservé G15 pour TU701 et l'a annoncé à A. Décisions reçues par A : [`m7_decisions_recues_par_A.jsonl`](../experiments/node_c_sched/m7_decisions_recues_par_A.jsonl).
