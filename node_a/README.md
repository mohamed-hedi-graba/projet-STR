# Nœud A : vols, portes et bus

Le nœud A émet les événements de l'aéroport (retards, portes indisponibles, file de sécurité) vers le nœud C, protège les ressources partagées par sémaphores et applique les décisions que C lui renvoie. Il ne parle jamais au nœud B : c'est C qui interroge l'IA. Il est écrit en C avec les threads POSIX.

| Fichier | Contenu |
|---|---|
| `resources.c`, `resources.h` | Portes (sémaphore compteur + mutex PIP) et 5 bus (sémaphore compteur) |
| `node_a.c` | Le nœud : scénario, console, réception des décisions, application, mesures de charge |
| `../common/net.c` | Bibliothèque de messages : TCP, une ligne JSON par message, horloge monotone |
| `demo_resources.c` | Démonstration M4 : deux demandes simultanées, attente d'une porte, 8 groupes pour 5 bus |
| `race_experiment.c` | Expérience M4 : double allocation sans synchronisation, puis avec |
| `prio_inversion.c` | Expérience du chapitre 8 : inversion de priorité, PIP et PCP (droits root) |
| `scenarios/` | Scénarios rejouables : `tu701.txt`, `prof.txt`, `surcharge.txt` |

Résultats bruts : [`experiments/node_a/`](../experiments/node_a/).

## Lancement

Depuis la racine du dépôt, la démonstration complète lance B, C puis A :

```bash
./run_demo.sh              # scénario TU701
./run_demo.sh prof         # démonstration finale : retard 25 min, G12 indisponible, file 150
./run_demo.sh surcharge    # trois vols, événements doublés
./run_demo.sh live         # scénario "prof", puis console pour taper ses propres événements
./run_demo.sh bench        # montée en charge M7
```

Commandes de la console : `delay TU701 25`, `gate G12 down`, `queue 150`, `release G15`, `status`, `quit`.

Par défaut, A n'écoute que sur `127.0.0.1` et n'accepte les décisions que de l'adresse de C. Pour une démo sur plusieurs machines : `./node_a --bind 0.0.0.0 --c IP_DE_C:9103 ...` (et `--a-host IP_DE_A` côté C). Les passagers d'une décision viennent de l'état local de A, jamais du message, et un vol inconnu est ignoré.

Expériences M4, depuis `node_a/` :

```bash
make && ./demo_resources       # portes et bus, 7 vérifications
./race_experiment              # 10 000 essais x 30 répétitions par mode
sudo ./prio_inversion          # SCHED_FIFO : demande les droits root
```

## Threads du nœud A

| Thread | Rôle | Synchronisation |
|---|---|---|
| SCÉNARIO | Rejoue un fichier `t_ms commande` avec `clock_nanosleep` à date absolue (pas de dérive) | |
| CONSOLE | Événements tapés en direct | |
| RX | Reçoit les `DECISION` de C (port 9101) et les dépose dans un tampon borné | Producteur : sémaphores `empty`/`full` + mutex |
| W1, W2 | Retirent les décisions et les appliquent en parallèle | Consommateurs ; portes sous sémaphore + mutex |
| BUS | Un thread par trajet de bus (400 ms) | Sémaphore compteur de 5 bus, délai de 200 ms |

## Ressources partagées

Portes G12, G15, G18 : un sémaphore compteur vaut à tout instant le nombre de portes ouvertes et libres ; un mutex protège le choix et le marquage de la porte. On attend le sémaphore **avant** de prendre le mutex, jamais en le tenant, ce qui évite l'interblocage. Le mutex utilise l'héritage de priorité (`PTHREAD_PRIO_INHERIT`). Les 5 bus sont identiques : un sémaphore compteur suffit. Toute attente a un délai (`sem_timedwait`).

## Messages

| Sens | Port | Types | Connexion |
|---|---|---|---|
| A → C | 9103 | `FLIGHT_DELAY` (`flight_id`, `delay_min`, `connecting_passengers`), `GATE_UNAVAILABLE` (`gate`), `QUEUE_UPDATE` (`queue_people`) | une ligne par connexion |
| C → B → C | 9102 | `PREDICT` → `PREDICT_RESULT` (géré par C) | |
| C → A | 9101 | `DECISION` (porte, action, plan, risque, marge médiane) | une ligne par connexion |

