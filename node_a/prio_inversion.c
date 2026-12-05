/*
 * Expérience chapitre 8 : inversion de priorité sur le verrou des portes.
 *
 * Trois threads SCHED_FIFO sur UN SEUL processeur (CPU 0) :
 *   BAS   (prio 10) : prend le verrou à t = 0 et travaille 20 ms avec (section critique)
 *   HAUT  (prio 30) : se réveille à t = 5 ms et veut le verrou      -> on mesure son attente
 *   MOYEN (prio 20) : se réveille à t = 10 ms, calcule 60 ms, n'utilise PAS le verrou
 *
 * Protocoles du verrou comparés :
 *   AUCUN   : mutex normal                     -> HAUT attend BAS + MOYEN (inversion)
 *   PIP     : PTHREAD_PRIO_INHERIT (héritage)  -> HAUT attend seulement la fin de BAS
 *   PCP     : PTHREAD_PRIO_PROTECT, plafond 30 (PCP immédiat)
 *
 * Nécessite les droits root (SCHED_FIFO) : sudo ./prio_inversion
 */
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define MS 1000000LL
enum { PRIO_LOW = 10, PRIO_MED = 20, PRIO_HIGH = 30 };
enum { LOW_WORK_MS = 20, MED_WORK_MS = 60, HIGH_AT_MS = 5, MED_AT_MS = 10 };
#define REPS 10

static pthread_mutex_t lock;
static struct timespec t0;          /* date de départ commune */
static long long high_wait_ns;      /* attente de HAUT pour obtenir le verrou */

static long long ts_ns(struct timespec t) { return t.tv_sec * 1000000000LL + t.tv_nsec; }

static struct timespec at(int ms)   /* t0 + ms, pour clock_nanosleep(TIMER_ABSTIME) */
{
    long long ns = ts_ns(t0) + ms * MS;
    return (struct timespec){ ns / 1000000000LL, ns % 1000000000LL };
}

/* Consomme ms millisecondes de CPU propres au thread (le temps préempté ne compte pas). */
static void cpu_work(int ms)
{
    struct timespec s, n;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &s);
    do clock_gettime(CLOCK_THREAD_CPUTIME_ID, &n); while (ts_ns(n) - ts_ns(s) < ms * MS);
}

static void *low(void *arg)
{
    (void)arg;
    pthread_mutex_lock(&lock);       /* BAS tient le verrou des portes... */
    cpu_work(LOW_WORK_MS);
    pthread_mutex_unlock(&lock);
    return NULL;
}

static void *medium(void *arg)
{
    (void)arg;
    struct timespec w = at(MED_AT_MS);
    clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &w, NULL);
    cpu_work(MED_WORK_MS);           /* ...MOYEN calcule sans jamais toucher au verrou */
    return NULL;
}

static void *high(void *arg)
{
    (void)arg;
    struct timespec w = at(HIGH_AT_MS), b;
    clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &w, NULL);
    pthread_mutex_lock(&lock);       /* ...HAUT (le plus urgent) veut le verrou */
    clock_gettime(CLOCK_MONOTONIC, &b);
    /* Mesuré depuis le réveil PRÉVU (t = 5 ms) : avec PCP, HAUT ne peut même pas
     * démarrer tant que BAS est au plafond ; ce retard fait partie de son attente. */
    high_wait_ns = ts_ns(b) - ts_ns(w);
    pthread_mutex_unlock(&lock);
    return NULL;
}

static int start(pthread_t *th, void *(*fn)(void *), int prio)
{
    pthread_attr_t attr;
    struct sched_param sp = { .sched_priority = prio };
    cpu_set_t cpu;
    CPU_ZERO(&cpu);
    CPU_SET(0, &cpu);                /* tout sur le CPU 0 : un seul processeur, comme au cours */
    pthread_attr_init(&attr);
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&attr, SCHED_FIFO);
    pthread_attr_setschedparam(&attr, &sp);
    pthread_attr_setaffinity_np(&attr, sizeof cpu, &cpu);
    int err = pthread_create(th, &attr, fn, NULL);
    pthread_attr_destroy(&attr);
    return err;
}

