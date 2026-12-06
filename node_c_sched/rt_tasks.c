/*
 * Nœud C — Decision / Scheduler : tâches temps réel avec des threads POSIX.
 *
 *   Tâche   Rôle                         Type        Période   Deadline
 *   T1      surveillance des vols        périodique  100 ms    100 ms
 *   T2      surveillance des files       périodique  500 ms    500 ms
 *   T3      prédiction IA (nœud B)       sporadique  -         200 ms
 *   T4      décision et ressources       sporadique  -         100 ms
 *   ALERTE  alerte critique              sporadique  -          50 ms
 *   RX      réception (mode --listen)    sporadique  -          -
 *
 * Le nœud B (node_b_ai/) répond aux requêtes PREDICT par un PREDICT_RESULT :
 * probabilité de correspondance manquée et niveau LOW, MODERATE, HIGH ou
 * CRITICAL (docs/protocol.md). C est le seul à l'interroger, par T3.
 *
 * Mode scénario (par défaut, M3) : le scénario TU701 est joué par le nœud C.
 *   retard détecté par T1   -> T3 demande le risque à B -> T4 décide
 *   porte perdue (T1)       -> ALERTE                   -> T4 réaffecte une porte
 *   nouvelle file (T2)      -> mise à jour de l'attente au contrôle de sécurité
 *
 * Mode M6 (--m6) : TU702, TU703 et TU701 sont retardés au même instant.
 *   --priority fixe : T4 traite les décisions dans l'ordre d'arrivée.
 *   --priority ia   : T4 traite CRITICAL, puis HIGH, MODERATE, LOW (puis risque).
 *   --t4-work MS    : coût simulé d'une décision (porte, trajet, notification).
 *
 * Mode distribué (--listen PORT, M7) : A -> C, C <-> B, C -> A.
 *   RX reçoit FLIGHT_DELAY, GATE_UNAVAILABLE et QUEUE_UPDATE du nœud A, une
 *   ligne par connexion, et ignore les doublons (même id). Un FLIGHT_DELAY
 *   active T3, qui interroge B ; il peut porter la requête PREDICT complète.
 *
 * Décision (T4) : porte + action selon le niveau de risque, avec un plan
 * mémorisé par vol (nouveau, déjà actif, renforcé, allégé). Avec --a-port,
 * chaque décision qui apporte du nouveau est envoyée au nœud A (DECISION).
 *
 * Chaque tâche mesure son temps d'exécution, son temps de réponse et sa
 * latence de démarrage, puis le programme écrit un résumé JSON.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#define MS 1000000LL /* nanosecondes dans une milliseconde */

/* ------------------------------------------------------------------ */
/* Temps et journal                                                    */
/* ------------------------------------------------------------------ */

static int64_t t0;                 /* instant zéro du scénario (horloge monotone) */
static atomic_int running = 1;     /* passe à 0 à la fin de la simulation */

static int64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

/* Dort jusqu'à une date absolue : les périodes ne dérivent pas. */
static void sleep_until(int64_t when_ns)
{
    struct timespec ts = { when_ns / 1000000000LL, when_ns % 1000000000LL };
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {
    }
}

static pthread_mutex_t log_lock = PTHREAD_MUTEX_INITIALIZER;

static void log_msg(const char *who, const char *fmt, ...)
{
    va_list ap;
    pthread_mutex_lock(&log_lock);
    printf("[%8.2f ms] %-6s ", (now_ns() - t0) / 1e6, who);
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
    fflush(stdout);
    pthread_mutex_unlock(&log_lock);
}

/* ------------------------------------------------------------------ */
/* Description des tâches et mesures                                   */
/* ------------------------------------------------------------------ */

typedef struct {
    const char *name, *role, *type, *criticality;
    int period_ms;   /* 0 pour une tâche sporadique */
    int deadline_ms;
    int priority;    /* priorité SCHED_FIFO, ordre Deadline Monotonic */
    /* Mesures, écrites uniquement par le thread de la tâche. */
    long runs, misses;
    int64_t exec_min, exec_max, exec_sum; /* début -> fin */
    int64_t resp_max, resp_sum;           /* activation -> fin */
    int64_t lat_min, lat_max;             /* activation -> début */
} task_t;

enum { T1, T2, T3, T4, AL, NTASKS };

/* Les mesures (runs, exec_min, ...) démarrent à zéro. */
#define TASK(n, r, ty, c, p, d, prio) \
    { .name = n, .role = r, .type = ty, .criticality = c, .period_ms = p, .deadline_ms = d, .priority = prio }

static task_t tasks[NTASKS] = {
    TASK("T1", "Surveillance des vols", "périodique", "haute", 100, 100, 80),
    TASK("T2", "Surveillance des files passagers", "périodique", "moyenne", 500, 500, 60),
    TASK("T3", "Prédiction IA (appel du nœud B)", "sporadique", "haute", 0, 200, 70),
    TASK("T4", "Décision et gestion des ressources", "sporadique", "haute", 0, 100, 79),
    TASK("ALERTE", "Alerte critique (porte indisponible)", "sporadique", "critique", 0, 50, 90),
};

static void record(task_t *t, int64_t release, int64_t start, int64_t end)
{
    int64_t exec = end - start, resp = end - release, lat = start - release;
    if (t->runs == 0 || exec < t->exec_min) t->exec_min = exec;
    if (t->runs == 0 || lat < t->lat_min) t->lat_min = lat;
    if (exec > t->exec_max) t->exec_max = exec;
    if (lat > t->lat_max) t->lat_max = lat;
    if (resp > t->resp_max) t->resp_max = resp;
    t->exec_sum += exec;
    t->resp_sum += resp;
    t->runs++;
    if (resp > t->deadline_ms * MS) {
        t->misses++;
        log_msg(t->name, "DEADLINE DÉPASSÉE : %.3f ms > %d ms", resp / 1e6, t->deadline_ms);
    }
}

/* ------------------------------------------------------------------ */
/* État partagé de l'aéroport (protégé par un mutex)                   */
/* ------------------------------------------------------------------ */

typedef struct {
    const char *name;
    int unavailable;
    char owner[16]; /* vol affecté, "" si libre */
} gate_t;

#define FCAP 16
#define SNAP_CAP 4096
typedef struct {
    char id[16];
    int passengers;  /* passagers en correspondance */
    double risk;     /* dernière probabilité de correspondance manquée, -1 si inconnue */
    double slack_p50; /* dernière marge médiane prévue par B (min), NAN si inconnue */
    char level[16];  /* dernier niveau connu : LOW, MODERATE, HIGH, CRITICAL */
    char plan[16];   /* niveau du plan en cours, "" si aucun plan */
    double sent_risk; /* dernier risque annoncé au nœud A, -1 si aucun */
    /* Correspondance à ATL décrite pour le nœud B (requête PREDICT, vols simulés). */
    const char *transfer_type, *arr_concourse, *dep_concourse;
    int layover_min;
    const char *in_origin;
    int in_distance, in_elapsed, in_dep_hour, in_arr_hour;
    const char *out_dest;
    int out_distance, out_dep_hour;
    char snapshot[SNAP_CAP]; /* objet "predict" envoyé par A, "" si aucun */
} flight_t;

