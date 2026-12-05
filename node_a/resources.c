/*
 * Nœud A : portes et bus protégés par sémaphores et mutex (M4).
 * Voir resources.h pour l'invariant tenu par ce module.
 */
#define _POSIX_C_SOURCE 200809L
#include "resources.h"

#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

/* ------------------------------------------------------------------ */
/* Outils                                                             */
/* ------------------------------------------------------------------ */

/* sem_timedwait attend une date ABSOLUE sur CLOCK_REALTIME :
 * on calcule "maintenant + timeout_ms". */
static struct timespec deadline_after(int timeout_ms)
{
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    t.tv_sec  += timeout_ms / 1000;
    t.tv_nsec += (long)(timeout_ms % 1000) * 1000000L;
    if (t.tv_nsec >= 1000000000L) { t.tv_sec++; t.tv_nsec -= 1000000000L; }
    return t;
}

/* P() avec délai : timeout_ms < 0 = attendre sans limite. */
static int sem_wait_ms(sem_t *s, int timeout_ms)
{
    int r;
    if (timeout_ms < 0) {
        while ((r = sem_wait(s)) == -1 && errno == EINTR) {}
    } else {
        struct timespec dl = deadline_after(timeout_ms);
        while ((r = sem_timedwait(s, &dl)) == -1 && errno == EINTR) {}
    }
    return r == 0 ? RES_OK : RES_TIMEOUT;
}

/* ------------------------------------------------------------------ */
/* Portes                                                             */
/* ------------------------------------------------------------------ */

static gate_t gates[NGATES];
static sem_t free_gates;                                    /* nb de portes libres */
static pthread_mutex_t gates_lock;   /* état des portes, avec héritage de priorité (PIP) */

static int is_free(const gate_t *g) { return !g->unavailable && g->owner[0] == '\0'; }

/* À appeler avec gates_lock tenu. */
static gate_t *find_gate(const char *name)
{
    for (int i = 0; i < NGATES; i++)
        if (strcmp(gates[i].name, name) == 0) return &gates[i];
    return NULL;
}

void gates_init(void)
{
    const char *names[NGATES] = { "G12", "G15", "G18" };
    int nfree = 0;

    /* Chapitre 8 : le thread qui tient le verrou hérite de la priorité du plus
     * prioritaire de ceux qui l'attendent (PIP). Évite l'inversion de priorité
     * quand les threads tournent en SCHED_FIFO ; sans effet sinon. */
    pthread_mutexattr_t attr;
    pthread_mutexattr_init(&attr);
    pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT);
    pthread_mutex_init(&gates_lock, &attr);
    pthread_mutexattr_destroy(&attr);

    pthread_mutex_lock(&gates_lock);
    for (int i = 0; i < NGATES; i++) {
        snprintf(gates[i].name, sizeof gates[i].name, "%s", names[i]);
        gates[i].owner[0] = '\0';
        gates[i].unavailable = 0;
    }
    /* Scénario de référence : TU701 est attendu à G12. */
    snprintf(gates[0].owner, sizeof gates[0].owner, "TU701");
    for (int i = 0; i < NGATES; i++) nfree += is_free(&gates[i]);
    sem_init(&free_gates, 0, nfree);   /* 0 = partagé entre threads du même processus */
    pthread_mutex_unlock(&gates_lock);
}

/*
 * N'importe quelle porte libre (expérience M4, demandes locales).
 *   1. P(free_gates)   : attend qu'une porte existe, SANS tenir le mutex ;
 *   2. lock            : un seul thread choisit à la fois ;
 *   3. choisir + marquer la porte ; unlock.
 * Si la porte « promise » a été fermée ou prise par gate_reserve() entre 1 et 2,
 * on ne trouve rien : on relâche le mutex et on recommence l'attente.
 */
int gate_reserve_any(const char *flight, int timeout_ms, char *got, int got_len)
{
    for (;;) {
        if (sem_wait_ms(&free_gates, timeout_ms) != RES_OK) return RES_TIMEOUT;

        pthread_mutex_lock(&gates_lock);
        for (int i = 0; i < NGATES; i++) {
            if (is_free(&gates[i])) {
                snprintf(gates[i].owner, sizeof gates[i].owner, "%s", flight);
                if (got) snprintf(got, got_len, "%s", gates[i].name);
                pthread_mutex_unlock(&gates_lock);
                return RES_OK;
            }
        }
        pthread_mutex_unlock(&gates_lock);   /* place volée entre-temps : on réessaie */
    }
}

