# AI Smart Airport

### Système temps réel distribué de gestion intelligente des correspondances

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![C](https://img.shields.io/badge/C-POSIX%20threads-A8B9CC?logo=c&logoColor=black)
![scikit-learn](https://img.shields.io/badge/scikit--learn-1.8.0-F7931E?logo=scikitlearn&logoColor=white)
![Linux](https://img.shields.io/badge/Linux%20%2F%20WSL-requis-FCC624?logo=linux&logoColor=black)
![TCP](https://img.shields.io/badge/R%C3%A9seau-TCP%20%2B%20JSON-informational)
![Statut](https://img.shields.io/badge/statut-en%20d%C3%A9veloppement-orange)

Projet du module **Systèmes Temps Réel**, INSAT, Université de Carthage.

Un aéroport simulé reçoit des événements en continu : retards de vols, portes indisponibles, files d'attente au contrôle de sécurité. Le système **prédit par IA** le risque qu'un groupe de passagers manque sa correspondance. Il **ordonnance** les tâches critiques sous contraintes de deadline (RM, DM, EDF), **protège les ressources partagées** (portes, bus) par sémaphores et **décide** de l'action à mener : nouvelle porte, trajet passager, notification.

> L'IA aide à décider ce qui est important ; l'ordonnanceur garantit les contraintes temporelles.

---

## Sommaire

- [Scénario de référence](#scénario-de-référence)
- [Architecture](#architecture)
- [Modèle temps réel](#modèle-temps-réel)
- [Structure du dépôt](#structure-du-dépôt)
- [Installation](#installation)
- [Utilisation](#utilisation)
- [Protocole de messages](#protocole-de-messages)
- [Résultats](#résultats)
- [Avancement](#avancement)
- [Équipe](#équipe)
- [Documentation](#documentation)

---

## Scénario de référence

Le vol **TU701** devait arriver à 10 h 20 à la porte G12 ; 35 de ses 240 passagers ont une correspondance à 11 h 15.

| Heure | Événement | Réaction attendue |
|---|---|---|
| 10:05 | TU701 annonce un retard de 20 min | Détection, puis prédiction du risque |
| 10:06 | La porte G12 devient indisponible | Alerte critique, recherche d'une nouvelle porte |
| 10:07 | File de 120 personnes au contrôle de sécurité | Mise à jour du temps d'attente |
| 10:08 | L'IA estime le risque de correspondance manquée à **~89 %** | TU701 devient prioritaire |
| — | Le nœud décisionnel réserve **G15** | Trajet passagers et notification |

En surcharge (retard de 25 min, file de 150 personnes), le risque prédit monte à **98,8 %**.

## Architecture

Le système est réparti sur trois nœuds qui échangent des messages JSON par TCP.

```mermaid
flowchart LR
    A["<b>Nœud A</b><br/>Flight Monitor<br/><i>C · pthreads · sémaphores</i>"]
    B["<b>Nœud B</b><br/>AI Predictor<br/><i>Python · scikit-learn</i><br/>:9102"]
    C["<b>Nœud C</b><br/>Decision / Scheduler<br/><i>C · pthreads · RM/DM/EDF</i><br/>:9103"]
    A -- "FLIGHT_DELAY" --> B
    B -- "RISK_RESULT" --> C
    C -- "DECISION<br/>(porte, trajet, notification)" --> A
```

| Nœud | Rôle | Technologies | Milestones |
|---|---|---|---|
| **A — Flight Monitor** | Émet les événements du scénario, gère les portes et les bus (sémaphores), applique les décisions | C, pthreads, sockets TCP | M4, M7, M8 |
| **B — AI Predictor** | Service d'inférence : reçoit l'état d'un vol, renvoie le risque et son niveau | Python, scikit-learn, sockets TCP | M2, M6 (IA) |
| **C — Decision / Scheduler** | Tâches temps réel T1–T4, ordonnancement RM/DM/EDF, priorités guidées par l'IA | C, pthreads, sémaphores | M3, M5, M6 (ordonnancement) |

**Edge / Cloud.** L'apprentissage du modèle se fait hors ligne (Cloud simulé) ; l'inférence, rapide, s'exécute en ligne sur B (Edge).

## Modèle temps réel

| Tâche | Rôle | Type | Période | Deadline | Criticité |
|---|---|---|---:|---:|---|
| **T1** | Surveillance des vols | Périodique | 100 ms | 100 ms | Haute |
| **T2** | Surveillance des files passagers | Périodique | 500 ms | 500 ms | Moyenne |
| **T3** | Prédiction IA (appel du nœud B) | Sporadique | — | 200 ms | Haute |
| **T4** | Décision et gestion des ressources | Sporadique | — | 100 ms | Haute |
| **Alerte** | Alerte critique (porte indisponible) | Sporadique | — | 50 ms | Critique |

Les tâches sont étudiées sous **Rate Monotonic**, **Deadline Monotonic** et **Earliest Deadline First**, d'abord sur un exemple vérifiable à la main (U = 0,65), puis sous charge croissante (U ≈ 0,9 à 0,95).

## Structure du dépôt

```
projet-STR/
├── node_b_ai/                # Nœud B : générateur de données, entraînement, modèle, serveur TCP
├── node_c_sched/             # Nœud C : threads T1–T4, ordonnancement RM/DM/EDF   (à venir)
├── node_a/                   # Nœud A : vols, portes, bus, sémaphores               (à venir)
├── experiments/              # Mesures brutes (JSON) par nœud
├── docs/                     # Comptes rendus (Markdown et PDF)
├── Projet-STR.pdf            # Énoncé du projet
├── plan-ai-smart-airport.md  # Plan de travail et répartition
└── requirements.txt          # Dépendances Python (versions figées)
```

## Installation

**Prérequis**

- Python **3.11** ou plus récent.
- Pour les nœuds A et C : **Linux** avec `gcc` et `make`. Sous Windows, utiliser **WSL** (Ubuntu), car les API POSIX (`pthread`, `clock_nanosleep`, `sem_t`) n'y sont pas disponibles nativement.

**Environnement Python**

```bash
git clone https://github.com/mohamed-hedi-graba/projet-STR.git
cd projet-STR
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

> `model.joblib` a été exporté avec `scikit-learn==1.8.0` : conserver cette version.

## Utilisation

Toutes les commandes se lancent depuis la racine du dépôt.

**Démarrer le nœud B (IA)**

```bash
python -m node_b_ai.server                              # requête / réponse sur 127.0.0.1:9102
python -m node_b_ai.server --scheduler 127.0.0.1 9103   # mode distribué : transmet aussi le risque à C
```

**Rejouer les scénarios** (dans un second terminal)

```bash
python -m node_b_ai.demo --repeat 100                          # A simulé ↔ B
python -m node_b_ai.demo --origin C --repeat 100               # C simulé ↔ B (appel de T3)
python -m node_b_ai.demo --receive-risk-on 9103 --repeat 100   # trajet complet A → B → C simulé
```

**Régénérer les données et le modèle**

```bash
python -m node_b_ai.generate_data --rows 12000 --seed 701
python -m node_b_ai.train --repetitions 3000
```

Les instructions de compilation et de lancement des nœuds A et C seront ajoutées avec leur code, ainsi qu'un script de démonstration unique lançant les trois nœuds.

## Protocole de messages

Chaque message est un objet JSON UTF-8 sur **une seule ligne** terminée par `\n` (8 192 octets au maximum), avec une enveloppe commune :

| Champ | Description |
|---|---|
| `id` | Identifiant unique de l'événement, repris dans la réponse |
| `type` | `FLIGHT_DELAY`, `GATE_UNAVAILABLE`, `QUEUE_UPDATE`, `RISK_RESULT`, `DECISION`, `ERROR` |
| `origin` | Nœud émetteur : `A`, `B` ou `C` |
| `timestamp_ns` | Horloge monotone locale de l'émetteur |
| `payload` | Données propres au type d'événement |

```json
{"id":"TU701-001","type":"FLIGHT_DELAY","origin":"A","timestamp_ns":123450000,"payload":{"flight_id":"TU701","delay_min":20,"connecting_passengers":35,"remaining_min":35,"gate_distance_m":450,"security_wait_min":12}}
```

Niveaux de risque : `NORMAL` (< 0,40), `ELEVATED` (0,40 à 0,75), `CRITICAL` (≥ 0,75). Le contrat complet (erreurs, mode distribué, déduplication) est décrit dans [`node_b_ai/README.md`](node_b_ai/README.md#contrat-tcp-pour-les-nœuds-a-et-c).

## Résultats

**Modèle IA** (jeu de test, 2 400 situations) : régression logistique retenue parmi trois modèles.

| Exactitude | Précision | Rappel | F1 | ROC AUC |
|---:|---:|---:|---:|---:|
| 93,8 % | 89,9 % | 90,1 % | 90,0 % | 0,984 |

**Temps de réponse de l'IA**, comparés à la deadline de 200 ms de T3 :

| Mesure | Moyenne | p99 |
|---|---:|---:|
| Inférence locale sur B | 0,62 ms | 1,12 ms |
| Aller-retour TCP C ↔ B | 0,72 ms | 1,00 ms |

Les résultats d'ordonnancement (RM/DM/EDF), de synchronisation et de bout en bout seront ajoutés au fil de l'intégration. Mesures brutes : [`experiments/`](experiments/).

## Avancement

| Milestone | Contenu | Statut |
|---|---|:---:|
| M1 | Cadrage, scénario, architecture, contrat de messages | 🟡 |
| M2 | Données simulées et modèle IA | ✅ |
| M3 | Tâches temps réel et threads POSIX | ⏳ |
| M4 | Sémaphores et accès concurrents (portes, bus) | ⏳ |
| M5 | Ordonnancement RM, DM et EDF | ⏳ |
| M6 | Ordonnancement intelligent guidé par l'IA | 🟡 |
| M7 | Distribution et mesures de communication | ⏳ |
| M8 | Intégration complète et scénarios de charge | ⏳ |

✅ terminé · 🟡 en partie · ⏳ à faire

## Équipe

| Membre | Responsabilité | Milestones |
|---|---|---|
| Personne 1 | IA et données : nœud B | M2, M6 (IA) |
| Personne 2 | Temps réel et ordonnancement : nœud C | M3, M5, M6 (ordonnancement) |
| Personne 3 | Concurrence, distribution, intégration : nœud A | M4, M7, M8 |

## Documentation

- [Énoncé du projet](Projet-STR.pdf)
- [Plan de travail](plan-ai-smart-airport.md)
- [Nœud B : documentation technique et contrat TCP](node_b_ai/README.md)
- [Compte rendu IA (Personne 1)](docs/rapport-personne-1.md) · [PDF](docs/rapport-personne-1.pdf)

---

<sub>Projet académique — Institut National des Sciences Appliquées et de Technologie (INSAT), Université de Carthage, 2026.</sub>
