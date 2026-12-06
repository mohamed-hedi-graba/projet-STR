# Nœud C : décision et ordonnancement

Le nœud C reçoit les événements de l'aéroport, demande au nœud B la probabilité que chaque groupe de passagers manque sa correspondance, puis choisit la porte et l'action pour chaque vol et transmet sa décision au nœud A. Ses traitements sont des threads POSIX à priorités fixes, avec des deadlines vérifiées à chaque exécution.

| Fichier | Contenu |
|---|---|
| `rt_tasks.c` | Le nœud C : threads T1 à T4, alerte critique, réception réseau, appels au nœud B, décision |
| `scheduler_sim.py` | Simulateur RM / DM / EDF avec diagrammes de Gantt (M5) |
| `Makefile` | Compilation (`gcc -pthread`) |

Résultats bruts : [`experiments/node_c_sched/`](../experiments/node_c_sched/).

## Lancement

Depuis la racine du dépôt. Compiler une fois, puis démarrer le nœud B dans un autre terminal :

```bash
make -C node_c_sched
PYTHONPATH=node_b_ai/src python -m node_b.server       # nœud B sur 127.0.0.1:9102
```

| Usage | Commande |
|---|---|
| Scénario TU701 joué par C (M3) | `make -C node_c_sched run` |
| Ordre fixe ou ordre guidé par l'IA (M6) | `node_c_sched/rt_tasks --m6 --priority ia --t4-work 30` |
| Système distribué avec le nœud A (M7) | `node_c_sched/rt_tasks --listen 9103 --a-port 9101 --priority ia` |
| Étude RM / DM / EDF (M5) | `python node_c_sched/scheduler_sim.py` (sans le nœud B) |

| Option | Effet |
|---|---|
| `--listen PORT` | Reçoit les événements du nœud A sur ce port au lieu de jouer le scénario interne |
| `--a-port PORT` | Envoie chaque nouvelle décision au nœud A (`--a-host` pour une autre machine) |
| `--m6` | Trois retards simultanés : TU702, TU703, puis TU701 |
| `--priority fixe` ou `ia` | Ordre de la file de T4 : arrivée, ou niveau de risque puis risque |
| `--t4-work MS` | Durée simulée d'une décision (recherche de porte, trajet, notification) |
| `--duration MS`, `--out FICHIER` | Durée de l'exécution et fichier de résultats JSON |
| `--b-host IP`, `--b-port PORT` | Adresse du nœud B (127.0.0.1:9102 par défaut) |

Au démarrage, le nœud C interroge le nœud B (`HEALTH`) et affiche la version de son modèle, ou indique qu'il est injoignable. Ctrl+C arrête le nœud proprement et écrit les résultats.

## Tâches

| Tâche | Rôle | Type | Période | Deadline | Priorité |
|---|---|---|---:|---:|---:|
| ALERTE | Ferme une porte indisponible et demande la réaffectation du vol | Sporadique | | 50 ms | 90 |
| T1 | Surveille les vols : retards, portes perdues | Périodique | 100 ms | 100 ms | 80 |
| T4 | Choisit la porte et l'action, informe le nœud A | Sporadique | | 100 ms | 79 |
| T3 | Demande le risque au nœud B (requête `PREDICT`) | Sporadique | | 200 ms | 70 |
| T2 | Met à jour la file du contrôle de sécurité (10 personnes par minute) | Périodique | 500 ms | 500 ms | 60 |
| RX | Reçoit les messages du nœud A, ignore les doublons | Sporadique | | | |

Les priorités suivent Deadline Monotonic : la deadline la plus courte passe en premier. Elles s'appliquent avec `SCHED_FIFO` quand le programme a les droits root, sinon avec l'ordonnanceur par défaut, ce que le programme affiche au démarrage. T1 et T2 se réveillent à date absolue (`clock_nanosleep`), donc leurs périodes ne dérivent pas. Les tâches sporadiques attendent leur travail dans une file protégée par un mutex et une variable de condition. Un second mutex protège l'état partagé : portes, file de sécurité et dossier de chaque vol.

```
T1 ou A : retard           -> T3 interroge B   -> T4 décide
T1 ou A : porte fermée     -> ALERTE           -> T4 réaffecte le vol
A : nouvelle file          -> T2 recalcule l'attente au contrôle
```

En mode distribué, le nœud A surveille les vols : T1 garde sa période mais n'a rien à traiter, et chaque `FLIGHT_DELAY` reçu par RX active T3.

## Interrogation du nœud B

T3 ouvre une connexion par requête, envoie un `PREDICT` et attend le `PREDICT_RESULT` 150 ms au plus, sous sa deadline de 200 ms. Le contrat complet est dans [`docs/protocol.md`](../docs/protocol.md).

Pour les vols du scénario, le nœud C décrit lui-même la correspondance au hub d'Atlanta (ATL), un samedi de décembre, compagnie DL. Le retard annoncé devient `inbound.dep_delay` : le nœud B utilise alors ses modèles établis après le départ du vol entrant (`postdep`).