/* Jour simulé (décembre, samedi) et compagnie des vols du scénario. */
#define SCENARIO_AIRPORT "ATL"
#define SCENARIO_CARRIER "DL"
#define SCENARIO_MONTH 12
#define SCENARIO_DOW 6

#define FLIGHT(i, pax, tt, arr, dep, lay, org, odist, oel, odh, oah, dst, ddist, ddh)                   \
    { .id = i, .passengers = pax, .risk = -1.0, .sent_risk = -1.0, .slack_p50 = NAN, .level = "INCONNU", .transfer_type = tt, \
      .arr_concourse = arr, .dep_concourse = dep, .layover_min = lay, .in_origin = org,                 \
      .in_distance = odist, .in_elapsed = oel, .in_dep_hour = odh, .in_arr_hour = oah, .out_dest = dst, \
      .out_distance = ddist, .out_dep_hour = ddh }

static struct {
    pthread_mutex_t lock;
    int queue_people;         /* personnes au contrôle de sécurité */
    double security_wait_min; /* attente = file / 10 personnes par minute */
    int pending_queue;        /* file annoncée par A, appliquée par T2 ; -1 si rien */
    gate_t gates[3];
    flight_t flights[FCAP];
    int nflights;
} airport = {
    .lock = PTHREAD_MUTEX_INITIALIZER,
    .queue_people = 120,
    .security_wait_min = 12.0,
    .pending_queue = -1,
    .gates = { { "G12", 0, "TU701" }, { "G15", 0, "" }, { "G18", 0, "" } },
    /* Vol, passagers, transfert, concourses, escale prévue (min),
     * vol entrant (origine, miles, durée, heures de départ et d'arrivée), vol sortant. */
    .flights = { FLIGHT("TU701", 35, "D2D", "T", "F", 40, "ORD", 606, 118, 8, 10, "MIA", 594, 11),
                 FLIGHT("TU702", 24, "D2D", "B", "C", 55, "DFW", 731, 135, 7, 10, "BOS", 946, 11),
                 FLIGHT("TU703", 28, "D2D", "A", "D", 40, "JFK", 760, 150, 8, 10, "LAX", 1946, 11) },
    .nflights = 3,
};

/* Dossier du vol, créé s'il est inconnu. Appeler avec airport.lock. */
static flight_t *flight_of(const char *id)
{
    for (int i = 0; i < airport.nflights; i++)
        if (strcmp(airport.flights[i].id, id) == 0) return &airport.flights[i];
    if (airport.nflights == FCAP || !id[0]) return NULL;
    flight_t *f = &airport.flights[airport.nflights++];
    snprintf(f->id, sizeof f->id, "%s", id);
    f->risk = -1.0;
    f->sent_risk = -1.0;
    f->slack_p50 = NAN;
    snprintf(f->level, sizeof f->level, "INCONNU");
    f->plan[0] = '\0';
    f->snapshot[0] = '\0';
    return f; /* sans description : seul un FLIGHT_DELAY complet de A permet d'interroger B */
}

/* Niveaux du nœud B : LOW < MODERATE < HIGH < CRITICAL.
 * Un risque inconnu est traité comme critique, par prudence. */
static int level_rank(const char *level)
{
    if (strcmp(level, "LOW") == 0) return 1;
    if (strcmp(level, "MODERATE") == 0) return 2;
    if (strcmp(level, "HIGH") == 0) return 3;
    return 4;
}

/* ------------------------------------------------------------------ */
/* Files de travaux entre tâches (mutex + variable de condition)       */
/* ------------------------------------------------------------------ */

typedef struct {
    char id[129];       /* identifiant de l'événement d'origine */
    char flight[16];
    char gate[8];
    int delay_min;      /* retard au départ du vol entrant (inbound.dep_delay de PREDICT) */
    double risk;        /* probabilité de correspondance manquée, -1 si inconnue */
    char level[16];     /* LOW, MODERATE, HIGH, CRITICAL ou INCONNU */
    double slack_p50;   /* marge médiane prévue par B (min) ; NAN si inconnue */
    long seq;           /* ordre d'arrivée dans la file */
    int64_t event_ns;   /* date de l'événement initial (bout en bout) */
    int64_t release_ns; /* activation de la tâche qui reçoit le travail */
} job_t;

#define QCAP 64
typedef struct {
    job_t items[QCAP];
    int head, count, closed;
    long next_seq;
    int ai_order; /* 1 : file triée par l'IA (M6) ; 0 : ordre d'arrivée */
    pthread_mutex_t lock;
    pthread_cond_t ready;
} queue_t;

#define QUEUE_INIT { .lock = PTHREAD_MUTEX_INITIALIZER, .ready = PTHREAD_COND_INITIALIZER }
static queue_t q_t3 = QUEUE_INIT, q_t4 = QUEUE_INIT, q_alert = QUEUE_INIT;

/* Déposer des travaux = activer la tâche sporadique qui attend sur la file.
 * Plusieurs travaux déposés ensemble sont activés au même instant. */
static void queue_push_many(queue_t *q, job_t *jobs, int n)
{
    int64_t now = now_ns();
    pthread_mutex_lock(&q->lock);
    for (int i = 0; i < n && q->count < QCAP; i++) {
        jobs[i].release_ns = now;
        jobs[i].seq = q->next_seq++;
        q->items[(q->head + q->count) % QCAP] = jobs[i];
        q->count++;
    }
    pthread_cond_broadcast(&q->ready);
    pthread_mutex_unlock(&q->lock);
}

static void queue_push(queue_t *q, job_t job)
{
    queue_push_many(q, &job, 1);
}

/* Règle M6 (compte rendu IA, § 6.2). Les décisions de T4 ont toutes la même
 * priorité temps réel (DM) : l'IA ne départage que des travaux de rang égal.
 * Ordre IA : CRITICAL > HIGH > MODERATE > LOW, puis risque le plus élevé, puis arrivée.
 * Ordre fixe : arrivée seulement. */
static int goes_before(const queue_t *q, const job_t *a, const job_t *b)
{
    if (q->ai_order) {
        int ra = level_rank(a->level), rb = level_rank(b->level);
        if (ra != rb) return ra > rb;
        if (a->risk != b->risk) return a->risk > b->risk;
    }
    return a->seq < b->seq;
}

/* Retire le travail prioritaire (appeler avec q->lock, file non vide). */
static void take(queue_t *q, job_t *job)
{
    int best = 0;
    for (int i = 1; i < q->count; i++)
        if (goes_before(q, &q->items[(q->head + i) % QCAP], &q->items[(q->head + best) % QCAP]))
            best = i;
    *job = q->items[(q->head + best) % QCAP];
    for (int i = best; i > 0; i--) /* referme le trou en décalant les travaux précédents */
        q->items[(q->head + i) % QCAP] = q->items[(q->head + i - 1) % QCAP];
    q->head = (q->head + 1) % QCAP;
    q->count--;
}

/* Bloque jusqu'au prochain travail ; renvoie 0 quand la file est fermée et vide. */
static int queue_pop(queue_t *q, job_t *job)
{
    pthread_mutex_lock(&q->lock);
    while (q->count == 0 && !q->closed)
        pthread_cond_wait(&q->ready, &q->lock);
    int ok = q->count > 0;
    if (ok) take(q, job);
    pthread_mutex_unlock(&q->lock);
    return ok;
}

