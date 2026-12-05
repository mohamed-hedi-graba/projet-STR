# Plan de travail : AI Smart Airport (équipe de 3)

Projet Systèmes Temps Réel, INSAT, Université de Carthage.

> **Date limite.** Le sujet indique le 1er décembre 2026. Le plan est donc exprimé en jours relatifs (J1 à J14) : adaptez la durée de chaque phase à votre délai réel.

---

## 1. Choix de départ

Garder la problématique du sujet : **gestion intelligente des correspondances** (scénario TU701). Les données, les tâches et la démonstration finale y sont déjà définies, ce qui réduit le risque.

L'architecture donne naturellement un nœud par personne :

| Nœud | Rôle | Techno conseillée | Responsable |
|---|---|---|---|
| **A** | Flight Monitor + passagers (événements, portes, bus) | C, pthreads, sockets TCP | Personne 3 |
| **B** | AI Predictor (service d'inférence) | Python (scikit-learn ou ONNX), socket TCP | Personne 1 |
| **C** | Decision / Scheduler | C, pthreads, sémaphores | Personne 2 |

---

## 2. Répartition des responsabilités

| | **Personne 1 : IA et données** | **Personne 2 : Temps réel et ordonnancement** | **Personne 3 : Concurrence, distribution, intégration** |
|---|---|---|---|
| Milestones | M2, part IA de M6 | M3, M5, part ordonnancement de M6 | M4, M7, M8 |
| Code | Générateur de données, modèle, nœud B | Threads T1 à T4, simulateur RM/DM/EDF, nœud C | Gestion des portes et bus, protocole de messages, nœud A, scénarios de charge |
| Rapport | Sections IA et résultats ML | Sections modélisation TR, RM/DM/EDF, IA et priorité | Sections synchronisation, distribution, intégration, limites |

**Tous ensemble :** M1 (cadrage), répétition de la démo finale, relecture croisée du rapport.

---

## 3. Planning détaillé

### Phase 0 : cadrage commun (J1 à J2, M1)

À faire à trois :

- [ ] Fixer le scénario, les entités (vol, porte, passager, bus), les événements et les ressources.
- [ ] **Définir le contrat de messages** : JSON une ligne par message, avec `id`, `type`, `origin`, `timestamp_ns`, `payload`. Types d'événements : `FLIGHT_DELAY`, `GATE_UNAVAILABLE`, `QUEUE_UPDATE`, `RISK_RESULT`, `DECISION`.
- [ ] Dessiner le schéma d'architecture, avec la répartition immédiat / différé (Edge / Cloud simulé).
- [ ] Créer le dépôt Git : `/node_a`, `/node_b_ai`, `/node_c_sched`, `/common` (protocole, utilitaires de temps), `/docs`, `/experiments`.
- [ ] Écrire le scénario TU701 sous forme de script rejouable (événements horodatés dans un fichier).
- [ ] Chacun fournit un mock de son nœud pour que les autres avancent sans l'attendre.

**Livrable :** schéma, contrat de messages, scénario simple exécuté avec des mocks.

---

### Phase 1 : développement en parallèle (J3 à J8)

#### Personne 1 : IA et données (M2)

- [ ] **J3-J4, données.** Générateur Python de 5 000 à 20 000 situations simulées.
  - Variables : retard du vol, nombre de passagers en correspondance, temps restant avant le prochain vol, distance entre portes, temps d'attente sécurité.
  - Cible : correspondance manquée (0/1), produite par une règle cohérente (temps de déplacement + attente sécurité > temps restant) avec du bruit.
  - Documenter les hypothèses du générateur.
- [ ] **J5-J6, modèle.** Comparer 2 à 3 modèles (régression logistique, Random Forest ou Gradient Boosting, petit MLP). Mesurer accuracy, précision/rappel, F1, AUC et matrice de confusion, avec un split train/test propre.
- [ ] **J7, inférence.** Mesurer le temps d'une prédiction (moyenne, p95, p99). Cette valeur sert de C (temps d'exécution) pour T3. Exporter le modèle (`joblib` ou ONNX).
- [ ] **J8, nœud B.** Serveur TCP : reçoit `FLIGHT_DELAY` et les features, renvoie `RISK_RESULT` (risque et retard estimé).

**Livrables :** `dataset.csv` et son générateur, notebook d'entraînement, modèle exporté, nœud B, tableau des performances et des temps d'inférence.

#### Personne 2 : temps réel (M3 et M5)

- [ ] **J3-J4, threads POSIX (M3).** Implémenter T1 à T4 avec `pthread_create` et `clock_nanosleep(TIMER_ABSTIME)` pour des périodes sans dérive.
  - T1 : surveillance des vols, 100 ms / 100 ms.
  - T2 : files de passagers, 500 ms / 500 ms.
  - T3 : prédiction IA, sporadique, deadline 200 ms.
  - T4 : décisions et ressources, deadline 100 ms.
  - Ajouter une **alerte critique sporadique** (deadline 50 ms), comme dans l'exemple du sujet.
  - Tableau des tâches : rôle, C estimé, période, deadline, criticité, type (périodique, sporadique, apériodique).
  - Mesurer les temps d'exécution réels (min, moyenne, max) et le jitter.
- [ ] **J5-J7, ordonnancement (M5).** Écrire un **simulateur discret** RM / DM / EDF (C ou Python) qui produit un diagramme de Gantt et détecte les dépassements.
  - Valider d'abord à la main sur l'exemple du sujet : T1(5/20), T2(10/50), T3(20/100) donne U = 0,25 + 0,20 + 0,20 = 0,65, sous la borne RM de 0,78 pour n = 3, donc ordonnançable.
  - Augmenter ensuite la charge (U ≈ 0,9 à 0,95, événements simultanés).
  - Prévoir au moins une tâche avec D < T pour que DM se distingue de RM.
  - Reproduire l'étude sur les threads réels (`SCHED_FIFO` si les droits root sont disponibles, sinon ordonnanceur logiciel).