| Vol | Passagers | Transfert | Escale prévue | Vol entrant | Vol sortant |
|---|---:|---|---:|---|---|
| TU701 | 35 | concourse T vers F | 40 min | ORD, 606 miles, 8 h vers 10 h | MIA, 594 miles, 11 h |
| TU702 | 24 | concourse B vers C | 55 min | DFW, 731 miles, 7 h vers 10 h | BOS, 946 miles, 11 h |
| TU703 | 28 | concourse A vers D | 40 min | JFK, 760 miles, 8 h vers 10 h | LAX, 1 946 miles, 11 h |

```json
{"type":"PREDICT","request_id":"C-1-TU701","airport_code":"ATL","transfer_type":"D2D","arrival_concourse":"T","departure_concourse":"F","scheduled_layover_min":40,"inbound":{"origin":"ORD","op_unique_carrier":"DL","distance":606,"crs_elapsed_time":118,"crs_dep_hour":8,"crs_arr_hour":10,"month":12,"day_of_week":6,"dep_delay":20},"outbound":{"dest":"MIA","op_unique_carrier":"DL","distance":594,"crs_dep_hour":11,"month":12,"day_of_week":6}}
```

Le nœud A peut décrire n'importe quel autre vol : si son `FLIGHT_DELAY` contient un objet `predict`, T3 l'envoie tel quel au nœud B. Cette description ne vaut que pour ce message ; sans elle, le nœud C reprend sa propre description du vol avec le nouveau retard. Un vol inconnu sans description est traité par prudence, sans appel au nœud B.

## Décision de T4

La porte change seulement si la porte du vol est fermée : T4 réserve alors la première porte libre. Un vol dont C ne suit pas la porte garde la sienne, gérée par A.

| Niveau reçu de B (`risk_tier`) | Action |
|---|---|
| `CRITICAL` (risque ≥ 0,75) | Plan prioritaire : trajet guidé et notification immédiate des passagers |
| `HIGH` (0,40 à 0,75) | Surveillance renforcée et notification |
| `MODERATE` (0,20 à 0,40) | Notification des passagers |
| `LOW` (< 0,20) | Suivi normal |
| Pas de réponse de B | Traitement prioritaire par prudence |

T4 garde le plan en cours de chaque vol. Un nouveau niveau démarre, renforce ou allège le plan ; le même niveau laisse le plan actif. A n'est prévenu que si quelque chose change : nouveau plan, nouveau niveau, nouvelle porte ou risque qui varie d'au moins 0,5 point.

## Messages échangés avec le nœud A

Une ligne JSON par connexion TCP (8 192 octets au plus), avec l'enveloppe commune `id`, `type`, `origin`, `timestamp_ns` et `payload`.

| Sens | Port | Types |
|---|---|---|
| A → C | 9103 | `FLIGHT_DELAY` (`flight_id`, `delay_min`, et en option `connecting_passengers` et `predict`), `GATE_UNAVAILABLE` (`gate`), `QUEUE_UPDATE` (`queue_people`) |
| C → A | 9101 | `DECISION` |

```json
{"id":"A-TU701-0","type":"FLIGHT_DELAY","origin":"A","timestamp_ns":1,"payload":{"flight_id":"TU701","delay_min":20}}
{"id":"A-GATE-1","type":"GATE_UNAVAILABLE","origin":"A","timestamp_ns":1,"payload":{"gate":"G12"}}
{"id":"A-GATE-1-DEC","type":"DECISION","origin":"C","timestamp_ns":463799814412,"payload":{"flight_id":"TU701","gate_action":"REASSIGN","gate":"G15","action":"PRIORITY_PLAN","plan":"ACTIVE","risk":0.817015,"risk_level":"CRITICAL","slack_p50_min":-14.0,"connecting_passengers":35}}
```

`gate_action` vaut `KEEP`, `REASSIGN`, `UNCHANGED` ou `NO_FREE_GATE`. `action` vaut `PRIORITY_PLAN`, `REINFORCED_MONITORING`, `NOTIFY`, `NORMAL_FOLLOW_UP` ou `CAUTIOUS_PRIORITY`. `plan` vaut `NEW`, `ACTIVE`, `ESCALATED` ou `DOWNGRADED`. `slack_p50_min` est la marge médiane prévue par le nœud B : négative, elle annonce une correspondance manquée.

## Résultats

Mesures sans `SCHED_FIFO`, sur une machine peu chargée, avec le nœud B en local. Ce sont des temps observés, pas des pires cas garantis (WCET).

### M3 : scénario TU701

| Instant | Événement | Décision |
|---:|---|---|
| 520 ms | 10:05, TU701 retardé de 20 min | Risque 81,70 % `CRITICAL`, marge médiane de -14 min : plan prioritaire, porte G12 conservée |
| 1 030 ms | 10:06, porte G12 indisponible | Alerte, puis G15 réservée pour TU701 |
| 1 540 ms | 10:07, file de 150 personnes | Attente au contrôle portée à 15 min |
| 2 050 ms | 10:08, retard porté à 25 min | Risque 88,42 % `CRITICAL`, marge de -20 min : plan déjà actif, G15 conservée |