/* Comme queue_pop, sans attendre : renvoie 0 si la file est vide. */
static int queue_try_pop(queue_t *q, job_t *job)
{
    pthread_mutex_lock(&q->lock);
    int ok = q->count > 0;
    if (ok) take(q, job);
    pthread_mutex_unlock(&q->lock);
    return ok;
}

static void queue_close(queue_t *q)
{
    pthread_mutex_lock(&q->lock);
    q->closed = 1;
    pthread_cond_broadcast(&q->ready);
    pthread_mutex_unlock(&q->lock);
}

/* ------------------------------------------------------------------ */
/* Scénario TU701 (temps compressé : une minute du scénario ≈ 500 ms)  */
/* ------------------------------------------------------------------ */

typedef enum { FLIGHT_DELAY, GATE_UNAVAILABLE, QUEUE_UPDATE } kind_t;

typedef struct {
    int at_ms;
    kind_t kind;
    const char *label;
    const char *flight;
    int delay_min;      /* FLIGHT_DELAY */
    const char *gate;   /* GATE_UNAVAILABLE */
    int queue_people;   /* QUEUE_UPDATE */
    int done;           /* lu et écrit par le seul thread qui traite ce type */
} event_t;

static event_t tu701_story[] = {
    { 520, FLIGHT_DELAY, "10:05 TU701 retard 20 min", "TU701", 20, NULL, 0, 0 },
    { 1030, GATE_UNAVAILABLE, "10:06 porte G12 indisponible", "TU701", 0, "G12", 0, 0 },
    { 1540, QUEUE_UPDATE, "10:07 file de sécurité à 150 personnes", NULL, 0, NULL, 150, 0 },
    { 2050, FLIGHT_DELAY, "10:08 TU701 retard porté à 25 min", "TU701", 25, NULL, 0, 0 },
};

/* M6 : trois retards détectés au même instant, dans l'ordre TU702, TU703, TU701. */
static event_t m6_story[] = {
    { 520, FLIGHT_DELAY, "TU702 retard 8 min", "TU702", 8, NULL, 0, 0 },
    { 520, FLIGHT_DELAY, "TU703 retard 15 min", "TU703", 15, NULL, 0, 0 },
    { 520, FLIGHT_DELAY, "TU701 retard 20 min", "TU701", 20, NULL, 0, 0 },
};

static event_t *scenario = tu701_story;
static size_t nevents = sizeof tu701_story / sizeof tu701_story[0];

/* ------------------------------------------------------------------ */
/* Messages TCP (une ligne JSON par message)                           */
/* ------------------------------------------------------------------ */

static const char *b_host = "127.0.0.1";
static int b_port = 9102;
static const char *a_host = "127.0.0.1";
static int a_port; /* 0 : les décisions sont seulement affichées */

/* Lit une ligne JSON (jusqu'à '\n', 8192 octets au plus) ; délai fixé par SO_RCVTIMEO. */
static void read_line(int fd, char *buf, size_t cap)
{
    size_t got = 0;
    buf[0] = '\0';
    while (got < cap - 1) {
        ssize_t r = recv(fd, buf + got, cap - 1 - got, 0);
        if (r <= 0) break;
        got += r;
        buf[got] = '\0';
        if (strchr(buf, '\n')) break;
    }
}

/* Ouvre une connexion, envoie une ligne et referme (sans accusé de réception). */
static int send_line(const char *host, int port, const char *msg, int len, int timeout_ms)
{
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct timeval tv = { 0, timeout_ms * 1000 };
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(port) };
    inet_pton(AF_INET, host, &addr.sin_addr);
    int ok = connect(fd, (struct sockaddr *)&addr, sizeof addr) == 0
             && send(fd, msg, len, MSG_NOSIGNAL) == len;
    close(fd);
    return ok ? 0 : -1;
}

/* Requête-réponse : ouvre une connexion, envoie une ligne, lit une ligne et referme.
 * Renvoie 0 si une réponse a été lue. */
static int request_line(const char *host, int port, const char *msg, int len,
                        char *reply, size_t cap, int timeout_ms)
{
    reply[0] = '\0';
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct timeval tv = { timeout_ms / 1000, (timeout_ms % 1000) * 1000 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(port) };
    inet_pton(AF_INET, host, &addr.sin_addr);
    if (connect(fd, (struct sockaddr *)&addr, sizeof addr) == 0
        && send(fd, msg, len, MSG_NOSIGNAL) == len)
        read_line(fd, reply, cap);
    close(fd);
    return reply[0] ? 0 : -1;
}

/* Renvoie un pointeur sur la valeur de la clé "key" (après le deux-points et les
 * espaces), ou NULL. Accepte le JSON compact comme le JSON avec espaces. */
static const char *json_value(const char *line, const char *key)
{
    char pattern[64];
    snprintf(pattern, sizeof pattern, "\"%s\"", key);
    for (const char *p = strstr(line, pattern); p; p = strstr(p + 1, pattern)) {
        const char *v = p + strlen(pattern);
        while (*v == ' ' || *v == '\t') v++;
        if (*v != ':') continue; /* le texte apparaissait comme valeur, pas comme clé */
        v++;
        while (*v == ' ' || *v == '\t') v++;
        return v;
    }
    return NULL;
}

/* Copie dans out la chaîne associée à "key". Renvoie 0 si elle existe, n'est pas
 * vide et tient dans out. */
static int json_string(const char *line, const char *key, char *out, size_t cap)
{
    const char *v = json_value(line, key);
    if (!v || *v != '"') return -1;
    v++;
    size_t n = strcspn(v, "\"");
    if (n == 0 || n >= cap) return -1;
    memcpy(out, v, n);
    out[n] = '\0';
    return 0;
}

/* Copie dans out l'objet JSON associé à "key" (accolades comprises), en tenant
 * compte des chaînes, qui peuvent contenir des accolades. Renvoie 0 si trouvé. */
static int extract_object(const char *line, const char *key, char *out, size_t cap)
{
    const char *p = json_value(line, key);
    if (!p || *p != '{') return -1;
    const char *start = p;
    int depth = 0, in_string = 0;
    for (; *p; p++) {
        if (in_string) {
            if (*p == '\\' && p[1]) p++;
            else if (*p == '"') in_string = 0;
        } else if (*p == '"') {
            in_string = 1;
        } else if (*p == '{') {
            depth++;
        } else if (*p == '}' && --depth == 0) {
            size_t len = (size_t)(p - start) + 1;
            if (len >= cap) return -1;
            memcpy(out, start, len);
            out[len] = '\0';
            return 0;
        }
    }
    return -1;
}

/* Construit la requête PREDICT du vol, sur une ligne. Si A a envoyé l'objet
 * "predict", il est repris tel quel ; sinon le vol simulé est décrit avec son
 * retard au départ (inbound.dep_delay : B passe alors en mode postdep).
 * Renvoie la longueur du message, ou -1 si le vol n'est pas décrit. */
