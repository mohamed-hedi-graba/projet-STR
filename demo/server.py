"""Interface de démonstration : lance les nœuds A, B et C et montre leurs échanges dans un navigateur.

Rien n'est modifié dans le dépôt. Des relais s'intercalent sur les trois liaisons et copient
chaque message vers la page web, sans le changer :

    A --9203--> relais --9103--> C          (FLIGHT_DELAY, GATE_UNAVAILABLE, QUEUE_UPDATE)
    C --9212--> relais --9102--> B          (PREDICT -> PREDICT_RESULT, HEALTH)
    C --9201--> relais --9101--> A          (DECISION)

Lancement, depuis la racine du dépôt :  ./run_gui.sh   puis ouvrir http://localhost:8080
"""
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PY = sys.executable                                  # le Python qui lance ce serveur (celui de .venv)
OUT = Path("/tmp/demo-gui")
WEB_PORT = 8080
B_PORT, C_PORT, A_PORT = 9102, 9103, 9101            # ports réels des nœuds
RELAY_AC, RELAY_CB, RELAY_CA = 9203, 9212, 9201     # relais d'observation

SCENARIO = [  # (secondes après le départ, heure du scénario, commande pour A, légende)
    (0, "10:05", "delay TU701 20", "TU701 annonce 20 min de retard"),
    (16, "10:06", "gate G12 down", "La porte G12 devient indisponible"),
    (28, "10:07", "queue 150", "150 personnes au contrôle de sécurité"),
    (37, "10:08", "delay TU701 25", "Le retard de TU701 passe à 25 min"),
    (51, "10:09", "delay TU703 15", "TU703 annonce 15 min de retard"),
    (65, "10:10", "delay TU702 8", "TU702 annonce 8 min de retard"),
]
ANSI = re.compile(r"\x1b\[[0-9;]*m")

# ---------------------------------------------------------------- diffusion vers les pages
clients, history, lock = [], [], threading.Lock()
t0 = time.monotonic()


def emit(kind, **data):
    ev = {"k": kind, "t": round((time.monotonic() - t0) * 1000, 1), **data}
    with lock:
        if kind == "reset":
            history.clear()
        else:
            history.append(ev)
        for q in clients:
            q.put(ev)


# ---------------------------------------------------------------- relais
def read_line(sock, timeout):
    sock.settimeout(timeout)
    buf = b""
    try:
        while not buf.endswith(b"\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    except socket.timeout:
        pass
    return buf


def relay(listen_port, target_port, link, expect_reply):
    srv = socket.create_server(("127.0.0.1", listen_port))

    def handle(conn):
        with conn:
            line = read_line(conn, 2.0)
            if not line.strip():
                return
            try:
                with socket.create_connection(("127.0.0.1", target_port), timeout=2) as out:
                    start = time.perf_counter()
                    out.sendall(line)
                    reply = read_line(out, 2.0) if expect_reply else b""
                    ms = (time.perf_counter() - start) * 1000
                    if reply:
                        conn.sendall(reply)
            except OSError as exc:
                emit("error", link=link, text=f"liaison {link} : {exc}")
                return
        try:
            msg = json.loads(line)
        except ValueError:
            return
        emit("msg", link=link, msg=msg)
        if reply:
            try:
                emit("msg", link="B->C", msg=json.loads(reply), rtt_ms=round(ms, 2))
            except ValueError:
                pass

    def loop():
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()


# ---------------------------------------------------------------- processus des nœuds
procs = {}


def pump(name, proc, ready=None):
    for raw in proc.stdout:
        line = ANSI.sub("", raw.decode("utf-8", "replace").rstrip("\n"))
        if ready is not None and ready["word"] in line:
            ready["event"].set()
        if line.strip():
            emit("log", node=name, text=line)


def start(name, cmd, cwd, ready_word, env=None, stdin=False):
    ready = {"word": ready_word, "event": threading.Event()}
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL)
    procs[name] = proc
    threading.Thread(target=pump, args=(name, proc, ready), daemon=True).start()
    if not ready["event"].wait(30):
        sys.exit(f"le nœud {name} n'a pas démarré (attendu : « {ready_word} »)")
    return proc


def start_b():
    env = dict(os.environ, PYTHONPATH=str(REPO / "node_b_ai" / "src"))
    start("B", [PY, "-u", "-m", "node_b.server"], REPO, "listening", env)