| Tâche | Exécutions | C moyen (ms) | C max (ms) | Réponse max (ms) | Deadlines manquées |
|---|---:|---:|---:|---:|---:|
| T1 | 26 | 0,010 | 0,096 | 0,445 | 0 |
| T2 | 7 | 0,007 | 0,044 | 0,135 | 0 |
| T3 | 2 | 2,224 | 2,362 | 2,419 | 0 |
| T4 | 3 | 0,007 | 0,013 | 0,078 | 0 |
| ALERTE | 1 | 0,002 | 0,002 | 0,063 | 0 |

La hausse du risque à 10:08 vient du retard seul. La file du contrôle de sécurité, suivie par T2, n'entre pas dans le calcul du nœud B : celui-ci prévoit l'attente aux douanes à partir de données historiques, et TU701 est une correspondance intérieure sans nouveau contrôle. Doubler la file ne change donc pas le risque.

T3 est la tâche la plus longue parce qu'elle attend la réponse du nœud B, environ 2,4 ms connexion comprise, pour une deadline de 200 ms. Entre l'événement et la décision, il s'écoule 52 à 83 ms. Ce délai vient presque entièrement de l'attente du prochain réveil de T1 (période de 100 ms) ; le calcul lui-même prend environ 2,5 ms. Raccourcir la période de T1 réduirait ce délai, au prix de plus de réveils.

Avec le nœud B arrêté, T3 constate l'échec de connexion en 0,15 ms environ et T4 décide quand même, par prudence : les trois décisions du scénario sont prises, sans deadline manquée.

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

TU702, TU703 et TU701 sont retardés au même instant ; T3 interroge le nœud B pour les trois, puis les dépose ensemble dans la file de T4, dans l'ordre le plus défavorable pour TU701. Le nœud B classe TU701 en `CRITICAL` (81,70 %), TU703 en `HIGH` (47,26 %) et TU702 en `LOW` (5,44 %). Toutes les décisions de T4 ont la même priorité DM : l'IA ne fait que départager des travaux de même urgence. Temps de réponse de T4, pour une deadline de 100 ms :

| Coût d'une décision | Ordre | 1er | 2e | 3e |
|---|---|---|---|---|
| 30 ms | Fixe | TU702 : 30 ms | TU703 : 60 ms | TU701 : 90 ms |
| 30 ms | IA | TU701 : 30 ms | TU703 : 60 ms | TU702 : 90 ms |
| 40 ms | Fixe | TU702 : 40 ms | TU703 : 80 ms | TU701 : 120 ms (manquée) |
| 40 ms | IA | TU701 : 40 ms | TU703 : 80 ms | TU702 : 120 ms (manquée) |

À 30 ms par décision, TU701 obtient sa décision en 30 ms au lieu de 90. À 40 ms, trois décisions demandent 120 ms et une deadline est manquée dans les deux cas. L'ordre fixe fait manquer le vol critique ; l'ordre IA fait manquer TU702, dont le risque n'est que de 5 %. La priorité guidée par l'IA ne crée pas de temps de calcul : elle choisit quel vol subit le retard. Seuls l'ordonnancement et une charge maîtrisée garantissent les deadlines.

### M7 : mode distribué

Essai avec un nœud A simulé : trois retards de TU701, TU702 et TU703 répétés trois fois, la fermeture de G12, une nouvelle file, le retard de TU701 porté à 25 min, un vol AF682 décrit en entier par A (arrivée internationale au concourse F), un vol XX999 sans description, puis un doublon et un message invalide.

| Mesure | Valeur |
|---|---|
| Messages acceptés | 12 `FLIGHT_DELAY`, 1 `GATE_UNAVAILABLE`, 1 `QUEUE_UPDATE` |
| Doublon et message invalide | Ignorés tous les deux |
| Décisions envoyées à A | 7 sur 13 décisions, aucun échec d'envoi |
| Réception → décision | 2,4 ms en moyenne, 3,7 ms au maximum, appel au nœud B compris |
| Deadlines manquées | 0 |

Les 6 décisions non envoyées répétaient un plan déjà actif, avec le même risque. Quand A a signalé la fermeture de G12, C a réservé G15 pour TU701 et l'a annoncé à A. Quand le retard de TU701 est passé à 25 min, C a envoyé le nouveau risque (88,42 %) même si le plan restait le même. AF682, décrit par A, est classé `HIGH` (65,65 %, marge médiane de -9 min) ; XX999, que ni A ni C ne décrivent, reçoit un traitement prioritaire par prudence. Décisions reçues par A : [`m7_decisions_recues_par_A.jsonl`](../experiments/node_c_sched/m7_decisions_recues_par_A.jsonl).