static double run(int protocol, double *max_ms)
{
    double sum = 0;
    *max_ms = 0;
    for (int r = 0; r < REPS; r++) {
        pthread_mutexattr_t ma;
        pthread_mutexattr_init(&ma);
        pthread_mutexattr_setprotocol(&ma, protocol);
        if (protocol == PTHREAD_PRIO_PROTECT) pthread_mutexattr_setprioceiling(&ma, PRIO_HIGH);
        pthread_mutex_init(&lock, &ma);
        pthread_mutexattr_destroy(&ma);

        pthread_t l, m, h;
        clock_gettime(CLOCK_MONOTONIC, &t0);
        int err = start(&l, low, PRIO_LOW);
        if (err == 0) err = start(&h, high, PRIO_HIGH);
        if (err == 0) err = start(&m, medium, PRIO_MED);
        if (err) {
            fprintf(stderr, "SCHED_FIFO refusé (%s) : lancer avec sudo ./prio_inversion\n", strerror(err));
            exit(1);
        }
        pthread_join(l, NULL);
        pthread_join(h, NULL);
        pthread_join(m, NULL);
        pthread_mutex_destroy(&lock);

        double ms = high_wait_ns / 1e6;
        sum += ms;
        if (ms > *max_ms) *max_ms = ms;
        usleep(20000);
    }
    return sum / REPS;
}

int main(int argc, char **argv)
{
    const char *out = argc > 1 ? argv[1] : "../experiments/node_a/m4_priority_inversion.json";

    /* Le thread principal passe au-dessus des trois autres pour lancer chaque essai proprement. */
    struct sched_param sp = { .sched_priority = PRIO_HIGH + 10 };
    if (pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp) != 0) {
        fprintf(stderr, "SCHED_FIFO refusé : lancer avec sudo ./prio_inversion\n");
        return 1;
    }

    struct { const char *name; int proto; double mean, max; } p[] = {
        { "AUCUN", PTHREAD_PRIO_NONE, 0, 0 },
        { "PIP",   PTHREAD_PRIO_INHERIT, 0, 0 },
        { "PCP",   PTHREAD_PRIO_PROTECT, 0, 0 },
    };
    printf("BAS tient le verrou %d ms ; HAUT le demande à t=%d ms ; MOYEN calcule %d ms à t=%d ms.\n",
           LOW_WORK_MS, HIGH_AT_MS, MED_WORK_MS, MED_AT_MS);
    printf("Attente attendue pour HAUT : ~%d ms sans protocole, ~%d ms avec PIP ou PCP.\n\n",
           LOW_WORK_MS - HIGH_AT_MS + MED_WORK_MS, LOW_WORK_MS - HIGH_AT_MS);
    printf("%-6s %18s %14s\n", "verrou", "attente moy (ms)", "max (ms)");

    FILE *json = fopen(out, "w");
    if (json) fprintf(json, "{\n  \"low_work_ms\": %d, \"medium_work_ms\": %d, \"high_at_ms\": %d, "
                            "\"medium_at_ms\": %d, \"reps\": %d,\n  \"high_wait_ms\": [\n",
                      LOW_WORK_MS, MED_WORK_MS, HIGH_AT_MS, MED_AT_MS, REPS);
    for (int i = 0; i < 3; i++) {
        p[i].mean = run(p[i].proto, &p[i].max);
        printf("%-6s %18.2f %14.2f\n", p[i].name, p[i].mean, p[i].max);
        if (json) fprintf(json, "    {\"protocol\": \"%s\", \"mean\": %.3f, \"max\": %.3f}%s\n",
                          p[i].name, p[i].mean, p[i].max, i < 2 ? "," : "");
    }
    if (json) { fprintf(json, "  ]\n}\n"); fclose(json); printf("\nRésultats : %s\n", out); }
    return 0;
}
