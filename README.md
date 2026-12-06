# AI Smart Airport

### Système temps réel distribué de gestion intelligente des correspondances

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![C](https://img.shields.io/badge/C-POSIX%20threads-A8B9CC?logo=c&logoColor=black)
![LightGBM](https://img.shields.io/badge/LightGBM-4.6.0-02569B)


Projet du module **Systèmes Temps Réel**, INSAT, Université de Carthage.

Un aéroport simulé reçoit des événements en continu : retards de vols, portes indisponibles, files d'attente au contrôle de sécurité. Le système estime par IA la probabilité qu'un groupe de passagers manque sa correspondance, à partir de modèles entraînés sur des données réelles de vols américains. Il ordonnance les tâches critiques sous contraintes de deadline (RM, DM, EDF), protège les ressources partagées (portes, bus) et décide de l'action à mener : nouvelle porte, trajet passager, notification.

> L'IA aide à décider ce qui est important ; l'ordonnanceur garantit les contraintes temporelles.

![Interface de démonstration : le tarmac du concourse T, les trois nœuds et le tableau des arrivées](docs/images/demo.png)

## Démarrage rapide

Linux ou WSL (Ubuntu), avec Python 3.11 ou plus récent, `gcc` et `make`.

```bash
git clone https://github.com/mohamed-hedi-graba/projet-STR.git
cd projet-STR
./run_gui.sh
```

Ouvrir ensuite **http://localhost:8080** et cliquer sur **Lancer la démo**. Au premier lancement, le script crée `.venv` et installe les dépendances du nœud B, ce qui prend une minute. `Ctrl+C` arrête les trois nœuds.

L'interface lance les vrais programmes A, B et C et affiche chaque message échangé :

- **le tarmac** : la porte G12 se ferme, TU701 roule jusqu'à G15 et les bus partent chercher les passagers ;
- **la ligne des nœuds** : le message en cours circule entre A, C et B, et les tâches de C s'allument quand elles travaillent ;
- **le tableau des arrivées** : risque, porte et décision de chaque vol, mis à jour par les décisions de C.

Le menu **Événement** envoie un retard, une fermeture de porte ou une file au contrôle. Le bouton **Trois vols critiques en même temps** demande 6 bus alors qu'il n'y en a que 5 : la sixième demande attend 200 ms puis abandonne, ce qui montre le sémaphore compteur des bus. Les animations sont ralenties pour la lecture ; les temps affichés sont mesurés.

---

## Scénario de référence

Le vol **TU701** devait arriver à 10 h 20 à la porte G12, au hub d'Atlanta (ATL) ; 35 passagers ont une correspondance à 11 h 00, du concourse T au concourse F.

| Heure | Événement | Réaction du système |
|---|---|---|
| 10:05 | TU701 annonce un retard de 20 min | Le nœud B estime le risque à **81,7 %** (`CRITICAL`) : plan prioritaire |
| 10:06 | La porte G12 devient indisponible | Alerte critique, puis réservation de **G15** |
| 10:07 | File de 150 personnes au contrôle de sécurité | Attente au contrôle portée à 15 min |
| 10:08 | Le retard passe à 25 min | Risque de **88,4 %**, plan maintenu |

Deux autres vols servent à tester la priorité guidée par l'IA : TU703 (47,3 %, `HIGH`) et TU702 (5,4 %, `LOW`).

## Architecture

Le système est réparti sur trois nœuds qui échangent des lignes JSON par TCP. Le nœud C est le seul à interroger le nœud B.

```mermaid
flowchart LR
    A["<b>Nœud A</b><br/>Flight Monitor<br/><i>C · pthreads · sémaphores</i><br/>:9101"]
    C["<b>Nœud C</b><br/>Decision / Scheduler<br/><i>C · pthreads · DM</i><br/>:9103"]
    B["<b>Nœud B</b><br/>AI Predictor<br/><i>Python · LightGBM</i><br/>:9102"]
    A -- "FLIGHT_DELAY<br/>GATE_UNAVAILABLE<br/>QUEUE_UPDATE" --> C
    C -- "PREDICT" --> B
    B -- "PREDICT_RESULT" --> C
    C -- "DECISION" --> A
```

| Nœud | Rôle | Technologies | Milestones |
|---|---|---|---|
| A, Flight Monitor | Surveille les vols, gère les portes et les bus (sémaphores), applique les décisions | C, pthreads, sockets TCP | M4, M7, M8 |
| B, AI Predictor | Calcule la probabilité de correspondance manquée, sa distribution de marge et son niveau de risque | Python, LightGBM, NumPy, SciPy | M2, M6 (IA) |
| C, Decision / Scheduler | Tâches temps réel T1 à T4, ordonnancement RM/DM/EDF, décisions guidées par le risque | C, pthreads | M3, M5, M6 (ordonnancement), M7 |

**Nœud B.** Douze modèles LightGBM par quantiles (p10, p50, p90) prévoient le retard du vol entrant, le retard du vol sortant et l'attente aux douanes. Ils sont entraînés sur les vols BTS (U.S. DOT, 2022 à 2026) et les attentes CBP de dix hubs américains. Un fichier de configuration par aéroport (`node_b_ai/configs/airports/atl.json`) décrit les concourses, le trajet entre portes et les étapes au sol ; le nœud B combine ces durées par convolution pour obtenir la probabilité de rater la correspondance. Sources et schéma des données : [`docs/node-b-data-schema.md`](docs/node-b-data-schema.md).

**Edge / Cloud.** L'ingestion des données et l'entraînement se font hors ligne (Cloud simulé) ; le nœud B charge les modèles au démarrage et répond en environ 1 ms par prédiction, sur le site (Edge).

## Modèle temps réel

| Tâche | Rôle | Type | Période | Deadline | Criticité |
|---|---|---|---:|---:|---|
| T1 | Surveillance des vols | Périodique | 100 ms | 100 ms | Haute |
| T2 | Surveillance des files passagers | Périodique | 500 ms | 500 ms | Moyenne |
| T3 | Prédiction IA (requête `PREDICT` au nœud B) | Sporadique | | 200 ms | Haute |
| T4 | Décision et gestion des ressources | Sporadique | | 100 ms | Haute |
| Alerte | Alerte critique (porte indisponible) | Sporadique | | 50 ms | Critique |

Les tâches sont étudiées sous Rate Monotonic, Deadline Monotonic et Earliest Deadline First, d'abord sur un exemple vérifiable à la main (U = 0,65), puis sous charge croissante (U ≈ 0,9 à 0,95).

## Structure du dépôt

```
projet-STR/
├── run_gui.sh          # Interface de démonstration : lance A, B et C
├── run_demo.sh         # Démonstration complète dans le terminal
├── demo/               # Interface web : serveur Python et page
├── node_a/             # Nœud A : vols, portes, bus, sémaphores, scénarios
├── node_b_ai/          # Nœud B : serveur IA, modèles LightGBM, configuration ATL, scripts, tests, Dockerfile
├── node_c_sched/       # Nœud C : threads T1 à T4, ordonnancement RM/DM/EDF
├── common/             # Bibliothèque de messages TCP partagée (C)
├── experiments/        # Mesures brutes (JSON), un dossier par nœud
└── docs/               # Énoncé, plan de travail, protocole, schéma des données, captures
```

## Installation

**Prérequis**

- Python 3.11 ou plus récent.
- Pour les nœuds A et C : Linux avec `gcc` et `make`. Sous Windows, utiliser WSL (Ubuntu), car les API POSIX (`pthread`, `clock_nanosleep`, `sem_t`) n'y sont pas disponibles nativement.

**Environnement Python** (fait automatiquement par `run_gui.sh`)

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r node_b_ai/requirements.txt
```

## Utilisation

Toutes les commandes se lancent depuis la racine du dépôt.

**Nœud B (IA)**

```bash
PYTHONPATH=node_b_ai/src python -m node_b.server                                    # écoute sur 127.0.0.1:9102
PYTHONPATH=node_b_ai/src python -m unittest discover -s node_b_ai/tests -t node_b_ai   # tests d'intégration
PYTHONPATH=node_b_ai/src python node_b_ai/scripts/benchmark_node_b_tcp.py              # charge : 16 clients, 5 000 requêtes
```

Avec Docker : `docker build -t node-b node_b_ai`, puis `docker run -p 9102:9102 node-b`.

**Nœud C : tâches temps réel** (nœud B démarré)

```bash
make -C node_c_sched run                                      # scénario TU701 (M3)
node_c_sched/rt_tasks --m6 --priority ia --t4-work 30         # priorité guidée par l'IA (M6)
node_c_sched/rt_tasks --listen 9103 --a-port 9101             # mode distribué avec le nœud A (M7)
```

**Démonstration dans le terminal, A → C → B → C → A** (environnement Python installé)

```bash
./run_demo.sh prof    # retard de 25 min, G12 indisponible, file de 150 ; aussi : tu701, surcharge, live, bench
```

Détails, expériences M4 et mesures M7 : [`node_a/README.md`](node_a/README.md).

**Nœud C : simulateur RM / DM / EDF** (Python standard, aucune dépendance)

```bash
python node_c_sched/scheduler_sim.py    # tableaux, montée en charge et diagrammes de Gantt SVG
```

Détails et mesures : [`node_c_sched/README.md`](node_c_sched/README.md).

## Protocole de messages

Chaque message est un objet JSON UTF-8 sur une seule ligne terminée par `\n`.

**Entre les nœuds A et C** (8 192 octets au plus, une connexion par message) : enveloppe commune `id`, `type`, `origin` (`A` ou `C`), `timestamp_ns` (horloge monotone de l'émetteur) et `payload`. A envoie `FLIGHT_DELAY`, `GATE_UNAVAILABLE` et `QUEUE_UPDATE` ; C répond par `DECISION`.

```json
{"id":"A-TU701-0","type":"FLIGHT_DELAY","origin":"A","timestamp_ns":123450000,"payload":{"flight_id":"TU701","delay_min":20}}
```

**Entre les nœuds C et B** (64 Ko au plus, requête et réponse sur la même connexion) : `PREDICT` → `PREDICT_RESULT`, `HEALTH` → `HEALTH_RESULT`, ou `ERROR`. Le contrat complet est décrit dans [`docs/protocol.md`](docs/protocol.md).

| Niveau de risque (`risk_tier`) | Probabilité de correspondance manquée |
|---|---|
| `LOW` | < 0,20 |
| `MODERATE` | 0,20 à 0,40 |
| `HIGH` | 0,40 à 0,75 |
| `CRITICAL` | ≥ 0,75 |

---

<sub>Projet académique, Institut National des Sciences Appliquées et de Technologie (INSAT), Université de Carthage, 2026.</sub>
