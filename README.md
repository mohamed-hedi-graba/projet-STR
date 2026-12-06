# AI Smart Airport

### Système temps réel distribué de gestion intelligente des correspondances

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![C](https://img.shields.io/badge/C-POSIX%20threads-A8B9CC?logo=c&logoColor=black)
![LightGBM](https://img.shields.io/badge/LightGBM-4.6.0-02569B)
[![GitHub](https://img.shields.io/badge/GitHub-projet--STR-181717?logo=github)](https://github.com/mohamed-hedi-graba/projet-STR)

Projet du module **Systèmes Temps Réel**, INSAT, Université de Carthage.

Un aéroport simulé reçoit des retards, des fermetures de portes et des files au contrôle. Une IA entraînée sur des vols réels estime le risque qu'un groupe de passagers rate sa correspondance, puis un ordonnanceur temps réel décide de l'action avant sa deadline.

![Interface de démonstration : le tarmac du concourse T, les trois nœuds et le tableau des arrivées](docs/images/demo.png)

## Démarrage rapide

Linux ou WSL (Ubuntu), avec Python 3.11 ou plus récent, `gcc` et `make`.

```bash
git clone https://github.com/mohamed-hedi-graba/projet-STR.git
cd projet-STR
./run_gui.sh
```

Ouvrir **http://localhost:8080** et cliquer sur **Lancer la démo**. Le premier lancement installe les dépendances dans `.venv` (environ une minute). `Ctrl+C` arrête tout.

Le menu **Événement** envoie un retard, une fermeture de porte ou une file au contrôle. **Trois vols critiques en même temps** demande 6 bus pour 5 : la sixième demande abandonne après 200 ms, ce qui montre le sémaphore des bus.

## Scénario

Le vol **TU701** arrive à Atlanta ; 35 passagers ont une correspondance pour Miami 40 min plus tard.

| Heure | Événement | Réaction du système |
|---|---|---|
| 10:05 | TU701 annonce 20 min de retard | Risque de **81,7 %** (`CRITICAL`) : plan prioritaire |
| 10:06 | La porte G12 devient indisponible | Alerte, puis réservation de **G15** |
| 10:07 | 150 personnes au contrôle de sécurité | Attente estimée à 15 min |
| 10:08 | Le retard passe à 25 min | Risque de **88,4 %**, plan maintenu |

## Architecture

```mermaid
flowchart LR
    A["<b>Nœud A</b><br/>Vols, portes, bus<br/><i>C · sémaphores</i>"]
    C["<b>Nœud C</b><br/>Ordonnanceur<br/><i>C · pthreads · DM</i>"]
    B["<b>Nœud B</b><br/>IA<br/><i>Python · LightGBM</i>"]
    A -- "FLIGHT_DELAY, GATE_UNAVAILABLE, QUEUE_UPDATE" --> C
    C -- "PREDICT" --> B
    B -- "PREDICT_RESULT" --> C
    C -- "DECISION" --> A
```

| Nœud | Rôle | Milestones |
|---|---|---|
| A | Surveille les vols, protège les portes et les bus par des sémaphores, applique les décisions | M4, M7, M8 |
| B | Prévoit la probabilité de correspondance manquée avec 12 modèles LightGBM entraînés sur les vols BTS et les attentes CBP | M2, M6 |
| C | Tâches temps réel T1 à T4 et alerte, ordonnancement RM / DM / EDF, décisions guidées par le risque | M3, M5, M6, M7 |

Messages : une ligne JSON par message sur TCP, détaillés dans [`docs/protocol.md`](docs/protocol.md).

## Structure du dépôt

```
projet-STR/
├── run_gui.sh       # Interface de démonstration
├── run_demo.sh      # Démonstration dans le terminal
├── demo/            # Interface web
├── node_a/          # Nœud A
├── node_b_ai/       # Nœud B : serveur, modèles, configuration ATL, tests, Dockerfile
├── node_c_sched/    # Nœud C
├── common/          # Bibliothèque de messages TCP (C)
├── experiments/     # Mesures brutes par nœud
└── docs/            # Énoncé, plan, protocole, données
```

## Autres commandes

```bash
./run_demo.sh prof                                                                               # démo terminal : tu701, prof, surcharge, live, bench
PYTHONPATH=node_b_ai/src .venv/bin/python -m unittest discover -s node_b_ai/tests -t node_b_ai   # tests du nœud B
python3 node_c_sched/scheduler_sim.py                                                            # comparaison RM / DM / EDF
```

Détails et mesures de chaque nœud : [`node_a/README.md`](node_a/README.md), [`node_c_sched/README.md`](node_c_sched/README.md), [`docs/node-b-data-schema.md`](docs/node-b-data-schema.md).

---

<sub>Projet académique, Institut National des Sciences Appliquées et de Technologie (INSAT), Université de Carthage, 2026.</sub>