static int build_predict(const job_t *job, char *msg, size_t cap)
{
    int len = -1;
    pthread_mutex_lock(&airport.lock);
    flight_t *f = flight_of(job->flight);
    if (f && f->snapshot[0] == '{' && strlen(f->snapshot) > 2) {
        /* {"type":"PREDICT","request_id":"<id>",<champs de l'objet envoyé par A>} */
        len = snprintf(msg, cap, "{\"type\":\"PREDICT\",\"request_id\":\"%s\",%s\n", job->id, f->snapshot + 1);
    } else if (f && f->transfer_type) {
        len = snprintf(msg, cap,
            "{\"type\":\"PREDICT\",\"request_id\":\"%s\",\"airport_code\":\"%s\",\"transfer_type\":\"%s\","
            "\"arrival_concourse\":\"%s\",\"departure_concourse\":\"%s\",\"scheduled_layover_min\":%d,"
            "\"inbound\":{\"origin\":\"%s\",\"op_unique_carrier\":\"%s\",\"distance\":%d,"
            "\"crs_elapsed_time\":%d,\"crs_dep_hour\":%d,\"crs_arr_hour\":%d,\"month\":%d,"
            "\"day_of_week\":%d,\"dep_delay\":%d},"
            "\"outbound\":{\"dest\":\"%s\",\"op_unique_carrier\":\"%s\",\"distance\":%d,"
            "\"crs_dep_hour\":%d,\"month\":%d,\"day_of_week\":%d}}\n",
            job->id, SCENARIO_AIRPORT, f->transfer_type, f->arr_concourse, f->dep_concourse,
            f->layover_min, f->in_origin, SCENARIO_CARRIER, f->in_distance, f->in_elapsed,
            f->in_dep_hour, f->in_arr_hour, SCENARIO_MONTH, SCENARIO_DOW, job->delay_min,
            f->out_dest, SCENARIO_CARRIER, f->out_distance, f->out_dep_hour, SCENARIO_MONTH, SCENARIO_DOW);
    }
    pthread_mutex_unlock(&airport.lock);
    return len > 0 && (size_t)len < cap ? len : -1;
}

/* Lit un PREDICT_RESULT : probabilité de correspondance manquée, niveau et marge
 * médiane. Renvoie 0 si la réponse est valide. */
static int parse_predict_result(const char *line, job_t *job)
{
    char type[32];
    const char *prob = json_value(line, "miss_probability");
    const char *slack = json_value(line, "slack_minutes");
    if (json_string(line, "type", type, sizeof type) != 0 || strcmp(type, "PREDICT_RESULT") != 0
        || !prob || json_string(line, "risk_tier", job->level, sizeof job->level) != 0)
        return -1;
    job->risk = strtod(prob, NULL);
    job->slack_p50 = NAN;
    if (slack && *slack == '{' && (slack = json_value(slack, "p50")))
        job->slack_p50 = strtod(slack, NULL);
    return 0;
}

/* T3 : envoie PREDICT au nœud B et lit sa réponse. Renvoie 0 si B a répondu,
 * -1 si B est injoignable, -2 si B refuse la requête (code dans err),
 * -3 si le vol n'est pas décrit. */
static int ask_node_b(job_t *job, char *err, size_t errcap)
{
    static char msg[SNAP_CAP + 256], reply[65537]; /* utilisés par T3 seulement */
    int len = build_predict(job, msg, sizeof msg);
    if (len < 0) return -3;
    /* 150 ms : on reste sous la deadline de T3 */
    if (request_line(b_host, b_port, msg, len, reply, sizeof reply, 150) != 0) return -1;
    if (parse_predict_result(reply, job) == 0) return 0;
    return json_string(reply, "code", err, errcap) == 0 ? -2 : -1;
}

/* Au démarrage : demande HEALTH au nœud B pour afficher la version de son modèle. */
static void print_node_b_health(void)
{
    char reply[8193], version[64];
    const char *msg = "{\"type\":\"HEALTH\",\"request_id\":\"c-demarrage\"}\n";
    if (request_line(b_host, b_port, msg, (int)strlen(msg), reply, sizeof reply, 1000) == 0
        && json_string(reply, "model_version", version, sizeof version) == 0)
        printf("Nœud B (%s:%d) : prêt, modèle %s\n", b_host, b_port, version);
    else
        printf("Nœud B (%s:%d) : injoignable, T4 décidera sans IA\n", b_host, b_port);
}

/* ------------------------------------------------------------------ */
/* Décision (T4)                                                       */
/* ------------------------------------------------------------------ */

typedef struct {
    char id[129], flight[16], level[16], gate[8];
    const char *gate_action; /* KEEP, REASSIGN, UNCHANGED, NO_FREE_GATE */
    const char *action;      /* PRIORITY_PLAN, REINFORCED_MONITORING, NOTIFY, NORMAL_FOLLOW_UP,
                                CAUTIOUS_PRIORITY */
    const char *plan;        /* NEW, ACTIVE, ESCALATED, DOWNGRADED */
    char text[200];
    double risk, slack_p50, end_to_end_ms;
    double response_ms; /* activation de T4 -> décision prise */
    int order;          /* rang de traitement par T4 (1 = premier) */
    int passengers;
    int notify;    /* 1 si la décision apporte du nouveau */
    int delivered; /* 1 : reçue par A ; 0 : non envoyée ; -1 : A injoignable */
} decision_t;

#define DCAP 256
static decision_t decisions[DCAP];
static int ndecisions;                  /* écrit par T4 seulement */
static long sent_to_a, a_unreachable;   /* écrits par T4 seulement */

static void decide(const job_t *job, decision_t *d)
{
    char gate_txt[64];
    pthread_mutex_lock(&airport.lock);

    /* 1. Porte : on ne change de porte que si la porte du vol est fermée. */
    gate_t *current = NULL, *free_gate = NULL;
    for (int i = 0; i < 3; i++) {
        gate_t *g = &airport.gates[i];
        if (strcmp(g->owner, job->flight) == 0) current = g;
        else if (!g->unavailable && g->owner[0] == '\0' && !free_gate) free_gate = g;
    }
    d->gate[0] = '\0';
    if (!current) {
        /* Vol dont la porte n'est pas suivie par C : la porte reste gérée par A. */
        d->gate_action = "UNCHANGED";
        snprintf(gate_txt, sizeof gate_txt, "porte inchangée");
    } else if (!current->unavailable) {
        d->gate_action = "KEEP";
        snprintf(d->gate, sizeof d->gate, "%s", current->name);
        snprintf(gate_txt, sizeof gate_txt, "porte %s conservée", current->name);
    } else if (free_gate) {
        current->owner[0] = '\0';
        snprintf(free_gate->owner, sizeof free_gate->owner, "%s", job->flight);
        d->gate_action = "REASSIGN";
        snprintf(d->gate, sizeof d->gate, "%s", free_gate->name);
        snprintf(gate_txt, sizeof gate_txt, "nouvelle porte %s réservée", free_gate->name);
    } else {
        d->gate_action = "NO_FREE_GATE";
        snprintf(gate_txt, sizeof gate_txt, "aucune porte libre");
    }

    /* 2. Plan : comparé au plan déjà en cours pour ce vol. */
    flight_t *f = flight_of(job->flight);
    int rank = level_rank(job->level);
    const char *plan_txt;
    if (!f || !f->plan[0]) { d->plan = "NEW"; plan_txt = "plan démarré"; }
    else if (rank == level_rank(f->plan)) { d->plan = "ACTIVE"; plan_txt = "plan déjà actif"; }
    else if (rank > level_rank(f->plan)) { d->plan = "ESCALATED"; plan_txt = "plan renforcé"; }
    else { d->plan = "DOWNGRADED"; plan_txt = "plan allégé"; }
    if (f) snprintf(f->plan, sizeof f->plan, "%s", job->level);
    d->passengers = f ? f->passengers : 0;
    /* Nouveau risque (écart d'au moins 0,5 point avec le dernier annoncé) : A doit le connaître. */
    int risk_changed = f && job->risk >= 0.0 && fabs(job->risk - f->sent_risk) >= 0.005;
    if (risk_changed && strcmp(d->plan, "ACTIVE") == 0) plan_txt = "plan déjà actif, risque mis à jour";
    /* Rien de nouveau (même plan, même porte, même risque) : inutile de déranger A. */
    d->notify = strcmp(d->plan, "ACTIVE") != 0 || strcmp(d->gate_action, "REASSIGN") == 0 || risk_changed;
    if (f && d->notify) f->sent_risk = job->risk;
    pthread_mutex_unlock(&airport.lock);

    /* 3. Action selon le niveau de risque fourni par l'IA. */
    const char *action_txt;
    if (strcmp(job->level, "CRITICAL") == 0) {
        d->action = "PRIORITY_PLAN";
        action_txt = "plan prioritaire : trajet guidé et notification immédiate";
    } else if (strcmp(job->level, "HIGH") == 0) {
        d->action = "REINFORCED_MONITORING";
        action_txt = "surveillance renforcée et notification";
    } else if (strcmp(job->level, "MODERATE") == 0) {
        d->action = "NOTIFY";
        action_txt = "notification des passagers";
    } else if (strcmp(job->level, "LOW") == 0) {
        d->action = "NORMAL_FOLLOW_UP";
        action_txt = "suivi normal";
    } else {
        d->action = "CAUTIOUS_PRIORITY";
        action_txt = "risque inconnu : traitement prioritaire par prudence";
    }
    snprintf(d->text, sizeof d->text, "%s ; %s (%s)", gate_txt, action_txt, plan_txt);
}

