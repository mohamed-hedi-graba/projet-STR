# AI Smart Airport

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

Le générateur produit **12 000** observations avec la graine 701 ; **31,02 %** sont étiquetées comme manquées. Il tire un intervalle prévu uniforme entier de 40 à 120 min puis soustrait le retard pour obtenir le temps restant, éventuellement négatif. Il impose un retard nul avec une probabilité de 18 % ; sinon, le retard suit une Gamma de forme 2,2 et d'échelle 10 min, arrondie à la minute et plafonnée à 90 min. Le fichier contient **18,37 %** de retards nuls, y compris les tirages arrondis à zéro. La taille du groupe suit une loi triangulaire (minimum 1, mode 20, maximum 150), tronquée à l'entier. La distance est uniforme entière de 75 à 1 200 m. L'attente au contrôle suit une Gamma de forme 2,4 et d'échelle 5 min, arrondie à la minute et plafonnée à 60 min.

Le temps nécessaire est simulé par la règle suivante, en minutes :

`temps_nécessaire = 8 + 12 + 0,10 × effectif + distance / 75 + attente_sécurité + bruit`

Les termes représentent 8 minutes de débarquement, une fermeture de l'embarquement 12 minutes avant le départ, un surcoût lié à la taille du groupe, une marche à 75 m/min et le contrôle de sécurité. Le bruit suit une loi logistique centrée d'échelle 3,6 min pour simuler les aléas non observés. La cible vaut 1 si le temps nécessaire dépasse le temps restant. Le retard agit par le temps restant ; il n'est pas ajouté une seconde fois au trajet. Pour TU701, le temps nécessaire hors bruit est de 41,5 min : le modèle évalue donc une situation où la marge est négative.

### 2.3 Entraînement, choix et résultats

La règle de génération combine un temps linéaire et un bruit logistique : **la simulation favorise donc d'emblée la régression logistique**. On la retient pour sa simplicité et la qualité de ses probabilités sur ces données, avec le Brier de validation le plus faible (0,04146) et une calibration vérifiée sur le test (section 6.1). En exactitude, elle ne donne que **9 bonnes classifications de plus sur 2 400** que le Gradient Boosting et 4 de plus que le MLP. Ces faibles écarts sur un jeu synthétique ne suffisent pas à établir une supériorité générale.

Le découpage stratifié (graine 701) réserve **7 200 lignes à l'entraînement**, **2 400 à la validation** et **2 400 au test**. La régression et le MLP standardisent les entrées dans leurs pipelines. Le Gradient Boosting à histogrammes utilise au plus 120 itérations et 15 feuilles par arbre, avec un taux d'apprentissage de 0,1. Le MLP comporte deux couches cachées de 16 et 8 neurones (ReLU), un solveur Adam, 300 itérations au maximum et un arrêt anticipé. Les deux modèles utilisent la graine 701 ; les autres paramètres restent ceux de scikit-learn 1.8.0. Chaque calibration sigmoïde est ajustée sur des prédictions hors pli produites par une validation croisée stratifiée à trois plis (graine 701), à l'intérieur du jeu d'entraînement.

| Modèle | Brier (val.) ↓ | Brier (test) ↓ | Exactitude | Précision | Rappel | F1 | ROC AUC |
|---|---:|---:|---:|---:|---:|---:|---:|
| Régression logistique | 0,04146 | 0,04615 | 93,79 % | 89,93 % | 90,05 % | 89,99 % | 0,9843 |
| Gradient Boosting | 0,04610 | 0,04813 | 93,42 % | 89,59 % | 89,11 % | 89,35 % | 0,9823 |
| Petit MLP | 0,04598 | 0,04845 | 93,63 % | 89,56 % | 89,92 % | 89,74 % | 0,9839 |
| Classe majoritaire (0) | — | 0,31000 | 69,00 % | — | 0,00 % | 0,00 % | 0,5000 |

Hormis le Brier de validation, les résultats proviennent du test. L'exactitude, la précision, le rappel et le F1 utilisent un seuil de 0,50 ; l'AUC et le Brier utilisent les scores avant seuillage. La référence prédit toujours la classe majoritaire du jeu d'entraînement (« correspondance réussie ») et ne détecte aucun des 744 échecs du test. Sa précision est indéfinie, faute de prédictions positives.

| Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |
|---|---:|---:|---:|---:|
| Régression logistique | 1 581 | 75 | 74 | 670 |
| Gradient Boosting | 1 579 | 77 | 81 | 663 |
| Petit MLP | 1 578 | 78 | 75 | 669 |

### 2.4 Temps de prédiction et intégration à T3

Le modèle exporté avec `joblib` est chargé une fois, au démarrage de B. Après 100 appels de préchauffage, le benchmark chronomètre 3 000 prédictions unitaires avec `perf_counter_ns` : il parcourt les 2 400 lignes du test, puis réutilise les 600 premières. La mesure inclut la préparation du tableau d'entrée et `predict_proba`. Machine : Intel Core i5-1135G7, Linux x86-64, Python 3.14.10, scikit-learn 1.8.0 ; un thread numérique pour le benchmark d'inférence.

