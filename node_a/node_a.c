/*
 * Nœud A : Flight Monitor (vols, portes, bus) — M4, M7, M8.
 *
 *   A -> C (9103)  FLIGHT_DELAY, GATE_UNAVAILABLE, QUEUE_UPDATE (une ligne par connexion)
 *   C -> B (9102)  PREDICT : C est le seul à interroger l'IA (A ne parle jamais à B)
 *   C -> A (9101)  DECISION : A l'applique (porte réservée sous sémaphore, bus, notification)
 *
 * Threads :
 *   SCÉNARIO  rejoue un fichier d'événements horodatés (clock_nanosleep absolu)
 *   CONSOLE   commandes tapées en direct (démo du professeur)
 *   RX        reçoit les DECISION de C et les dépose dans un tampon borné
 *   W1, W2    retirent les décisions du tampon et les appliquent (en parallèle)
 *   BUS       un thread par trajet de bus (sémaphore compteur de 5 bus)
 *
 * Usage :
 *   ./node_a --scenario scenarios/tu701.txt          rejoue le scénario puis s'arrête
 *   ./node_a --scenario scenarios/prof.txt -i         scénario puis console interactive
 *   ./node_a -i                                       console seule
 *   ./node_a --bench                                  mesures de charge M7 (10 à 10 000 msg/s)
 * Options : --c HOST:PORT  --listen PORT  --bind IP  --out FICHIER  --grace MS  --bench-count N
 */
#define _GNU_SOURCE
#include "../common/net.h"
#include "resources.h"

#include <math.h>
#include <pthread.h>
#include <semaphore.h>
#include <signal.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <arpa/inet.h>
#include <netdb.h>
#include <poll.h>
#include <time.h>
#include <unistd.h>

#define MS 1000000LL

/* ------------------------------------------------------------------ */
/* Configuration                                                      */
/* ------------------------------------------------------------------ */

static char c_host[64] = "127.0.0.1";
static int  c_port = 9103, listen_port = 9101;
static char listen_host[64] = "127.0.0.1";          /* --bind 0.0.0.0 pour une démo sur plusieurs machines */
static char c_ip[INET_ADDRSTRLEN] = "127.0.0.1";    /* seule adresse dont on accepte les DECISION */
static int  quiet;                  /* --bench : pas d'affichage message par message */
static int  bus_enabled = 1;        /* --bench : pas de bus */
static atomic_int running = 1;
static int64_t t_start;             /* origine des temps affichés */

/* ------------------------------------------------------------------ */
/* Chronologie : affichage + fichier JSONL                            */
/* ------------------------------------------------------------------ */

static FILE *timeline;
static pthread_mutex_t tl_lock = PTHREAD_MUTEX_INITIALIZER;

static double since_ms(int64_t ns) { return (ns - t_start) / 1e6; }