- [ ] **J8, nœud C.** Squelette décisionnel : reçoit les événements et le risque, choisit l'action.

**Livrables :** tableau des tâches, code des threads, simulateur, Gantt, résultats RM/DM/EDF avec analyse (qui rate quelle deadline, et à partir de quelle charge).

#### Personne 3 : concurrence, communication, nœud A (M4 et début de M7)

- [ ] **J3-J4, ressources partagées.** Gestion des portes G12, G15, G18 : `sem_t` compteur (portes libres) + mutex protégeant l'état de chaque porte. Ajouter le pool de 5 bus avec un second sémaphore compteur.
- [ ] **J5, expérience de concurrence.** Montrer le bug puis la correction.
  - Deux threads (TU701 et TU702) réservent une porte, avec un délai artificiel entre « tester » et « réserver ».
  - N = 10 000 itérations **sans synchronisation** : compter les doubles allocations.
  - Même test avec synchronisation : 0 attendu.
  - Garder les chiffres et les logs pour le rapport.
- [ ] **J6-J7, communication.** Bibliothèque `/common` : envoi et réception de messages TCP, horodatage `CLOCK_MONOTONIC`, journalisation. Si les nœuds tournent sur des machines différentes, mesurer le RTT puis diviser par 2 plutôt que de comparer des horloges non synchronisées.
- [ ] **J8, nœud A.** Lit le script de scénario, émet les événements, gère les portes et les passagers, reçoit les demandes de C.

**Livrables :** module portes/bus, expérience avec et sans sémaphore (chiffres), bibliothèque de messages, nœud A.

---

### Phase 2 : intégration (J9 à J11, M6, M7, M8)

| Jour | Tâche | Qui |
|---|---|---|
| J9 | Brancher A, B et C par sockets ; premier bout-en-bout (retard, prédiction, décision) | P3 pilote, P1 et P2 corrigent leur nœud |
| J9-J10 | **M6, ordonnancement intelligent** : le risque IA modifie la priorité des tâches associées (recherche de porte, chemin passager, notification). Comparer priorités fixes et priorités guidées par l'IA, avec les temps de réponse pour TU701 / TU702 / TU703 (risques 87 %, 20 %, 65 %). | P2 (mécanisme), P1 (seuils, calibration du risque) |
| J10 | **M7, mesures de communication** : latence A→B→C→A, puis effet de 10×, 100× et 1000× plus de messages | P3 |
| J11 | **M8, scénario complet** : 10:05 retard, 10:06 G12 indisponible, 10:07 file de 120, 10:08 risque 87 %, sélection de G15. Afficher la chronologie et mesurer le temps entre l'événement initial et la décision finale. Tester la surcharge (file à 150, événements doublés). | Tous |

> **Point clé pour l'oral :** la priorité guidée par l'IA ne garantit pas une deadline. C'est l'ordonnanceur (RM/DM/EDF) qui garantit les contraintes temporelles ; l'IA informe seulement la décision.

---

### Phase 3 : rapport et démonstration (J12 à J14)

| Jour | Tâche |
|---|---|
| J12 | Chacun termine sa partie du rapport et ses figures (Gantt, courbes, tableaux de mesures). P3 assemble le document. |
| J13 | Relecture croisée, cohérence des chiffres. Script de démo unique (`run_demo.sh`) qui lance les 3 nœuds. |
| J14 | **Répétition de la démo** avec les questions du sujet : quelle tâche était critique, quelle deadline, pourquoi cette tâche avant une autre, quelle ressource protégeait le sémaphore, quel temps de réponse, que se passe-t-il si le nombre d'événements double. |

---

## 4. Plan du rapport technique

1. Problématique, scénario et architecture (schéma Edge/Cloud, justifié par les temps)
2. Données et modèle IA : variables, métriques, temps d'inférence, lien avec la décision
3. Modélisation temps réel : tableau des tâches, criticité, périodique / sporadique / apériodique
4. Synchronisation : ressources protégées, expérience avec et sans sémaphore
5. Étude RM / DM / EDF : calcul manuel, Gantt, effet de la charge
6. Ordonnancement intelligent : comparaison priorités fixes et priorités IA
7. Communication distribuée : format des messages, latences, montée en charge
8. Intégration, scénarios normaux et de surcharge, mesures
9. Limites et perspectives

---

## 5. Checklist des livrables

- [ ] Rapport technique (PDF)
- [ ] Code source documenté (README, instructions de compilation et de lancement)
- [ ] Générateur de données et dataset
- [ ] Modèle IA exporté
- [ ] Résultats expérimentaux (concurrence, RM/DM/EDF, latences, temps de réponse bout-en-bout)
- [ ] Script de démonstration complet

---

## 6. Risques à surveiller

- **Intégration tardive.** Risque principal. Les mocks de J1-J2 permettent d'intégrer dès J9 sans attendre les trois nœuds complets.
- **Mesures de temps non reproductibles.** Fixer une machine de référence, répéter chaque mesure au moins 30 fois, donner moyenne, max et p99.
- **`SCHED_FIFO` indisponible.** Garder le simulateur comme résultat principal, l'exécution réelle en complément.
- **Modèle trop lent ou trop lourd.** Si l'inférence dépasse la deadline de T3 (200 ms), passer à un modèle plus léger : bonne matière de discussion pour le rapport.
