#!/usr/bin/env bash
# Démonstration complète : lance B (IA), C (ordonnanceur) puis A (vols, portes, bus).
# Trajet des messages : A -> C -> B -> C -> A.
#
#   ./run_demo.sh              scénario de référence TU701
#   ./run_demo.sh prof         démonstration finale (retard 25 min, G12 indisponible, file 150)
#   ./run_demo.sh surcharge    trois vols, événements doublés
#   ./run_demo.sh console      console seule : tapez vos propres événements
#   ./run_demo.sh live         scénario "prof" puis console
#   ./run_demo.sh bench        mesures de charge M7 (10 à 10 000 messages/s)
#
# Résultats dans experiments/node_a/ ; journaux de B et C dans experiments/node_a/logs/.
set -euo pipefail
cd "$(dirname "$0")"

MODE=${1:-tu701}
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
LOGS=experiments/node_a/logs
mkdir -p "$LOGS"

make -s -C node_c_sched
make -s -C node_a

for port in 9101 9102 9103; do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
        echo "Le port $port est déjà utilisé : arrêtez l'ancienne démo (pkill -f node_b.server ; pkill rt_tasks)."
        exit 1
    fi
done

echo "Démarrage du nœud B (IA) sur 9102..."
PYTHONPATH=node_b_ai/src "$PY" -m node_b.server > "$LOGS/b_$MODE.log" 2>&1 &
B_PID=$!
echo "Démarrage du nœud C (ordonnanceur) sur 9103..."
node_c_sched/rt_tasks --listen 9103 --a-port 9101 --priority ia --duration 3600000 \
    --out "experiments/node_a/c_$MODE.json" > "$LOGS/c_$MODE.log" 2>&1 &
C_PID=$!

cleanup() {
    kill -INT "$C_PID" 2>/dev/null || true      # C écrit ses résultats en sortant
    sleep 0.5
    kill "$B_PID" 2>/dev/null || true
    wait 2>/dev/null || true
    echo "Journaux : $LOGS/b_$MODE.log et $LOGS/c_$MODE.log"
}
trap cleanup EXIT

# Attendre que B ait chargé ses modèles (quelques secondes) et que C écoute.
for _ in $(seq 1 150); do
    grep -q "listening on" "$LOGS/b_$MODE.log" 2>/dev/null && grep -q "en écoute" "$LOGS/c_$MODE.log" 2>/dev/null && break
    sleep 0.2
done
echo

cd node_a
case "$MODE" in
    tu701|prof|surcharge) ./node_a --scenario "scenarios/$MODE.txt" --out "../experiments/node_a/m8_$MODE.json" ;;
    console)              ./node_a -i --out ../experiments/node_a/m8_console.json ;;
    live)                 ./node_a --scenario scenarios/prof.txt -i --out ../experiments/node_a/m8_live.json ;;
    bench)                ./node_a --bench --out ../experiments/node_a/m7_load.json ;;
    *) echo "mode inconnu : $MODE (tu701, prof, surcharge, console, live, bench)"; exit 2 ;;
esac