/* Envoie la décision au nœud A (une ligne JSON par connexion, sans accusé). */
static int send_decision(const decision_t *d)
{
    char msg[1024], gate[16] = "null", risk[32] = "null", slack[32] = "null";
    if (d->gate[0]) snprintf(gate, sizeof gate, "\"%s\"", d->gate);
    if (d->risk >= 0) snprintf(risk, sizeof risk, "%.6f", d->risk);
    if (!isnan(d->slack_p50)) snprintf(slack, sizeof slack, "%.1f", d->slack_p50);
    int len = snprintf(msg, sizeof msg,
        "{\"id\":\"%.120s-DEC\",\"type\":\"DECISION\",\"origin\":\"C\",\"timestamp_ns\":%lld,"
        "\"payload\":{\"flight_id\":\"%s\",\"gate_action\":\"%s\",\"gate\":%s,\"action\":\"%s\","
        "\"plan\":\"%s\",\"risk\":%s,\"risk_level\":\"%s\",\"slack_p50_min\":%s,"
        "\"connecting_passengers\":%d}}\n",
        d->id, (long long)now_ns(), d->flight, d->gate_action, gate, d->action,
        d->plan, risk, d->level, slack, d->passengers);
    return send_line(a_host, a_port, msg, len, 50); /* 50 ms : reste sous la deadline de T4 */
}

/* ------------------------------------------------------------------ */
/* Threads                                                             */
/* ------------------------------------------------------------------ */

/* T1 : toutes les 100 ms, détecte les retards et les portes perdues. */
static void *t1_flights(void *arg)
{
    task_t *t = arg;
    for (int64_t release = t0; atomic_load(&running); release += t->period_ms * MS) {
        sleep_until(release);
        int64_t start = now_ns();
        job_t delays[QCAP];
        int ndelays = 0;
        for (size_t i = 0; i < nevents; i++) {
            event_t *e = &scenario[i];
            if (e->done || e->kind == QUEUE_UPDATE || start < t0 + e->at_ms * MS) continue;
            e->done = 1;
            job_t job = { .event_ns = t0 + e->at_ms * MS };
            snprintf(job.id, sizeof job.id, "C-%zu-%s", i + 1, e->flight);
            snprintf(job.flight, sizeof job.flight, "%s", e->flight);
            if (e->kind == FLIGHT_DELAY && ndelays < QCAP) {
                job.delay_min = e->delay_min;
                log_msg("T1", "%s -> active T3", e->label);
                delays[ndelays++] = job;
            } else if (e->kind == GATE_UNAVAILABLE) {
                snprintf(job.gate, sizeof job.gate, "%s", e->gate);
                log_msg("T1", "%s -> active ALERTE", e->label);
                queue_push(&q_alert, job);
            }
        }
        if (ndelays) queue_push_many(&q_t3, delays, ndelays); /* retards vus au même réveil */
        record(t, release, start, now_ns());
    }
    return NULL;
}

/* T2 : toutes les 500 ms, met à jour la file du contrôle de sécurité
 * (événement du scénario ou nouvelle file annoncée par A). */
static void *t2_queues(void *arg)
{
    task_t *t = arg;
    for (int64_t release = t0; atomic_load(&running); release += t->period_ms * MS) {
        sleep_until(release);
        int64_t start = now_ns();
        int people = -1;
        char label[64] = "";
        for (size_t i = 0; i < nevents; i++) {
            event_t *e = &scenario[i];
            if (e->done || e->kind != QUEUE_UPDATE || start < t0 + e->at_ms * MS) continue;
            e->done = 1;
            people = e->queue_people;
            snprintf(label, sizeof label, "%s", e->label);
        }
        pthread_mutex_lock(&airport.lock);
        if (people < 0 && airport.pending_queue >= 0) {
            people = airport.pending_queue;
            snprintf(label, sizeof label, "file annoncée par A : %d personnes", people);
        }
        airport.pending_queue = -1;
        if (people >= 0) {
            airport.queue_people = people;
            airport.security_wait_min = people / 10.0;
        }
        double wait = airport.security_wait_min;
        pthread_mutex_unlock(&airport.lock);
        if (people >= 0)
            log_msg("T2", "%s -> attente estimée %.1f min", label, wait);
        record(t, release, start, now_ns());
    }
    return NULL;
}

/* T3 : à chaque retard, demande le risque au nœud B. Les retards détectés
 * ensemble sont traités en lot, et leurs résultats arrivent ensemble à T4. */