def start_c_and_a():
    start("C", ["stdbuf", "-oL", "node_c_sched/rt_tasks", "--listen", str(C_PORT), "--a-port", str(RELAY_CA),
                "--b-port", str(RELAY_CB), "--priority", "ia", "--duration", "36000000",
                "--out", str(OUT / "c.json")], REPO, "en écoute")
    start("A", ["stdbuf", "-oL", "./node_a", "-i", "--c", f"127.0.0.1:{RELAY_AC}", "--out", str(OUT / "a.json")],
          REPO / "node_a", "Nœud A", stdin=True)
    time.sleep(0.3)
    send_to_a("status")


def stop(name, sig=signal.SIGINT):
    proc = procs.pop(name, None)
    if proc and proc.poll() is None:
        if name == "A":
            send_to_a("quit", proc)
        else:
            proc.send_signal(sig)
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()


a_lock = threading.Lock()


def send_to_a(cmd, proc=None):
    proc = proc or procs.get("A")
    if not proc or proc.poll() is not None:
        return False
    with a_lock:
        proc.stdin.write((cmd.strip() + "\n").encode())
        proc.stdin.flush()
    return True


# ---------------------------------------------------------------- scénario et remise à zéro
scenario_run = {"id": 0}


def play_scenario():
    scenario_run["id"] += 1
    me = scenario_run["id"]
    begin = time.monotonic()
    emit("scenario", state="start")
    for at, clock, cmd, caption in SCENARIO:
        while time.monotonic() - begin < at:
            if scenario_run["id"] != me:
                return
            time.sleep(0.05)
        if scenario_run["id"] != me:
            return
        emit("scene", clock=clock, caption=caption, cmd=cmd)
        send_to_a(cmd)
    time.sleep(14)
    if scenario_run["id"] == me:
        emit("scenario", state="end")


reset_lock = threading.Lock()


def reset():
    """Arrête le scénario en cours et redémarre A et C : tout repart de zéro."""
    scenario_run["id"] += 1
    with reset_lock:
        emit("reset")
        stop("A")
        stop("C")
        emit("reset")            # efface aussi les messages émis pendant l'arrêt
        start_c_and_a()
        emit("ready")


# ---------------------------------------------------------------- serveur web
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            q = queue.Queue()
            with lock:
                backlog = list(history)
                clients.append(q)
            try:
                self.wfile.write(b"data: " + json.dumps({"k": "replay", "events": backlog}).encode() + b"\n\n")
                self.wfile.flush()
                while True:
                    try:
                        ev = q.get(timeout=15)
                        self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                with lock:
                    clients.remove(q)
        else:
            self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            body = {}
        ok = True
        if self.path == "/cmd":
            cmd = str(body.get("cmd", ""))[:80]
            if re.fullmatch(r"(delay [A-Z0-9]{2,8} \d{1,3}|gate G\d{1,3} down|release G\d{1,3}|queue \d{1,4}|status)", cmd):
                ok = send_to_a(cmd)
            else:
                ok = False
        elif self.path == "/rush":
            # Trois vols critiques au même instant : 6 bus demandés pour 5 (sémaphore compteur).
            emit("rush")
            for cmd in ("delay TU701 40", "delay TU702 90", "delay TU703 90"):
                ok = send_to_a(cmd) and ok
        elif self.path == "/scenario":
            threading.Thread(target=play_scenario, daemon=True).start()
        elif self.path == "/reset":
            threading.Thread(target=reset, daemon=True).start()
        else:
            self.send_error(404)
            return
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": ok}).encode())


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for port in (A_PORT, B_PORT, C_PORT, RELAY_AC, RELAY_CB, RELAY_CA, WEB_PORT):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                sys.exit(f"Le port {port} est déjà utilisé : arrêtez l'ancienne démo "
                         "(pkill -f node_b.server ; pkill rt_tasks ; pkill node_a).")
    subprocess.run(["make", "-s", "-C", str(REPO / "node_c_sched")], check=True)
    subprocess.run(["make", "-s", "-C", str(REPO / "node_a"), "node_a"], check=True)

    print("Démarrage du nœud B (chargement des modèles)...", flush=True)
    start_b()
    relay(RELAY_AC, C_PORT, "A->C", expect_reply=False)
    relay(RELAY_CB, B_PORT, "C->B", expect_reply=True)
    relay(RELAY_CA, A_PORT, "C->A", expect_reply=False)
    start_c_and_a()

    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)

    web = ThreadingHTTPServer(("127.0.0.1", WEB_PORT), Handler)
    web.daemon_threads = True
    print(f"Prêt : ouvrez http://localhost:{WEB_PORT} dans le navigateur (Ctrl+C pour arrêter)", flush=True)
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        scenario_run["id"] += 1
        stop("A")
        stop("C")
        stop("B", signal.SIGTERM)
        print("\nDémo arrêtée.")


if __name__ == "__main__":
    main()