static void tl(const char *tag, const char *fmt, ...)
{
    char msg[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    double t = since_ms(now_ns());
    pthread_mutex_lock(&tl_lock);
    if (!quiet) printf("[%9.2f ms] %-8s %s\n", t, tag, msg);
    if (timeline) {
        fprintf(timeline, "{\"t_ms\":%.3f,\"tag\":\"%s\",\"msg\":\"", t, tag);
        for (const char *p = msg; *p; p++) {        /* échappe " et \ pour garder un JSON valide */
            if (*p == '"' || *p == '\\') fputc('\\', timeline);
            fputc(*p, timeline);
        }
        fputs("\"}\n", timeline);
    }
    pthread_mutex_unlock(&tl_lock);
}

/* ------------------------------------------------------------------ */
/* Statistiques                                                       */
/* ------------------------------------------------------------------ */

#define STATCAP 50000
typedef struct { double v[STATCAP]; int n; } series_t;
static series_t e2e;                            /* événement envoyé -> décision de C reçue */
static pthread_mutex_t stats_lock = PTHREAD_MUTEX_INITIALIZER;

static void add(series_t *s, double x)
{
    pthread_mutex_lock(&stats_lock);
    if (s->n < STATCAP) s->v[s->n++] = x;
    pthread_mutex_unlock(&stats_lock);
}

static int cmp_d(const void *a, const void *b)
{
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y;
}

typedef struct { int n; double mean, p50, p99, max; } summary_t;

static summary_t summarize(const double *v, int n)
{
    summary_t r = { n, 0, 0, 0, 0 };
    if (n == 0) return r;
    double *c = malloc(n * sizeof *c);
    memcpy(c, v, n * sizeof *c);
    qsort(c, n, sizeof *c, cmp_d);
    for (int i = 0; i < n; i++) r.mean += c[i];
    r.mean /= n;
    r.p50 = c[(n - 1) / 2];
    r.p99 = c[(int)ceil(n * 0.99) - 1];
    r.max = c[n - 1];
    free(c);
    return r;
}

static void print_summary(const char *what, summary_t s)
{
    if (s.n == 0) printf("  %-34s aucune mesure\n", what);
    else printf("  %-34s n=%-5d moy %8.3f   p50 %8.3f   p99 %8.3f   max %8.3f ms\n",
                what, s.n, s.mean, s.p50, s.p99, s.max);
}

static void json_summary(FILE *f, const char *key, summary_t s, const char *end)
{
    fprintf(f, "  \"%s\": {\"count\": %d, \"mean\": %.4f, \"p50\": %.4f, \"p99\": %.4f, \"max\": %.4f}%s\n",
            key, s.n, s.mean, s.p50, s.p99, s.max, end);
}

/* ------------------------------------------------------------------ */
/* Événements envoyés, en attente d'une décision (latence bout en bout) */
/* ------------------------------------------------------------------ */

#define PCAP 8192
typedef struct { char id[48]; char what[64]; int64_t sent_ns; int answered; } pending_t;
static pending_t pending[PCAP];
static int npending;
static pthread_mutex_t pending_lock = PTHREAD_MUTEX_INITIALIZER;
static atomic_int next_seq = 1;

static void pending_add(const char *id, const char *what, int64_t sent)
{
    pthread_mutex_lock(&pending_lock);
    pending_t *p = &pending[npending++ % PCAP];
    snprintf(p->id, sizeof p->id, "%s", id);
    snprintf(p->what, sizeof p->what, "%s", what);
    p->sent_ns = sent;
    p->answered = 0;
    pthread_mutex_unlock(&pending_lock);
}

/* Renvoie la date d'envoi de l'événement id, ou -1 s'il est inconnu. */
static int64_t pending_take(const char *id, char *what, int what_len)
{
    int64_t sent = -1;
    pthread_mutex_lock(&pending_lock);
    int n = npending < PCAP ? npending : PCAP;
    for (int i = 0; i < n; i++)
        if (strcmp(pending[i].id, id) == 0) {
            sent = pending[i].sent_ns;
            pending[i].answered = 1;
            if (what) snprintf(what, what_len, "%s", pending[i].what);
            break;
        }
    pthread_mutex_unlock(&pending_lock);
    return sent;
}

/* ------------------------------------------------------------------ */
/* État des vols et de la file de sécurité                            */
/* ------------------------------------------------------------------ */

typedef struct {
    char id[16];
    int  connecting;      /* passagers en correspondance */
    int  delay_min;
    double risk;          /* dernier risque annoncé par C (calculé par B), -1 si inconnu */
    char level[16];       /* LOW, MODERATE, HIGH, CRITICAL */
} flight_t;

static flight_t flights[] = {           /* les vols que C sait décrire au nœud B (hub ATL) */
    { "TU701", 35, 0, -1, "INCONNU" },
    { "TU702", 24, 0, -1, "INCONNU" },
    { "TU703", 28, 0, -1, "INCONNU" },
};
#define NFLIGHTS (int)(sizeof flights / sizeof flights[0])
static int queue_people = 120;                  /* file au contrôle de sécurité */
static pthread_mutex_t state_lock = PTHREAD_MUTEX_INITIALIZER;

static flight_t *flight_by_id(const char *id)   /* appeler avec state_lock */
{
    for (int i = 0; i < NFLIGHTS; i++)
        if (strcmp(flights[i].id, id) == 0) return &flights[i];
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Messages A -> C : une ligne par connexion, comme le reste du nœud C */
/* ------------------------------------------------------------------ */

/* prefix : "TU701", "GATE" ou "QUEUE" -> id "A-TU701-0001". what : texte pour les latences. */
static void send_to_c(const char *prefix, const char *type, const char *payload, const char *what)
{
    char id[48], line[512];
    snprintf(id, sizeof id, "A-%s-%04d", prefix, atomic_fetch_add(&next_seq, 1));
    int64_t sent = now_ns();
    snprintf(line, sizeof line, "{\"id\":\"%s\",\"type\":\"%s\",\"origin\":\"A\",\"timestamp_ns\":%lld,"
                                "\"payload\":%s}\n", id, type, (long long)sent, payload);
    pending_add(id, what, sent);
    if (net_send_once(c_host, c_port, line, 100) == 0) tl("A->C", "%s %s %s", id, type, payload);
    else tl("ERREUR", "%s : nœud C injoignable (%s:%d)", id, c_host, c_port);
}

/* Retard d'un vol : C demandera le risque au nœud B, puis décidera. */
static void send_delay(const char *flight_id)
{
    char payload[128], what[64];
    pthread_mutex_lock(&state_lock);
    flight_t *f = flight_by_id(flight_id);
    snprintf(payload, sizeof payload, "{\"flight_id\":\"%s\",\"delay_min\":%d,\"connecting_passengers\":%d}",
             flight_id, f->delay_min, f->connecting);
    pthread_mutex_unlock(&state_lock);
    snprintf(what, sizeof what, "%s retard", flight_id);
    send_to_c(flight_id, "FLIGHT_DELAY", payload, what);
}

/* ------------------------------------------------------------------ */
/* Bus : un thread par trajet                                          */
/* ------------------------------------------------------------------ */

#define BUS_CAPACITY 20
#define BUS_TRIP_MS 400
static atomic_int bus_trips, bus_timeouts;

typedef struct { char flight[16]; int group, groups; } trip_t;

static void *bus_trip(void *arg)
{
    trip_t *t = arg;
    if (bus_take(200) != RES_OK) {                       /* pas de bus en 200 ms : on le signale */
        atomic_fetch_add(&bus_timeouts, 1);
        tl("BUS", "%s groupe %d/%d : aucun bus libre en 200 ms (5 bus déjà en route)",
           t->flight, t->group, t->groups);
        free(t);
        return NULL;
    }
    atomic_fetch_add(&bus_trips, 1);
    tl("BUS", "%s groupe %d/%d part (%d bus libres)", t->flight, t->group, t->groups, buses_free_count());
    struct timespec d = { 0, BUS_TRIP_MS * MS };
    nanosleep(&d, NULL);
    bus_give();
    free(t);
    return NULL;
}

static void dispatch_buses(const char *flight, int passengers)
{
    int groups = (passengers + BUS_CAPACITY - 1) / BUS_CAPACITY;
    for (int g = 1; g <= groups; g++) {
        trip_t *t = malloc(sizeof *t);
        snprintf(t->flight, sizeof t->flight, "%s", flight);
        t->group = g;
        t->groups = groups;
        pthread_t th;
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);   /* personne ne l'attend */
        if (pthread_create(&th, &attr, bus_trip, t) != 0) free(t);
        pthread_attr_destroy(&attr);
    }
}

/* ------------------------------------------------------------------ */
/* Application d'une décision de C                                     */
/* ------------------------------------------------------------------ */

static int64_t last_decision_ns;                 /* pour "événement initial -> décision finale" */
static atomic_int decisions_applied, gate_conflicts;

static void apply_decision(const char *line, int64_t rx_ns)
{
    char id[160] = "", flight[16] = "", gate_action[24] = "", gate[8] = "", action[32] = "",
         plan[16] = "", level[16] = "", what[64] = "";
    double passengers = 0, risk = -1, slack = 0;
    int has_slack;
    json_str(line, "id", id, sizeof id);
    json_str(line, "flight_id", flight, sizeof flight);
    json_str(line, "gate_action", gate_action, sizeof gate_action);
    json_str(line, "gate", gate, sizeof gate);                 /* absent si "gate":null */
    json_str(line, "action", action, sizeof action);
    json_str(line, "plan", plan, sizeof plan);
    json_str(line, "risk_level", level, sizeof level);
    json_num(line, "risk", &risk);                             /* absent si "risk":null */
    has_slack = json_num(line, "slack_p50_min", &slack) == 0;  /* marge médiane prévue par B */

    /* Latence bout en bout : la décision "X-DEC" répond à l'événement "X" envoyé par A. */
    char origin[160];
    snprintf(origin, sizeof origin, "%s", id);
    char *dec = strstr(origin, "-DEC");
    if (dec) *dec = '\0';
    int64_t sent = pending_take(origin, what, sizeof what);
    double e2e_ms = sent > 0 ? (rx_ns - sent) / 1e6 : -1;
    if (sent > 0) add(&e2e, e2e_ms);

    if (quiet) { atomic_fetch_add(&decisions_applied, 1); return; }

    /* Les passagers viennent de l'état local de A, jamais du message : un message
     * erroné ne peut pas lancer des milliers de trajets de bus. Vol inconnu : ignoré. */
    pthread_mutex_lock(&state_lock);
    flight_t *known = flight_by_id(flight);
    passengers = known ? known->connecting : 0;
    if (known && risk >= 0) {                                  /* on garde le dernier risque connu */
        known->risk = risk;
        snprintf(known->level, sizeof known->level, "%s", level);
    }
    pthread_mutex_unlock(&state_lock);
    if (!known) { tl("RX", "décision ignorée : vol %s inconnu de A", flight); return; }

    char lat[64] = "", rsk[64] = "";
    if (sent > 0) snprintf(lat, sizeof lat, " [%s -> décision : %.2f ms]", what, e2e_ms);
    if (risk < 0) snprintf(rsk, sizeof rsk, "risque inconnu (%s)", level);
    else if (has_slack) snprintf(rsk, sizeof rsk, "risque %.1f %% %s, marge %+.0f min", risk * 100, level, slack);
    else snprintf(rsk, sizeof rsk, "risque %.1f %% %s", risk * 100, level);
    tl("C->A", "DECISION %s : %s, porte %s %s, %s, plan %s%s", flight, rsk, gate_action,
       gate[0] ? gate : "-", action, plan, lat);

    /* 1. La porte : réservation protégée par le sémaphore et le mutex des portes. */
    if (strcmp(gate_action, "REASSIGN") == 0 && gate[0]) {
        char old[8] = "";
        gate_of(flight, old, sizeof old);
        int rc = gate_reserve(flight, gate);                  /* d'abord la nouvelle porte... */
        if (rc == RES_OK && old[0] && strcmp(old, gate) != 0) gate_release(old);   /* ...puis l'ancienne */
        if (rc == RES_OK) {
            tl("PORTE", "%s réservée pour %s (sémaphore portes = %d)", gate, flight, gates_free_count());
        } else {
            atomic_fetch_add(&gate_conflicts, 1);
            tl("PORTE", "CONFLIT : %s n'est pas libre chez A pour %s (code %d)", gate, flight, rc);
        }
    } else if (strcmp(gate_action, "NO_FREE_GATE") == 0) {
        tl("PORTE", "aucune porte libre pour %s : le vol attend une porte", flight);
    }

    /* 2. Les passagers : bus vers la correspondance et notification. */
    int urgent = strcmp(action, "PRIORITY_PLAN") == 0 || strcmp(action, "CAUTIOUS_PRIORITY") == 0;
    int new_plan = strcmp(plan, "NEW") == 0 || strcmp(plan, "ESCALATED") == 0;
    if (urgent && new_plan && bus_enabled) dispatch_buses(flight, (int)passengers);
    if (strcmp(action, "NORMAL_FOLLOW_UP") != 0) {
        char g[8] = "-";
        gate_of(flight, g, sizeof g);
        tl("NOTIF", "passagers en correspondance de %s (%d) : porte %s, %s", flight, (int)passengers, g,
           urgent ? "trajet guidé prioritaire"
           : strcmp(action, "REINFORCED_MONITORING") == 0 ? "surveillance renforcée" : "information");
    }
    pthread_mutex_lock(&stats_lock);
    last_decision_ns = now_ns();
    pthread_mutex_unlock(&stats_lock);
    atomic_fetch_add(&decisions_applied, 1);
}

/* ------------------------------------------------------------------ */
/* Tampon borné RX -> travailleurs (producteur / consommateur, ch. 5)  */
/* ------------------------------------------------------------------ */

#define QCAP 32
#define NWORKERS 2
typedef struct { char line[LINE_MAX_BYTES + 1]; int64_t rx_ns; } inbox_t;
static inbox_t inbox[QCAP];
static int q_head, q_tail, q_count;            /* q_count : messages présents */
static sem_t q_empty, q_full;                    /* places libres / messages présents */
static pthread_mutex_t q_lock = PTHREAD_MUTEX_INITIALIZER;
static atomic_int rx_count, rx_dropped;

static int inbox_put(const char *line, int64_t rx_ns)
{
    struct timespec dl;
    clock_gettime(CLOCK_REALTIME, &dl);
    dl.tv_nsec += 50 * MS;                        /* tampon plein 50 ms : message perdu */
    if (dl.tv_nsec >= 1000000000L) { dl.tv_sec++; dl.tv_nsec -= 1000000000L; }
    if (sem_timedwait(&q_empty, &dl) != 0) return -1;    /* P(empty) */
    pthread_mutex_lock(&q_lock);
    snprintf(inbox[q_tail].line, sizeof inbox[q_tail].line, "%s", line);
    inbox[q_tail].rx_ns = rx_ns;
    q_tail = (q_tail + 1) % QCAP;
    q_count++;
    pthread_mutex_unlock(&q_lock);
    sem_post(&q_full);                                   /* V(full) */
    return 0;
}

static void *worker(void *arg)
{
    (void)arg;
    static char line[NWORKERS][LINE_MAX_BYTES + 1];
    int me = (int)(long)arg;
    for (;;) {
        sem_wait(&q_full);                               /* P(full) : attendre un message */
        pthread_mutex_lock(&q_lock);
        if (q_count == 0) { pthread_mutex_unlock(&q_lock); break; }      /* réveil d'arrêt : rien à lire */
        snprintf(line[me], sizeof line[me], "%s", inbox[q_head].line);
        int64_t rx_ns = inbox[q_head].rx_ns;
        q_head = (q_head + 1) % QCAP;
        q_count--;
        pthread_mutex_unlock(&q_lock);
        sem_post(&q_empty);                              /* V(empty) : une place de plus */
        apply_decision(line[me], rx_ns);
    }
    return NULL;
}

static void *rx_thread(void *arg)
{
    int srv = *(int *)arg;
    char line[LINE_MAX_BYTES + 1];
    while (atomic_load(&running)) {
        struct pollfd p = { .fd = srv, .events = POLLIN };
        if (poll(&p, 1, 100) <= 0) continue;             /* revérifie running toutes les 100 ms */
        struct sockaddr_in peer;
        socklen_t plen = sizeof peer;
        int fd = accept(srv, (struct sockaddr *)&peer, &plen);
        if (fd < 0) continue;
        char peer_ip[INET_ADDRSTRLEN] = "";
        inet_ntop(AF_INET, &peer.sin_addr, peer_ip, sizeof peer_ip);
        if (strcmp(peer_ip, c_ip) != 0) {                 /* seul le nœud C envoie des décisions */
            tl("RX", "connexion refusée depuis %s (C attendu : %s)", peer_ip, c_ip);
            close(fd);
            continue;
        }
        int64_t rx_ns = now_ns();
        line_reader_t lr;
        lr_init(&lr, fd);
        /* C envoie une ligne par connexion : au plus 4 lignes et 300 ms par connexion,
         * pour qu'un client lent ne bloque jamais la réception. */
        int64_t conn_deadline = rx_ns + 300 * MS;
        for (int nlines = 0; nlines < 4; nlines++) {
            int64_t left_us = (conn_deadline - now_ns()) / 1000;
            if (left_us <= 0) break;
            struct timeval left = { left_us / 1000000, left_us % 1000000 };
            setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &left, sizeof left);   /* jamais au-delà de 300 ms */
            if (lr_read_line(&lr, line, sizeof line) < 0) break;
            char type[32] = "";
            json_str(line, "type", type, sizeof type);
            if (strcmp(type, "DECISION") != 0) { tl("RX", "message ignoré (type %s)", type); continue; }
            atomic_fetch_add(&rx_count, 1);
            if (inbox_put(line, rx_ns) != 0) {
                atomic_fetch_add(&rx_dropped, 1);
                tl("RX", "tampon plein : décision perdue");
            }
        }
        close(fd);
    }
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Commandes (scénario et console)                                     */
/* ------------------------------------------------------------------ */

static void status(void)
{
    gates_print();
    printf("  bus libres : %d/%d   file sécurité : %d personnes\n", buses_free_count(), NBUSES, queue_people);
    pthread_mutex_lock(&state_lock);
    for (int i = 0; i < NFLIGHTS; i++)
        if (flights[i].risk < 0) printf("  %s : retard %d min, risque inconnu\n", flights[i].id, flights[i].delay_min);
        else printf("  %s : retard %d min, risque %.1f %% (%s)\n", flights[i].id, flights[i].delay_min,
                    flights[i].risk * 100, flights[i].level);
    pthread_mutex_unlock(&state_lock);
}

static int64_t first_event_ns;

/* Exécute une commande. Renvoie 1 pour "quit". */
static int command(const char *cmd)
{
    char a[32] = "", b[32] = "", c[32] = "";
    int n = sscanf(cmd, "%31s %31s %31s", a, b, c);
    if (n <= 0 || a[0] == '#') return 0;
    if (!first_event_ns && strcmp(a, "status") && strcmp(a, "help")) first_event_ns = now_ns();

    if (strcmp(a, "delay") == 0 && n == 3) {                        /* delay TU701 25 */
        pthread_mutex_lock(&state_lock);
        flight_t *f = flight_by_id(b);
        if (f) f->delay_min = atoi(c);
        pthread_mutex_unlock(&state_lock);
        if (!f) { tl("ERREUR", "vol %s inconnu", b); return 0; }
        tl("EVENT", "%s retardé de %s min", b, c);
        send_delay(b);
    } else if (strcmp(a, "gate") == 0 && n == 3 && strcmp(c, "down") == 0) {   /* gate G12 down */
        char evicted[FLIGHT_LEN], payload[64], what[64];
        if (gate_close(b, evicted, sizeof evicted) != RES_OK) { tl("ERREUR", "porte %s inconnue", b); return 0; }
        tl("EVENT", "porte %s indisponible%s%s (sémaphore portes = %d)", b,
           evicted[0] ? ", vol à replacer : " : "", evicted, gates_free_count());
        snprintf(payload, sizeof payload, "{\"gate\":\"%s\"}", b);
        snprintf(what, sizeof what, "porte %s fermée", b);
        send_to_c("GATE", "GATE_UNAVAILABLE", payload, what);
    } else if (strcmp(a, "queue") == 0 && n == 2) {                  /* queue 150 */
        char payload[64], what[64];
        pthread_mutex_lock(&state_lock);
        queue_people = atoi(b);
        pthread_mutex_unlock(&state_lock);
        tl("EVENT", "file de sécurité : %s personnes", b);
        snprintf(payload, sizeof payload, "{\"queue_people\":%d}", atoi(b));
        snprintf(what, sizeof what, "file %s", b);
        send_to_c("QUEUE", "QUEUE_UPDATE", payload, what);
    } else if (strcmp(a, "release") == 0 && n == 2) {               /* release G15 */
        gate_release(b);
        tl("PORTE", "%s libérée (sémaphore portes = %d)", b, gates_free_count());
    } else if (strcmp(a, "status") == 0) {
        status();
    } else if (strcmp(a, "quit") == 0 || strcmp(a, "exit") == 0) {
        return 1;
    } else {
        printf("Commandes : delay VOL MIN | gate PORTE down | queue N | release PORTE | status | quit\n");
    }
    return 0;
}

/* Rejoue un fichier "t_ms commande" avec des réveils à date absolue (pas de dérive). */
static void play_scenario(const char *path)
{
    FILE *f = fopen(path, "r");
    if (!f) { perror(path); return; }
    char line[256];
    int64_t base = now_ns();
    while (atomic_load(&running) && fgets(line, sizeof line, f)) {
        char *hash = strchr(line, '#');
        if (hash) *hash = '\0';                              /* commentaires */
        long t_ms;
        int used;
        if (sscanf(line, "%ld %n", &t_ms, &used) != 1) continue;
        int64_t at = base + t_ms * MS;
        struct timespec ts = { at / 1000000000LL, at % 1000000000LL };
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
        command(line + used);
    }
    fclose(f);
}

static void *console_thread(void *arg)
{
    (void)arg;
    char line[256];
    printf("Console : delay VOL MIN | gate PORTE down | queue N | release PORTE | status | quit\n");
    while (atomic_load(&running) && fgets(line, sizeof line, stdin))
        if (command(line)) break;
    atomic_store(&running, 0);
    return NULL;
}

/* ------------------------------------------------------------------ */
/* M7 : montée en charge                                               */
/* ------------------------------------------------------------------ */

/* Envoie count retards à C à cadence fixe ; chacun suit A -> C -> B -> C -> A.
 * Les retards alternent entre deux valeurs dont le niveau de risque diffère : C ne
 * prévient A que si le plan change, donc chaque message appelle une décision. */
static void run_bench(int count, FILE *json)
{
    const int rates[] = { 10, 100, 1000, 10000 };   /* 1x (10 msg/s), 10x, 100x, 1000x */
    printf("M7 : %d FLIGHT_DELAY par palier envoyés à C à cadence fixe (une connexion par message).\n"
           "Trajet de chaque message : A -> C -> B -> C -> A.\n\n", count);
    printf("%-9s %-6s %8s %9s %10s %9s %9s %9s %10s\n", "cadence", "charge", "envoyés", "échecs",
           "décisions", "moy (ms)", "p50", "p99", "max (ms)");
    fprintf(json, "  \"bench\": [\n");
    for (int r = 0; r < 4; r++) {
        int before, failed = 0;
        pthread_mutex_lock(&stats_lock);
        before = e2e.n;
        pthread_mutex_unlock(&stats_lock);
        int64_t start = now_ns(), period = 1000000000LL / rates[r];
        for (int i = 0; i < count; i++) {
            int64_t at = start + i * period;
            struct timespec ts = { at / 1000000000LL, at % 1000000000LL };
            clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
            int delay = (i / 3) % 2 ? 60 : 0;          /* 0 min (LOW/MODERATE) puis 60 min (CRITICAL) */
            char id[48], line[512];
            snprintf(id, sizeof id, "BENCH-%d-%d", rates[r], i);
            int64_t sent = now_ns();
            snprintf(line, sizeof line,
                     "{\"id\":\"%s\",\"type\":\"FLIGHT_DELAY\",\"origin\":\"A\",\"timestamp_ns\":%lld,"
                     "\"payload\":{\"flight_id\":\"%s\",\"delay_min\":%d,\"connecting_passengers\":%d}}\n",
                     id, (long long)sent, flights[i % 3].id, delay, flights[i % 3].connecting);
            pending_add(id, "bench", sent);
            if (net_send_once(c_host, c_port, line, 1000) != 0) failed++;
        }
        usleep(3000 * 1000);                           /* laisser arriver les dernières décisions */
        pthread_mutex_lock(&stats_lock);
        summary_t d = summarize(e2e.v + before, e2e.n - before);
        pthread_mutex_unlock(&stats_lock);
        printf("%5d/s  %5dx %8d %9d %10d %9.2f %9.2f %9.2f %10.2f\n", rates[r], rates[r] / 10, count,
               failed, d.n, d.mean, d.p50, d.p99, d.max);
        fprintf(json, "    {\"rate_per_s\": %d, \"load_factor\": %d, \"sent\": %d, \"send_failures\": %d, "
                      "\"a_c_b_c_a_ms\": {\"count\": %d, \"mean\": %.4f, \"p50\": %.4f, \"p99\": %.4f, "
                      "\"max\": %.4f}}%s\n", rates[r], rates[r] / 10, count, failed, d.n, d.mean, d.p50,
                d.p99, d.max, r < 3 ? "," : "");
    }
    fprintf(json, "  ],\n");
}

/* ------------------------------------------------------------------ */
/* main                                                                */
/* ------------------------------------------------------------------ */

static void on_signal(int sig) { (void)sig; atomic_store(&running, 0); }

static void parse_hostport(const char *s, char *host, int hostcap, int *port)
{
    const char *colon = strrchr(s, ':');
    if (!colon) { *port = atoi(s); return; }
    snprintf(host, hostcap, "%.*s", (int)(colon - s), s);
    *port = atoi(colon + 1);
}

int main(int argc, char **argv)
{
    const char *scenario = NULL, *out = NULL;
    int interactive = 0, bench = 0, bench_count = 200, grace_ms = 1500;
    for (int i = 1; i < argc; i++) {
        const char *o = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;
        if (strcmp(o, "-i") == 0) { interactive = 1; continue; }
        if (strcmp(o, "--bench") == 0) { bench = 1; continue; }
        if (!v) { fprintf(stderr, "option %s : valeur manquante\n", o); return 2; }
        if (strcmp(o, "--scenario") == 0) scenario = v;
        else if (strcmp(o, "--c") == 0) parse_hostport(v, c_host, sizeof c_host, &c_port);
        else if (strcmp(o, "--listen") == 0) listen_port = atoi(v);
        else if (strcmp(o, "--bind") == 0) snprintf(listen_host, sizeof listen_host, "%s", v);
        else if (strcmp(o, "--out") == 0) out = v;
        else if (strcmp(o, "--grace") == 0) grace_ms = atoi(v);
        else if (strcmp(o, "--bench-count") == 0) bench_count = atoi(v);
        else { fprintf(stderr, "option inconnue : %s (voir l'en-tête de node_a.c)\n", o); return 2; }
        i++;
    }
    if (!scenario && !interactive && !bench) {
        fprintf(stderr, "usage : %s --scenario FICHIER [-i] | -i | --bench\n", argv[0]);
        return 2;
    }
    if (!out) out = bench ? "../experiments/node_a/m7_load.json" : "../experiments/node_a/m8_run.json";

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);
    t_start = now_ns();
    gates_init();
    buses_init();
    sem_init(&q_empty, 0, QCAP);
    sem_init(&q_full, 0, 0);

    char tl_path[512];
    snprintf(tl_path, sizeof tl_path, "%.*s_timeline.jsonl", (int)(strlen(out) - 5), out);
    timeline = fopen(tl_path, "w");

    struct addrinfo hints = { .ai_family = AF_INET }, *res;
    if (getaddrinfo(c_host, NULL, &hints, &res) != 0) { fprintf(stderr, "hôte de C inconnu : %s\n", c_host); return 1; }
    inet_ntop(AF_INET, &((struct sockaddr_in *)res->ai_addr)->sin_addr, c_ip, sizeof c_ip);
    freeaddrinfo(res);
    int srv = net_listen(listen_host, listen_port);
    if (srv < 0) { fprintf(stderr, "port %d indisponible pour les décisions de C\n", listen_port); return 1; }
    pthread_t rx, workers[NWORKERS], console;
    pthread_create(&rx, NULL, rx_thread, &srv);
    for (long i = 0; i < NWORKERS; i++) pthread_create(&workers[i], NULL, worker, (void *)i);

    printf("Nœud A : événements envoyés à C (%s:%d), décisions de C reçues sur le port %d\n\n",
           c_host, c_port, listen_port);
    FILE *json = fopen(out, "w");
    if (!json) { perror(out); return 1; }
    fprintf(json, "{\n");

    if (bench) {
        quiet = 1;
        bus_enabled = 0;
        run_bench(bench_count, json);
    } else {
        if (scenario) {
            tl("SCÉNARIO", "lecture de %s", scenario);
            play_scenario(scenario);
        }
        if (interactive) {
            pthread_create(&console, NULL, console_thread, NULL);
            pthread_detach(console);
            while (atomic_load(&running)) usleep(50 * 1000);
        } else {
            int64_t end = now_ns() + grace_ms * MS;            /* attendre les dernières décisions */
            while (atomic_load(&running) && now_ns() < end) usleep(20 * 1000);
        }
    }

    /* Arrêt : RX d'abord, puis réveil des travailleurs (V(full) sans message = fin). */
    atomic_store(&running, 0);
    pthread_join(rx, NULL);
    usleep(100 * 1000);
    for (int i = 0; i < NWORKERS; i++) sem_post(&q_full);
    for (int i = 0; i < NWORKERS; i++) pthread_join(workers[i], NULL);
    close(srv);

    pthread_mutex_lock(&stats_lock);
    summary_t se = summarize(e2e.v, e2e.n);
    double first_to_last = first_event_ns && last_decision_ns ? (last_decision_ns - first_event_ns) / 1e6 : -1;
    pthread_mutex_unlock(&stats_lock);

    if (!bench) {
        printf("\n===== Résumé du nœud A =====\n");
        print_summary("événement -> décision de C reçue", se);
        if (first_to_last >= 0)
            printf("  Événement initial -> décision finale appliquée : %.2f ms (inclut l'espacement du scénario)\n", first_to_last);
        printf("  Décisions reçues %d, appliquées %d, perdues (tampon plein) %d, conflits de porte %d\n",
               atomic_load(&rx_count), atomic_load(&decisions_applied), atomic_load(&rx_dropped),
               atomic_load(&gate_conflicts));
        printf("  Trajets de bus %d, demandes de bus expirées %d\n", atomic_load(&bus_trips),
               atomic_load(&bus_timeouts));
        status();
        int n = npending < PCAP ? npending : PCAP;
        printf("\n  Événements sans décision de C (plan inchangé ou simple mise à jour) :\n");
        for (int i = 0; i < n; i++)
            if (!pending[i].answered) printf("    %s (%s)\n", pending[i].id, pending[i].what);
    }
    json_summary(json, "event_to_decision_ms", se, ",");
    fprintf(json, "  \"first_event_to_last_decision_ms\": %.3f,\n", first_to_last);
    fprintf(json, "  \"decisions_received\": %d, \"decisions_applied\": %d, \"decisions_dropped\": %d,\n",
            atomic_load(&rx_count), atomic_load(&decisions_applied), atomic_load(&rx_dropped));
    fprintf(json, "  \"gate_conflicts\": %d, \"bus_trips\": %d, \"bus_timeouts\": %d\n}\n",
            atomic_load(&gate_conflicts), atomic_load(&bus_trips), atomic_load(&bus_timeouts));
    fclose(json);
    if (timeline) fclose(timeline);
    printf("\nRésultats : %s (chronologie : %s)\n", out, tl_path);
    return 0;
}