static void *t3_predict(void *arg)
{
    task_t *t = arg;
    job_t batch[QCAP];
    while (queue_pop(&q_t3, &batch[0])) {
        int n = 1;
        while (n < QCAP && queue_try_pop(&q_t3, &batch[n])) n++;
        for (int i = 0; i < n; i++) {
            job_t *job = &batch[i];
            char err[64] = "";
            int64_t start = now_ns();
            int status = ask_node_b(job, err, sizeof err);
            if (status != 0) {
                job->risk = -1.0;
                job->slack_p50 = NAN;
                snprintf(job->level, sizeof job->level, "INCONNU");
            }
            pthread_mutex_lock(&airport.lock);
            flight_t *f = flight_of(job->flight);
            if (f) {
                f->risk = job->risk;
                f->slack_p50 = job->slack_p50;
                snprintf(f->level, sizeof f->level, "%s", job->level);
            }
            pthread_mutex_unlock(&airport.lock);
            int64_t end = now_ns();
            record(t, job->release_ns, start, end);
            if (status == 0)
                log_msg("T3", "%s : risque %.2f %% (%s), marge médiane %.0f min, réponse de B en %.3f ms",
                        job->flight, job->risk * 100, job->level, job->slack_p50, (end - start) / 1e6);
            else if (status == -2)
                log_msg("T3", "%s : B refuse la requête (%s) -> T4 décidera sans IA", job->flight, err);
            else if (status == -3)
                log_msg("T3", "%s : vol non décrit, B ne peut pas l'évaluer -> T4 décidera sans IA",
                        job->flight);
            else
                log_msg("T3", "%s : nœud B injoignable -> T4 décidera sans IA", job->flight);
        }
        if (n > 1) log_msg("T3", "%d résultats transmis ensemble -> active T4", n);
        queue_push_many(&q_t4, batch, n);
    }
    return NULL;
}

/* ALERTE : marque la porte indisponible et demande une réaffectation à T4. */
static void *alert_task(void *arg)
{
    task_t *t = arg;
    job_t job;
    while (queue_pop(&q_alert, &job)) {
        int64_t start = now_ns();
        job.flight[0] = '\0';
        pthread_mutex_lock(&airport.lock);
        for (int i = 0; i < 3; i++) {
            gate_t *g = &airport.gates[i];
            if (strcmp(g->name, job.gate) != 0) continue;
            g->unavailable = 1;
            snprintf(job.flight, sizeof job.flight, "%s", g->owner);
        }
        flight_t *f = job.flight[0] ? flight_of(job.flight) : NULL;
        job.risk = f ? f->risk : -1.0;
        job.slack_p50 = f ? f->slack_p50 : NAN;
        snprintf(job.level, sizeof job.level, "%s", f ? f->level : "INCONNU");
        pthread_mutex_unlock(&airport.lock);
        int64_t end = now_ns();
        record(t, job.release_ns, start, end);
        if (job.flight[0]) {
            log_msg("ALERTE", "porte %s fermée, vol %s à réaffecter -> active T4", job.gate, job.flight);
            queue_push(&q_t4, job);
        } else {
            log_msg("ALERTE", "porte %s fermée, aucun vol concerné", job.gate);
        }
    }
    return NULL;
}

static int listen_port;  /* 0 : mode scénario ; sinon mode distribué (A -> C, C <-> B, C -> A) */
static int t4_work_ms;   /* coût simulé d'une décision (recherche de porte, trajet, notification) */

/* Occupe le processeur pendant ms millisecondes. */
static void busy_work(int ms)
{
    int64_t end = now_ns() + ms * MS;
    while (now_ns() < end) {
    }
}

/* T4 : choisit la porte et l'action, puis prévient A si la décision est nouvelle. */
static void *t4_decide(void *arg)
{
    task_t *t = arg;
    job_t job;
    int order = 0;
    while (queue_pop(&q_t4, &job)) {
        int64_t start = now_ns();
        decision_t *d = &decisions[ndecisions < DCAP ? ndecisions++ : DCAP - 1];
        d->order = ++order;
        snprintf(d->id, sizeof d->id, "%s", job.id);
        snprintf(d->flight, sizeof d->flight, "%s", job.flight);
        snprintf(d->level, sizeof d->level, "%s", job.level);
        d->risk = job.risk;
        d->slack_p50 = job.slack_p50;
        decide(&job, d);
        busy_work(t4_work_ms);
        d->delivered = 0;
        if (a_port && d->notify) {
            d->delivered = send_decision(d) == 0 ? 1 : -1;
            if (d->delivered == 1) sent_to_a++;
            else a_unreachable++;
        }
        int64_t end = now_ns();
        record(t, job.release_ns, start, end);
        d->end_to_end_ms = (end - job.event_ns) / 1e6;
        d->response_ms = (end - job.release_ns) / 1e6;
        const char *sent = !a_port ? "" : d->delivered == 1 ? " -> envoyée à A"
                         : d->delivered == -1 ? " -> nœud A injoignable" : " -> rien de nouveau pour A";
        log_msg("T4", "DÉCISION n°%d %s : %s%s (réponse de T4 : %.3f ms ; %s -> décision : %.3f ms)",
                d->order, job.flight, d->text, sent, d->response_ms,
                listen_port ? "réception" : "événement", d->end_to_end_ms);
    }
    return NULL;
}

/* RX : reçoit les messages que le nœud A pousse sur le port de C (une ligne par
 * connexion) : FLIGHT_DELAY, GATE_UNAVAILABLE et QUEUE_UPDATE. */
#define SEEN_CAP 256
static long rx_delay, rx_gate, rx_queue, rx_duplicates, rx_invalid; /* écrits par RX seulement */

static void *rx_task(void *arg)
{
    (void)arg;
    static char seen[SEEN_CAP][129]; /* derniers identifiants reçus, pour ignorer les doublons */
    static char snapshot[SNAP_CAP];  /* objet "predict" d'un FLIGHT_DELAY */
    int nseen = 0;

    sleep_until(t0); /* démarre avec les autres threads */
    int srv = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(listen_port),
                                .sin_addr.s_addr = htonl(INADDR_ANY) };
    if (srv < 0 || bind(srv, (struct sockaddr *)&addr, sizeof addr) < 0 || listen(srv, 32) < 0) {
        perror("écoute du port de C");
        atomic_store(&running, 0);
        return NULL;
    }
    log_msg("RX", "en écoute sur le port %d : FLIGHT_DELAY, GATE_UNAVAILABLE et QUEUE_UPDATE (nœud A)",
            listen_port);

    while (atomic_load(&running)) {
        struct pollfd p = { .fd = srv, .events = POLLIN };
        if (poll(&p, 1, 100) <= 0) continue; /* revérifie running toutes les 100 ms */
        int fd = accept(srv, NULL, NULL);
        if (fd < 0) continue;
        int64_t received = now_ns();
        struct timeval tv = { 0, 100 * 1000 };
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
        char line[8193], id[129] = "";
        read_line(fd, line, sizeof line);
        close(fd);

        if (json_string(line, "id", id, sizeof id) != 0) {
            rx_invalid++;
            log_msg("RX", "message ignoré : id manquant");
            continue;
        }
        int duplicate = 0;
        for (int i = 0; i < nseen && i < SEEN_CAP; i++)
            if (strcmp(seen[i], id) == 0) duplicate = 1;
        if (duplicate) {
            rx_duplicates++;
            log_msg("RX", "%s déjà reçu : doublon ignoré", id);
            continue;
        }

        job_t job = { .event_ns = received, .slack_p50 = NAN };
        snprintf(job.id, sizeof job.id, "%s", id);
        char type[32] = "";
        json_string(line, "type", type, sizeof type);
        const char *delay = json_value(line, "delay_min");
        const char *pax = json_value(line, "connecting_passengers");
        const char *people = json_value(line, "queue_people");
        int n = 0;
        if (strcmp(type, "FLIGHT_DELAY") == 0
            && json_string(line, "flight_id", job.flight, sizeof job.flight) == 0) {
            rx_delay++;
            job.delay_min = delay ? atoi(delay) : 0;
            int has_snapshot = extract_object(line, "predict", snapshot, sizeof snapshot) == 0;
            pthread_mutex_lock(&airport.lock);
            flight_t *f = flight_of(job.flight);
            if (f && has_snapshot) snprintf(f->snapshot, sizeof f->snapshot, "%s", snapshot);
            else if (f) f->snapshot[0] = '\0'; /* sans "predict", pas d'ancienne requête réutilisée */
            if (f && pax) f->passengers = atoi(pax);
            pthread_mutex_unlock(&airport.lock);
            log_msg("RX", "%s retardé de %d min (annoncé par A%s) -> active T3", job.flight,
                    job.delay_min, has_snapshot ? ", requête PREDICT fournie" : "");
            queue_push(&q_t3, job);
        } else if (strcmp(type, "GATE_UNAVAILABLE") == 0
                   && json_string(line, "gate", job.gate, sizeof job.gate) == 0) {
            rx_gate++;
            log_msg("RX", "porte %s indisponible (annoncée par A) -> active ALERTE", job.gate);
            queue_push(&q_alert, job);
        } else if (strcmp(type, "QUEUE_UPDATE") == 0 && people && sscanf(people, "%d", &n) == 1 && n >= 0) {
            rx_queue++;
            pthread_mutex_lock(&airport.lock);
            airport.pending_queue = n;
            pthread_mutex_unlock(&airport.lock);
            log_msg("RX", "file de sécurité à %d personnes (annoncée par A) -> T2 la prendra en compte", n);
        } else {
            rx_invalid++;
            log_msg("RX", "message ignoré : type ou contenu invalide");
            continue;
        }
        snprintf(seen[nseen++ % SEEN_CAP], sizeof seen[0], "%s", id);
    }
    close(srv);
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Lancement, résumé et export                                         */
/* ------------------------------------------------------------------ */