Toutes les connexions utilisent `TCP_NODELAY`. Une décision `X-DEC` répond à l'événement `X` : sur une même machine, l'horloge monotone est commune aux trois nœuds, donc la latence A → C → B → C → A se mesure directement.

## Résultats

### M4 : double allocation de porte

Deux threads demandent une porte au même instant (barrière), G12 fermée, G15 et G18 libres. 10 000 essais × 30 répétitions ; « fenêtre » = attente artificielle entre tester et réserver.

| Mode | Fenêtre | Doubles allocations (total) | Par série de 10 000 |
|---|---|---:|---:|
| Sans synchronisation | 0 µs | 617 | 20,6 (0,21 %) |
| Sans synchronisation | 1 µs | 77 750 | 2 591,7 (25,9 %) |
| Sans synchronisation | 10 µs | 286 279 | 9 542,6 (95,4 %) |
| Mutex | 0 à 10 µs | 0 | 0 |
| Sémaphore + mutex (`resources.c`) | | 0 | 0 |

Sans fenêtre, le bug est rare mais réel ; plus le temps entre le test et la réservation est long, plus il est fréquent. Avec la section critique, aucune double allocation sur 300 000 essais par mode. Une réservation tient le mutex 110 ns en moyenne (p99 281 ns) : c'est le temps de blocage B qu'impose ce verrou aux autres tâches (chapitre 8).

### M7 : montée en charge

200 retards `FLIGHT_DELAY` par palier, envoyés à C à cadence fixe ; chacun suit A → C → B → C → A. Les retards alternent entre 0 et 60 min pour que le niveau de risque change, sinon C ne renvoie pas de décision.

| Cadence | Charge | Décisions reçues | Moyenne | p99 | Max |
|---:|---:|---:|---:|---:|---:|
| 10 msg/s | 1× | 200 / 200 | 5,6 ms | 9,5 ms | 9,9 ms |
| 100 msg/s | 10× | 198 / 200 | 4,4 ms | 7,9 ms | 8,3 ms |
| 1 000 msg/s | 100× | 27 / 200 | 175,6 ms | 336,6 ms | 336,6 ms |
| 10 000 msg/s | 1 000× | 12 / 200 | 215,2 ms | 307,4 ms | 307,4 ms |

Jusqu'à 100 messages/s, la latence reste sous 10 ms. Au-delà, le goulot est T3 sur le nœud C : chaque requête `PREDICT` (connexion comprise) prend environ 4 ms, soit 250 événements/s au plus. La file de T3 (64 places) se remplit, les événements en trop sont écartés par C et T3 manque 93 deadlines de 200 ms. A a livré tous ses messages (0 échec d'envoi) et reçu toutes les décisions envoyées (437). En temps réel, c'est la tâche la plus lente de la chaîne qui fixe la charge admissible.

### M8 : scénarios complets

| Scénario | Événement → décision de C reçue par A |
|---|---|
| TU701 | retard 20 min : 7,8 ms (risque 81,7 %, `CRITICAL`) ; G12 fermée → G15 : 0,90 ms |
| Démonstration finale | retard 25 min : 4,0 ms (risque 88,4 %, `CRITICAL`) ; G12 fermée → G15 : 0,45 ms |
| Surcharge (3 vols, événements doublés) | 6 décisions, moy. 13,5 ms, max 22,5 ms |

En surcharge, trois retards arrivent ensemble : T3 interroge B pour chacun à son tour, donc le troisième attend les deux premiers (≈ 22 ms au lieu de 8). À 300 ms, TU702 et TU703 passent en `CRITICAL` alors que les bus de TU701 roulent encore : un groupe de TU703 attend un bus environ 100 ms. Le sémaphore fait attendre sans perte ni double attribution. La file de sécurité ne change pas le risque : le nœud B ne l'utilise pas pour une correspondance intérieure (voir le README du nœud C).
