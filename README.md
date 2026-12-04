# AI Smart Airport — Personne 1

Prédiction du risque de correspondance manquée, du générateur de données au service d'inférence TCP. Cette contribution couvre M2 et la partie IA de M6 du [plan de travail](plan-ai-smart-airport.md).

| Livrable | Fichier |
|---|---|
| Générateur et données simulées | [`generate_data.py`](node_b_ai/generate_data.py), [`dataset.csv`](node_b_ai/dataset.csv) |
| Entraînement et modèle prêt à servir | [`entrainement.ipynb`](node_b_ai/entrainement.ipynb), [`train.py`](node_b_ai/train.py), [`model.joblib`](node_b_ai/model.joblib) |
| Nœud B et scénario rejouable | [`server.py`](node_b_ai/server.py), [`demo.py`](node_b_ai/demo.py), [`scenarios.json`](node_b_ai/scenarios.json) |
| Mesures expérimentales | [Modèles et inférence](experiments/node_b_ai/results.json), [A↔B](experiments/node_b_ai/demo.json), [T3 C↔B](experiments/node_b_ai/t3_rpc.json), [livraison A→B→C](experiments/node_b_ai/risk_delivery.json) |
| Contribution au compte rendu | [`PDF`](docs/rapport-personne-1.pdf), [`Markdown`](docs/rapport-personne-1.md) |

## Installation et lancement

Depuis la racine du projet, avec Python 3.11 ou plus récent (livrables vérifiés avec Python 3.14.10) :

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m node_b_ai.server
```

Dans un second terminal, depuis la racine, avec le même environnement activé :

```bash
python -m node_b_ai.demo --repeat 100
```

La démo ouvre une connexion TCP et envoie les quatre cas 100 fois, soit 400 requêtes. Elle affiche les premiers résultats des quatre cas ainsi que les statistiques des allers-retours TCP locaux. Le modèle exporté est chargé au démarrage du serveur.

### Reproduire les données et l'apprentissage

```bash
python -m node_b_ai.generate_data --rows 12000 --seed 701
python -m node_b_ai.train --repetitions 3000
```

Ces commandes régénèrent le CSV, le modèle et `results.json`. Le générateur et l'entraînement sont déterministes pour les mêmes versions ; les temps dépendent de la machine et de sa charge. Le notebook permet d'examiner et de relancer les étapes sans réécrire l'export. Pour l'ouvrir depuis le même environnement : `python -m pip install jupyterlab matplotlib`, puis `python -m jupyterlab`.

## Contrat TCP pour les nœuds A et C

- Adresse par défaut : `127.0.0.1:9102` ; configurable avec `--host` et `--port`.
- Flux TCP d'objets JSON UTF-8 terminés par `\n` (8 192 octets par ligne, fin de ligne comprise). Une connexion peut porter plusieurs requêtes/réponses ; délai d'inactivité de 10 secondes en lecture.
- Identifiant `id` de la demande : chaîne non vide, unique **par événement**. B le reprend dans la réponse. `origin` est une chaîne non vide (`A` ou `C` selon l'émetteur de la demande, `B` côté réponse) ; `timestamp_ns` est le temps monotone local de l'émetteur, entier de 0 à 2⁶³−1. Les horodatages de machines distinctes ne se soustraient pas pour calculer une latence.
- À chaque changement significatif (retard, porte, file), A prépare un instantané à jour de type `FLIGHT_DELAY` avec un nouvel identifiant. A calcule la distance entre portes et convertit la file en attente estimée. `remaining_min` = départ prévu du prochain vol − arrivée estimée du premier vol ; il peut être négatif.

**Requête A → B — une seule ligne :**

```json
{"id":"TU701-001","type":"FLIGHT_DELAY","origin":"A","timestamp_ns":123450000,"payload":{"flight_id":"TU701","delay_min":20,"connecting_passengers":35,"remaining_min":35,"gate_distance_m":450,"security_wait_min":12}}
```

**Réponse B — une seule ligne, valeurs affichées à titre d'exemple :**

```json
{"id":"TU701-001","type":"RISK_RESULT","origin":"B","timestamp_ns":124150000,"payload":{"flight_id":"TU701","risk":0.88989749,"risk_level":"CRITICAL","estimated_delay_min":20,"delay_source":"FLIGHT_DELAY","inference_ns":620000}}
```

`risk` est dans [0, 1]. Les niveaux sont `NORMAL` pour p < 0,40 ; `ELEVATED` pour 0,40 ≤ p < 0,75 ; `CRITICAL` pour p ≥ 0,75. `estimated_delay_min` reprend le retard estimé par A. `inference_ns` mesure la prédiction unitaire sur B, hors réseau, parsing et attente en file.

### Appel de T3 sur C : C→B→C

En mode requête/réponse (serveur lancé sans `--scheduler`), C envoie l'instantané à B avec `origin: C` et attend `RISK_RESULT` sur la même connexion. Pour mesurer localement cet aller-retour avec C simulé :

```bash
python -m node_b_ai.demo --origin C --repeat 100
```

### Mode distribué de l'énoncé : A→B→C

A envoie l'instantané à B. B transmet `RISK_RESULT` directement au port d'écoute de C, puis répond à A sur la connexion d'origine. Pour rejouer ce trajet en local, lancer B avec :

```bash
python -m node_b_ai.server --scheduler 127.0.0.1 9103
```

Puis, dans un second terminal, lancer la démo qui simule A et la réception sur C :

```bash
python -m node_b_ai.demo --receive-risk-on 9103 --repeat 100
```

C reçoit une ligne par connexion, sans accusé de réception applicatif. A utilise sa copie pour le suivi sans la relayer et C ne rappelle pas B pour ce même événement. Une erreur TCP à l'envoi vers C renvoie `ERROR` / `SCHEDULER_UNAVAILABLE` à A. C peut dédupliquer une réémission par `id`. Le classement proposé pour M6 est détaillé à la [section 6.2 du compte rendu](docs/rapport-personne-1.md#62-résultats-des-scénarios-et-interface-avec-c).

### Erreurs de protocole

Une requête invalide renvoie `ERROR` / `INVALID_REQUEST` ; la connexion reste ouverte. Une trame incomplète ou trop longue renvoie `ERROR` / `BAD_FRAME`, puis B ferme la connexion. `payload` contient `code` et `message` ; `id` vaut `null` lorsqu'il n'a pas pu être lu.