static int use_fifo = 1;

/* Essaie SCHED_FIFO (droits root) ; sinon, ordonnanceur Linux par défaut. */
static pthread_t start_task(void *(*fn)(void *), task_t *t)
{
    pthread_t th;
    if (use_fifo) {
        pthread_attr_t attr;
        struct sched_param sp = { .sched_priority = t->priority };
        pthread_attr_init(&attr);
        pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
        pthread_attr_setschedpolicy(&attr, SCHED_FIFO);
        pthread_attr_setschedparam(&attr, &sp);
        int err = pthread_create(&th, &attr, fn, t);
        pthread_attr_destroy(&attr);
        if (err == 0) return th;
        use_fifo = 0;
    }
    if (pthread_create(&th, NULL, fn, t) != 0) {
        perror("pthread_create");
        exit(1);
    }
    return th;
}

static int m6;               /* 1 : scénario M6 (trois retards simultanés) */
static const char *priority = "fixe";

static void print_summary(void)
{
    if (m6) {
        printf("\nM6 — ordre %s, coût d'une décision %d ms, deadline de T4 : %d ms\n",
               priority, t4_work_ms, tasks[T4].deadline_ms);
        printf("Ordre  Vol    Niveau    Risque   Réponse de T4  Deadline\n");
        for (int i = 0; i < ndecisions && i < DCAP; i++) {
            decision_t *d = &decisions[i];
            printf("%5d  %-5s  %-8s  %5.2f %%  %10.3f ms  %s\n", d->order, d->flight, d->level,
                   d->risk * 100, d->response_ms,
                   d->response_ms <= tasks[T4].deadline_ms ? "respectée" : "DÉPASSÉE");
        }
    }
    printf("\nTache   T(ms)  D(ms)  Execs  C min    C moy    C max    Reponse max  Latence max  Depass.\n");
    for (int i = 0; i < NTASKS; i++) {
        task_t *t = &tasks[i];
        double n = t->runs ? (double)t->runs : 1.0;
        char period[8] = "-";
        if (t->period_ms) snprintf(period, sizeof period, "%d", t->period_ms);
        printf("%-7s %5s  %5d  %5ld  %7.3f  %7.3f  %7.3f  %11.3f  %11.3f  %7ld\n",
               t->name, period, t->deadline_ms, t->runs,
               t->exec_min / 1e6, t->exec_sum / n / 1e6, t->exec_max / 1e6,
               t->resp_max / 1e6, t->lat_max / 1e6, t->misses);
    }
    printf("(temps en ms ; T = période, D = deadline, C = temps d'exécution)\n");
    if (listen_port)
        printf("RX : %ld FLIGHT_DELAY, %ld GATE_UNAVAILABLE, %ld QUEUE_UPDATE reçus ; "
               "%ld doublons et %ld messages invalides ignorés\n",
               rx_delay, rx_gate, rx_queue, rx_duplicates, rx_invalid);
    if (a_port)
        printf("Nœud A (%s:%d) : %ld décisions envoyées, %ld échecs d'envoi\n",
               a_host, a_port, sent_to_a, a_unreachable);
}

static int write_json(const char *path, int duration_ms)
{
    FILE *f = fopen(path, "w");
    if (!f) return -1;
    double sum = 0, max = 0;
    int n = ndecisions < DCAP ? ndecisions : DCAP;
    for (int i = 0; i < n; i++) {
        sum += decisions[i].end_to_end_ms;
        if (decisions[i].end_to_end_ms > max) max = decisions[i].end_to_end_ms;
    }
    fprintf(f, "{\n  \"mode\": \"%s\",\n  \"policy\": \"%s\",\n  \"duration_ms\": %d,\n  \"node_b\": \"%s:%d\",\n"
               "  \"t4_order\": \"%s\",\n  \"t4_work_ms\": %d,\n",
            listen_port ? "distribué : A -> C, C <-> B, C -> A" : m6 ? "M6 : trois retards simultanés"
                                                                    : "scénario TU701 interne",
            use_fifo ? "SCHED_FIFO (priorités Deadline Monotonic)" : "SCHED_OTHER (ordonnanceur Linux par défaut)",
            duration_ms, b_host, b_port, priority, t4_work_ms);
    if (listen_port)
        fprintf(f, "  \"rx\": {\"port\": %d, \"flight_delay\": %ld, \"gate_unavailable\": %ld, "
                   "\"queue_update\": %ld, \"duplicates_ignored\": %ld, \"invalid\": %ld},\n",
                listen_port, rx_delay, rx_gate, rx_queue, rx_duplicates, rx_invalid);
    if (a_port)
        fprintf(f, "  \"node_a\": {\"address\": \"%s:%d\", \"decisions_sent\": %ld, \"send_failures\": %ld},\n",
                a_host, a_port, sent_to_a, a_unreachable);
    fprintf(f, "  \"%s_to_decision_ms\": {\"count\": %d, \"mean\": %.4f, \"max\": %.4f},\n  \"tasks\": [\n",
            listen_port ? "reception" : "event", n, n ? sum / n : 0.0, max);
    for (int i = 0; i < NTASKS; i++) {
        task_t *t = &tasks[i];
        double runs = t->runs ? (double)t->runs : 1.0;
        char period[16] = "null";
        if (t->period_ms) snprintf(period, sizeof period, "%d", t->period_ms);
        fprintf(f,
            "    {\"name\": \"%s\", \"role\": \"%s\", \"type\": \"%s\", \"criticality\": \"%s\", "
            "\"period_ms\": %s, \"deadline_ms\": %d, \"priority\": %d, \"runs\": %ld, "
            "\"exec_ms\": {\"min\": %.4f, \"mean\": %.4f, \"max\": %.4f}, "
            "\"response_ms\": {\"mean\": %.4f, \"max\": %.4f}, "
            "\"start_latency_ms\": {\"min\": %.4f, \"max\": %.4f}, \"jitter_ms\": %.4f, "
            "\"deadline_misses\": %ld}%s\n",
            t->name, t->role, t->type, t->criticality, period, t->deadline_ms, t->priority, t->runs,
            t->exec_min / 1e6, t->exec_sum / runs / 1e6, t->exec_max / 1e6,
            t->resp_sum / runs / 1e6, t->resp_max / 1e6,
            t->lat_min / 1e6, t->lat_max / 1e6, (t->lat_max - t->lat_min) / 1e6,
            t->misses, i + 1 < NTASKS ? "," : "");
    }
    fprintf(f, "  ],\n  \"decisions\": [\n");
    for (int i = 0; i < n; i++) {
        decision_t *d = &decisions[i];
        char slack[32] = "null";
        if (!isnan(d->slack_p50)) snprintf(slack, sizeof slack, "%.1f", d->slack_p50);
        fprintf(f, "    {\"order\": %d, \"flight\": \"%s\", \"risk\": %.6f, \"risk_level\": \"%s\", "
                   "\"slack_p50_min\": %s, \"gate_action\": \"%s\", \"action\": \"%s\", \"plan\": \"%s\", "
                   "\"sent_to_a\": %d, \"decision\": \"%s\", \"t4_response_ms\": %.4f, "
                   "\"t4_deadline_met\": %s, \"%s_to_decision_ms\": %.4f}%s\n",
                d->order, d->flight, d->risk, d->level, slack, d->gate_action, d->action, d->plan,
                d->delivered, d->text, d->response_ms,
                d->response_ms <= tasks[T4].deadline_ms ? "true" : "false",
                listen_port ? "reception" : "event", d->end_to_end_ms, i + 1 < n ? "," : "");
    }
    fprintf(f, "  ]\n}\n");
    return fclose(f);
}

