# AI Smart Airport

**Contribution au rapport technique — Personne 1 : données, modèle IA et nœud B**<br>
Projet Systèmes Temps Réel · INSAT · Université de Carthage

## 2. Données et modèle IA (M2)

### 2.1 Objectif et données d'entrée

Le nœud B estime la probabilité qu'un groupe de passagers manque sa correspondance, compte tenu de l'état du vol et du parcours dans le terminal. Une observation représente un **groupe rattaché à une même correspondance**. La cible `missed_connection` vaut 1 si le groupe manque son vol suivant et 0 sinon. Elle représente l'issue simulée d'un groupe, pas le nombre de passagers qui ont raté leur vol.

| Variable | Unité / sens | Valeur TU701 |
|---|---|---:|
| `delay_min` | Retard estimé du vol entrant, en minutes | 20 |
| `connecting_passengers` | Effectif du groupe en correspondance | 35 |
| `remaining_min` | Départ prévu du vol suivant moins arrivée estimée du premier, en minutes | 35 |
| `gate_distance_m` | Distance du trajet entre les portes, en mètres | 450 |
| `security_wait_min` | Temps d'attente estimé au contrôle, en minutes | 12 |

TU701 devait arriver à 10 h 20 et arrive désormais à 10 h 40. La correspondance des 35 passagers part à 11 h 15 : il reste 35 minutes. Le groupe représente une partie des 240 passagers du vol entrant. Le temps restant est évalué à partir de l'arrivée estimée, et non de l'heure de réception de l'alerte.

### 2.2 Génération des situations simulées

Le générateur produit **12 000** observations avec la graine 701 ; **31,02 %** sont étiquetées comme manquées. Il tire un intervalle prévu entre les vols de 40 à 120 minutes puis soustrait le retard pour obtenir le temps restant, éventuellement négatif. Les retards sont issus d'un mélange de vols sans retard et de durées tirées d'une loi Gamma, plafonnées à 90 minutes. Les groupes, tirés d'une loi triangulaire, ont de 1 à 149 personnes. Les distances vont de 75 à 1 200 mètres et les attentes de sécurité, tirées d'une loi Gamma, de 0 à 60 minutes.

Le temps nécessaire est simulé par la règle suivante, en minutes :

`temps_nécessaire = 8 + 12 + 0,10 × effectif + distance / 75 + attente_sécurité + bruit`

Les termes représentent 8 minutes de débarquement, une fermeture de l'embarquement 12 minutes avant le départ, un surcoût lié à la taille du groupe, une marche à 75 m/min et le contrôle de sécurité. Le bruit suit une loi logistique centrée d'échelle 3,6 min pour simuler les aléas non observés. La cible vaut 1 si le temps nécessaire dépasse le temps restant. Le retard agit par le temps restant ; il n'est pas ajouté une seconde fois au trajet. Pour TU701, le temps nécessaire hors bruit est de 41,5 min : le modèle évalue donc une situation où la marge est négative.

### 2.3 Entraînement, choix et résultats

Le découpage stratifié réserve **7 200 lignes à l'entraînement**, **2 400 à la validation** et **2 400 au test**. Les modèles comparés sont une régression logistique, un Gradient Boosting à histogrammes et un petit MLP à deux couches cachées de 16 et 8 neurones. La standardisation de la régression et du MLP est ajustée dans leurs pipelines. Pour chaque modèle, la calibration sigmoïde est ajustée sur les prédictions hors pli de trois partitions du jeu d'entraînement. Le choix du modèle repose sur le score de Brier en validation ; le test fournit l'évaluation finale.

| Modèle | Brier (val.) ↓ | Exactitude | Précision | Rappel | F1 | ROC AUC |
|---|---:|---:|---:|---:|---:|---:|
| **Régression logistique** | **0,04146** | **93,79 %** | **89,93 %** | **90,05 %** | **89,99 %** | **0,9843** |
| Gradient Boosting | 0,04610 | 93,42 % | 89,59 % | 89,11 % | 89,35 % | 0,9823 |
| Petit MLP | 0,04598 | 93,63 % | 89,56 % | 89,92 % | 89,74 % | 0,9839 |

Sauf indication contraire, les colonnes décrivent le jeu de test. Le seuil de classification vaut 0,50 pour toutes les métriques à seuil ; l'AUC et le Brier utilisent les probabilités brutes. La régression logistique est retenue : son score de Brier est le plus faible en validation. Sa forme linéaire convient à la règle de génération lorsque l'incertitude suit une loi logistique.

| Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |
|---|---:|---:|---:|---:|
| Régression logistique | 1 581 | 75 | 74 | 670 |
| Gradient Boosting | 1 579 | 77 | 81 | 663 |
| Petit MLP | 1 578 | 78 | 75 | 669 |

### 2.4 Temps de prédiction et intégration à T3

Le modèle est exporté avec `joblib` puis chargé une fois, au démarrage du nœud B. Le benchmark utilise `perf_counter_ns`, après 100 appels de préchauffage, pour chronométrer 3 000 prédictions unitaires sur le jeu de test. Les mesures incluent la préparation du tableau d'entrée et `predict_proba`. Machine : Intel Core i5-1135G7, Linux x86-64, Python 3.14.10, scikit-learn 1.8.0 ; un thread numérique pour le benchmark d'inférence.