| Mesure | n | Min. | Moy. | p95 | p99 | Max. |
|---|---:|---:|---:|---:|---:|---:|
| Inférence locale sur B (ms) | 3 000 | 0,431 | 0,620 | 0,973 | 1,118 | 42,689 |
| Aller-retour TCP A↔B (ms), référence | 400 | 0,547 | 0,729 | 1,041 | 1,353 | 4,446 |
| Aller-retour TCP C↔B (ms), appel de T3 | 400 | 0,555 | 0,719 | 0,848 | 0,997 | 3,616 |
| De l'envoi par A à la réception par C via B (ms) | 400 | 0,583 | 0,728 | 0,944 | 1,391 | 4,849 |

Pour **T3 sur C**, la mesure pertinente en mode appel synchrone est l'aller-retour **C→B→C**, soit **environ 1,00 ms au p99** contre une deadline de 200 ms. C envoie l'instantané `FLIGHT_DELAY` avec `origin: C` et reçoit `RISK_RESULT` sur la même connexion. Ce délai mesure l'attente de la réponse, distincte du temps CPU consommé par T3 sur C. Les 1,353 ms au p99 de l'essai A↔B constituent un point de comparaison : ce premier essai ne passait pas par C.

Le contrat M1 fixe l'enveloppe JSON par ligne (`id`, `type`, `origin`, `timestamp_ns`, `payload`). Le trajet direct du scénario distribué est **A→B→C** : A envoie `FLIGHT_DELAY` à B, qui transmet `RISK_RESULT` au port d'écoute de C avec le même `id` et `origin: B`. B répond également à A pour le suivi ; A ne relaie pas cette réponse. Dans ce mode, C reçoit le risque sans rappeler B pour le même événement. Le résultat contient le risque, le niveau et le temps d'inférence ; `estimated_delay_min` reprend le retard d'entrée. L'apprentissage est effectué hors ligne et B exécute l'inférence localement.

Les essais TCP sont des exécutions séparées sur loopback, sans charge, avec une connexion persistante vers B. Pour le trajet direct, B ouvre une connexion vers C à chaque résultat ; le chronomètre s'arrête quand la maquette de C a lu la ligne, avant le traitement par l'ordonnanceur. Ces mesures ne donnent pas de WCET ni de garantie de deadline sous charge.

## 6. Utilisation du risque dans la décision (M6 — partie IA)

### 6.1 Calibration et seuils proposés

Sur le jeu de test, le modèle retenu obtient un **score de Brier de 0,04615** et une **erreur de calibration moyenne pondérée (ECE) de 1,16 point de pourcentage** sur dix intervalles de probabilité. La taille des intervalles intermédiaires reste limitée : par exemple, pour 59 cas prédits entre 80 et 90 %, le risque moyen est de 85,95 %, contre 77,97 % d'échecs observés. Le score estime un risque sur la simulation ; sa calibration devra être vérifiée avant toute transposition à des données réelles.

Pour la surveillance, un faux négatif peut faire perdre la fenêtre d'intervention ; un faux positif entraîne surtout une vérification supplémentaire. Le seuil de **0,40** privilégie donc le rappel. Une fausse escalade, en revanche, peut retarder le traitement d'un autre groupe et mobiliser des ressources rares ; le seuil de **0,75** privilégie la précision pour la file prioritaire. Ce sont des paramètres métier, évalués ci-dessous ; les coûts n'ont pas été quantifiés. Les alertes critiques sont aussi comptées parmi les cas franchissant 0,40.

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

**Règle proposée pour C, à valider avec l'équipe chargée de l'ordonnancement.** C associe chaque `RISK_RESULT` au dossier par `id`. Les actions prêtes (recherche de porte, calcul de trajet, notification) héritent du niveau et du score de leur dossier. Le premier critère de tri de la file reste le rang temps réel : deadline absolue la plus proche en EDF, priorité de base en RM ou DM. À rang égal, C place `CRITICAL` devant `ELEVATED`, puis `NORMAL`. À niveau égal, le score `risk` le plus élevé passe en premier ; à score égal, C conserve l'ordre d'entrée. Le reclassement ne s'applique qu'aux actions en attente et ne modifie ni deadlines ni réservations. Le mode de référence conserve l'ordre d'entrée à rang temps réel égal.

Pour vérifier la règle, rejouer les trois dossiers à rang égal, avec l'ordre d'entrée TU702 → TU703 → TU701. Le mode de référence conserve cet ordre, tandis que le mode IA doit produire **TU701 → TU703 → TU702**. Si TU702 a une deadline plus proche en EDF, il garde la priorité. La comparaison des temps de réponse reste à effectuer sur le nœud C, avec les mêmes événements et la même charge.

**Limites.** La cible synthétique est dérivée des cinq entrées. Les métriques mesurent donc la capacité à retrouver la règle simulée, avec son bruit. Un seul débit de contrôle et une vitesse de marche uniforme simplifient le scénario. Les aléas réels de débarquement, de changement de porte et de passage au contrôle demanderaient des données opérationnelles et une nouvelle validation.

**Sources et traçabilité.** `Projet-STR.pdf`, p. 3–4 (M2 et TU701) et p. 5–7 (M6, trajet distribué et surcharge). Mesures brutes dans `experiments/node_b_ai/` : `results.json`, `demo.json`, `t3_rpc.json` et `risk_delivery.json`.