/*
 * Porte précise, choisie par le nœud C (DECISION / REASSIGN). Ne bloque jamais.
 * On retire un jeton du sémaphore avec sem_trywait. S'il n'y en a plus, un
 * gate_reserve_any() est en route vers cette porte : il ne la trouvera pas et
 * se remettra en attente (voir la boucle ci-dessus). L'invariant reste vrai.
 */
int gate_reserve(const char *flight, const char *name)
{
    pthread_mutex_lock(&gates_lock);
    gate_t *g = find_gate(name);
    if (!g) { pthread_mutex_unlock(&gates_lock); return RES_UNKNOWN; }
    if (strcmp(g->owner, flight) == 0) { pthread_mutex_unlock(&gates_lock); return RES_OK; }
    if (!is_free(g)) { pthread_mutex_unlock(&gates_lock); return RES_BUSY; }
    (void)sem_trywait(&free_gates);
    snprintf(g->owner, sizeof g->owner, "%s", flight);
    pthread_mutex_unlock(&gates_lock);
    return RES_OK;
}

int gate_release(const char *name)
{
    pthread_mutex_lock(&gates_lock);
    gate_t *g = find_gate(name);
    if (!g) { pthread_mutex_unlock(&gates_lock); return RES_UNKNOWN; }
    if (g->owner[0] != '\0') {
        g->owner[0] = '\0';
        if (!g->unavailable) sem_post(&free_gates);   /* V() : une porte de plus */
    }
    pthread_mutex_unlock(&gates_lock);
    return RES_OK;
}

/* Ferme une porte. Si un vol l'occupait, son nom est copié dans evicted. */
int gate_close(const char *name, char *evicted, int evicted_len)
{
    if (evicted && evicted_len > 0) evicted[0] = '\0';
    pthread_mutex_lock(&gates_lock);
    gate_t *g = find_gate(name);
    if (!g) { pthread_mutex_unlock(&gates_lock); return RES_UNKNOWN; }
    if (!g->unavailable) {
        if (is_free(g)) (void)sem_trywait(&free_gates);   /* même raisonnement que gate_reserve */
        if (evicted && g->owner[0]) snprintf(evicted, evicted_len, "%s", g->owner);
        g->owner[0] = '\0';
        g->unavailable = 1;
    }
    pthread_mutex_unlock(&gates_lock);
    return RES_OK;
}

int gate_of(const char *flight, char *out, int out_len)
{
    int found = 0;
    pthread_mutex_lock(&gates_lock);
    for (int i = 0; i < NGATES && !found; i++)
        if (strcmp(gates[i].owner, flight) == 0) {
            snprintf(out, out_len, "%s", gates[i].name);
            found = 1;
        }
    pthread_mutex_unlock(&gates_lock);
    return found ? RES_OK : RES_UNKNOWN;
}

int gates_free_count(void)
{
    int v;
    sem_getvalue(&free_gates, &v);
    return v;
}

void gates_print(void)
{
    pthread_mutex_lock(&gates_lock);
    printf("  portes :");
    for (int i = 0; i < NGATES; i++)
        printf("  %s=%s", gates[i].name,
               gates[i].unavailable ? "FERMÉE" : gates[i].owner[0] ? gates[i].owner : "libre");
    pthread_mutex_unlock(&gates_lock);
    printf("   (sémaphore = %d)\n", gates_free_count());
}

/* ------------------------------------------------------------------ */
/* Bus : 5 bus identiques, un sémaphore compteur suffit               */
/* ------------------------------------------------------------------ */

static sem_t free_buses;

void buses_init(void)        { sem_init(&free_buses, 0, NBUSES); }
int  bus_take(int timeout_ms) { return sem_wait_ms(&free_buses, timeout_ms); }
void bus_give(void)          { sem_post(&free_buses); }

int buses_free_count(void)
{
    int v;
    sem_getvalue(&free_buses, &v);
    return v;
}