| Mesure | n | Min. | Moy. | p95 | p99 | Max. |
|---|---:|---:|---:|---:|---:|---:|
| Inférence locale seule (ms) | 3 000 | 0,432 | 0,491 | 0,561 | 0,712 | 36,849 |
| Aller-retour TCP A↔B sur loopback (ms) | 400 | 0,547 | 0,729 | 1,041 | 1,353 | 4,446 |

L'aller-retour est mesuré sur une connexion persistante en rejouant les quatre cas ; il inclut l'inférence, le traitement du message et le transport local, sans passage par C. Pour la modélisation de T3 (deadline 200 ms), on peut prendre **0,72 ms** comme coût d'inférence nominal (p99 arrondi par excès) et **37 ms** comme scénario d'exécution dégradée (maximum observé arrondi). Ces mesures ne constituent pas un WCET. Une validation de bout en bout de T3 doit inclure la file d'attente, le traitement du protocole et la communication dans les conditions du scénario.

B reçoit un instantané `FLIGHT_DELAY` sur TCP et renvoie `RISK_RESULT` avec le même identifiant, le risque, son niveau et le temps d'inférence. Le champ `estimated_delay_min` retransmet le retard fourni par le nœud A ; seul le risque est prédit par apprentissage. L'apprentissage est effectué hors ligne, et l'inférence s'effectue localement sur le nœud B pendant l'exécution.

## 6. Utilisation du risque dans la décision (M6 — partie IA)

### 6.1 Calibration et seuils proposés

Sur le jeu de test, le modèle retenu obtient un **score de Brier de 0,04615** et une **erreur de calibration moyenne pondérée (ECE) de 1,16 point de pourcentage** sur dix intervalles de probabilité. La taille des intervalles intermédiaires reste limitée : par exemple, pour 59 cas prédits entre 80 et 90 %, le risque moyen est de 85,95 %, contre 77,97 % d'échecs observés. Le score estime un risque sur la simulation ; sa calibration devra être vérifiée avant toute transposition à des données réelles.

Les deux seuils sont définis comme paramètres métiers : à 0,40, on élargit la surveillance pour détecter davantage de groupes à risque ; à 0,75, on réserve l'escalade aux cas dont la probabilité de manquer la correspondance est plus élevée. Les résultats ci-dessous comptent l'ensemble des situations ayant franchi chaque seuil, y compris les alertes critiques dans la première ligne.

| Alerte à partir de | Précision (val.) | Rappel (val.) | Précision (test) | Rappel (test) |
|---|---:|---:|---:|---:|
| **0,40** — risque élevé (`ELEVATED`) | 87,36 % | 93,82 % | 86,71 % | 92,07 % |
| **0,75** — risque critique (`CRITICAL`) | 95,56 % | 80,91 % | 94,48 % | 80,51 % |

### 6.2 Résultats des scénarios et interface avec C

| Cas rejoué par TCP | Retard | Temps restant | Attente | Risque prédit | Niveau transmis |
|---|---:|---:|---:|---:|---|
| TU701 — référence, file de 120 | 20 min | 35 min | 12 min | **88,99 %** | `CRITICAL` |
| TU702 | 8 min | 50 min | 15 min | 22,40 % | `NORMAL` |
| TU703 | 15 min | 40 min | 13,5 min | 69,73 % | `ELEVATED` |
| TU701 — surcharge, file de 150 | 25 min | 30 min | 15 min | **98,81 %** | `CRITICAL` |

Pour le rejeu TU701, le débit agrégé du contrôle est fixé à 10 personnes par minute et la distance à 450 m. Le passage de 120 à 150 personnes ajoute 3 minutes d'attente, tandis que le retard supplémentaire réduit le temps restant de 5 minutes. Les valeurs du tableau sont calculées par le modèle à partir des entrées, ce qui explique l'écart avec les valeurs indicatives de l'énoncé (87 %, 20 %, 65 %).

C peut utiliser le niveau puis le score pour départager les actions admissibles entre dossiers de même priorité temporelle. Pour les trois demandes simultanées et équivalentes du scénario M6, l'ordre métier est **TU701 → TU703 → TU702**. Ainsi, la recherche d'une porte, le calcul du trajet et la notification du groupe TU701 peuvent être lancés en premier. L'ordonnanceur garde la responsabilité des deadlines et la réservation reste soumise à l'état des ressources. Le score `CRITICAL` indique un risque de correspondance élevé ; il ne redéfinit pas la criticité d'une tâche temps réel. La comparaison des temps de réponse avec et sans priorité IA sera mesurée sur le nœud C avec la même liste d'événements et la même charge.

**Limites.** La cible synthétique est dérivée des cinq entrées. Les métriques mesurent donc la capacité à retrouver la règle simulée, avec son bruit. Un seul débit de contrôle et une vitesse de marche uniforme simplifient le scénario. Les aléas réels de débarquement, de changement de porte et de passage au contrôle demanderaient des données opérationnelles et une nouvelle validation.

**Sources et traçabilité.** `Projet-STR.pdf`, p. 3–4 (M2 et TU701) et p. 5–7 (M6 et surcharge) ; `plan-ai-smart-airport.md`, répartition Personne 1. Mesures brutes : `experiments/node_b_ai/results.json` et `experiments/node_b_ai/demo.json`.