static void stop(int sig)
{
    (void)sig;
    atomic_store(&running, 0);
}

static int usage(const char *prog)
{
    fprintf(stderr, "usage : %s [--m6 | --listen PORT] [--priority fixe|ia] [--t4-work MS]\n"
                    "          [--a-port PORT] [--a-host IP] [--duration MS]\n"
                    "          [--b-host IP] [--b-port PORT] [--out FICHIER]\n", prog);
    return 2;
}

int main(int argc, char **argv)
{
    int duration_ms = 0;
    const char *out = NULL;
    for (int i = 1; i < argc; i++) {
        const char *opt = argv[i], *val = i + 1 < argc ? argv[i + 1] : NULL;
        if (strcmp(opt, "--m6") == 0) {
            m6 = 1;
            continue;
        }
        if (!val) return usage(argv[0]);
        if (strcmp(opt, "--priority") == 0) {
            if (strcmp(val, "fixe") != 0 && strcmp(val, "ia") != 0) return usage(argv[0]);
            priority = val;
        }
        else if (strcmp(opt, "--t4-work") == 0) t4_work_ms = atoi(val);
        else if (strcmp(opt, "--duration") == 0) duration_ms = atoi(val);
        else if (strcmp(opt, "--b-host") == 0) b_host = val;
        else if (strcmp(opt, "--b-port") == 0) b_port = atoi(val);
        else if (strcmp(opt, "--a-host") == 0) a_host = val;
        else if (strcmp(opt, "--a-port") == 0) a_port = atoi(val);
        else if (strcmp(opt, "--listen") == 0) listen_port = atoi(val);
        else if (strcmp(opt, "--out") == 0) out = val;
        else return usage(argv[0]);
        i++;
    }
    if (m6 && listen_port) return usage(argv[0]);
    q_t4.ai_order = strcmp(priority, "ia") == 0;
    if (listen_port) {
        /* Mode distribué : les événements viennent du nœud A, pas du scénario interne. */
        nevents = 0;
        if (duration_ms <= 0) duration_ms = 15000;
        if (!out) out = "experiments/node_c_sched/m7_reception.json";
    } else if (m6) {
        scenario = m6_story;
        nevents = sizeof m6_story / sizeof m6_story[0];
        if (duration_ms < 1500) duration_ms = 1500;
        if (!out) out = q_t4.ai_order ? "experiments/node_c_sched/m6_ia.json"
                                      : "experiments/node_c_sched/m6_fixe.json";
    } else {
        if (duration_ms < 2500) duration_ms = 2500; /* le scénario dure environ 2,1 s */
        if (!out) out = "experiments/node_c_sched/m3_threads.json";
    }
    signal(SIGINT, stop); /* Ctrl+C arrête proprement et écrit les résultats */
    signal(SIGTERM, stop);
    print_node_b_health();

    t0 = now_ns() + 20 * MS; /* tous les threads démarrent ensemble à t0 */
    pthread_t th[NTASKS], rx;
    th[AL] = start_task(alert_task, &tasks[AL]);
    th[T4] = start_task(t4_decide, &tasks[T4]);
    th[T3] = start_task(t3_predict, &tasks[T3]);
    th[T1] = start_task(t1_flights, &tasks[T1]);
    th[T2] = start_task(t2_queues, &tasks[T2]);
    if (listen_port && pthread_create(&rx, NULL, rx_task, NULL) != 0) {
        perror("pthread_create");
        return 1;
    }
    const char *sched = use_fifo ? "SCHED_FIFO" : "SCHED_OTHER (SCHED_FIFO demande les droits root)";
    if (listen_port)
        printf("Nœud C — mode distribué, écoute du nœud A sur le port %d : %s, durée %d ms "
               "(Ctrl+C pour arrêter)\n", listen_port, sched, duration_ms);
    else
        printf("Nœud C — %s : %s, nœud B attendu sur %s:%d, durée %d ms\n",
               m6 ? "M6 (trois retards simultanés)" : "M3", sched, b_host, b_port, duration_ms);
    printf("File de T4 : ordre %s%s, coût d'une décision %d ms\n", priority,
           q_t4.ai_order ? " (niveau de risque, puis risque, puis arrivée)" : " (ordre d'arrivée)", t4_work_ms);
    if (a_port) printf("Décisions envoyées au nœud A sur %s:%d\n", a_host, a_port);
    putchar('\n');

    int64_t end = t0 + duration_ms * MS;
    while (atomic_load(&running) && now_ns() < end)
        sleep_until(now_ns() + 20 * MS < end ? now_ns() + 20 * MS : end);
    atomic_store(&running, 0);
    pthread_join(th[T1], NULL);
    pthread_join(th[T2], NULL);
    if (listen_port) pthread_join(rx, NULL);
    queue_close(&q_t3);
    queue_close(&q_alert);
    pthread_join(th[T3], NULL);
    pthread_join(th[AL], NULL);
    queue_close(&q_t4);
    pthread_join(th[T4], NULL);

    print_summary();
    if (write_json(out, duration_ms) != 0) {
        perror(out);
        return 1;
    }
    printf("Résultats écrits dans %s\n", out);
    return 0;
}
