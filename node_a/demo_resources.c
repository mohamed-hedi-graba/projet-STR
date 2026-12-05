/*
 * Démonstration M4 : portes et bus partagés entre plusieurs threads.
 *
 *   Scène 1 : G12 ferme, TU701 et TU702 demandent une porte AU MÊME INSTANT.
 *             Ils doivent obtenir deux portes différentes (G15 et G18).
 *   Scène 2 : TU703 demande une porte alors qu'il n'y en a plus : il attend
 *             (attente passive) jusqu'à ce que TU702 libère la sienne.
 *   Scène 3 : 8 groupes de passagers pour 5 bus : 3 groupes attendent.
 */
#define _POSIX_C_SOURCE 200809L
#include "resources.h"

#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

static struct timespec t0;
static int failures;

static double now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (t.tv_sec - t0.tv_sec) * 1e3 + (t.tv_nsec - t0.tv_nsec) / 1e6;
}

static void sleep_ms(int ms)
{
    struct timespec d = { ms / 1000, (long)(ms % 1000) * 1000000L };
    nanosleep(&d, NULL);
}

static void check(int ok, const char *what)
{
    printf("  [%s] %s\n", ok ? "OK" : "ÉCHEC", what);
    if (!ok) failures++;
}

/* ---------------- Scène 1 : deux demandes simultanées ---------------- */

static pthread_barrier_t start_line;   /* fait partir les threads ensemble */

typedef struct { const char *flight; char got[8]; int rc; } request_t;

static void *ask_gate(void *arg)
{
    request_t *r = arg;
    pthread_barrier_wait(&start_line);
    r->rc = gate_reserve_any(r->flight, 500, r->got, sizeof r->got);
    printf("  %7.2f ms  %s -> %s\n", now_ms(), r->flight, r->rc == RES_OK ? r->got : "aucune porte");
    return NULL;
}

/* ---------------- Scène 2 : attente d'une porte ---------------- */

static void *release_later(void *arg)
{
    const char *gate = arg;
    sleep_ms(200);
    printf("  %7.2f ms  TU702 quitte %s (V sur le sémaphore)\n", now_ms(), gate);
    gate_release(gate);
    return NULL;
}

/* ---------------- Scène 3 : 5 bus pour 8 groupes ---------------- */

static atomic_int buses_in_use, max_in_use;

static void *passenger_group(void *arg)
{
    int id = (int)(long)arg;
    double asked = now_ms();
    bus_take(-1);
    int n = atomic_fetch_add(&buses_in_use, 1) + 1;
    for (int m = atomic_load(&max_in_use); n > m && !atomic_compare_exchange_weak(&max_in_use, &m, n);) {}
    printf("  %7.2f ms  groupe %d monte dans un bus (attendu %.0f ms, %d bus en route)\n",
           now_ms(), id, now_ms() - asked, n);
    sleep_ms(150);                     /* trajet porte -> avion */
    atomic_fetch_sub(&buses_in_use, 1);
    bus_give();
    return NULL;
}

int main(void)
{
    clock_gettime(CLOCK_MONOTONIC, &t0);
    gates_init();
    buses_init();

    printf("\n=== Scène 1 : G12 ferme, TU701 et TU702 demandent une porte en même temps ===\n");
    gates_print();
    char evicted[FLIGHT_LEN];
    gate_close("G12", evicted, sizeof evicted);
    printf("  %7.2f ms  G12 fermée, vol à replacer : %s\n", now_ms(), evicted);
    gates_print();

    request_t r1 = { "TU701", "", 0 }, r2 = { "TU702", "", 0 };
    pthread_t th1, th2;
    pthread_barrier_init(&start_line, NULL, 2);
    pthread_create(&th1, NULL, ask_gate, &r1);
    pthread_create(&th2, NULL, ask_gate, &r2);
    pthread_join(th1, NULL);
    pthread_join(th2, NULL);
    pthread_barrier_destroy(&start_line);
    gates_print();
    check(r1.rc == RES_OK && r2.rc == RES_OK, "les deux vols ont une porte");
    check(strcmp(r1.got, r2.got) != 0, "les deux portes sont différentes");
    check(gates_free_count() == 0, "sémaphore à 0 : plus aucune porte libre");

    printf("\n=== Scène 2 : TU703 demande une porte, il n'y en a plus ===\n");
    char got[8];
    double before = now_ms();
    int rc = gate_reserve_any("TU703", 100, got, sizeof got);
    printf("  %7.2f ms  TU703, délai de 100 ms : %s\n", now_ms(),
           rc == RES_TIMEOUT ? "aucune porte (TIMEOUT)" : got);
    check(rc == RES_TIMEOUT, "sans porte libre, la demande expire après son délai");

    pthread_t rel;
    pthread_create(&rel, NULL, release_later, (void *)r2.got);
    before = now_ms();
    printf("  %7.2f ms  TU703 redemande et se bloque (P sur le sémaphore)...\n", now_ms());
    rc = gate_reserve_any("TU703", 1000, got, sizeof got);
    printf("  %7.2f ms  TU703 -> %s après %.0f ms d'attente\n", now_ms(), got, now_ms() - before);
    pthread_join(rel, NULL);
    gates_print();
    check(rc == RES_OK && strcmp(got, r2.got) == 0, "TU703 récupère la porte libérée par TU702");

    printf("\n=== Scène 3 : 8 groupes de passagers, 5 bus ===\n");
    pthread_t groups[8];
    for (long i = 0; i < 8; i++) pthread_create(&groups[i], NULL, passenger_group, (void *)(i + 1));
    for (int i = 0; i < 8; i++) pthread_join(groups[i], NULL);
    printf("  bus en route en même temps, au maximum : %d\n", atomic_load(&max_in_use));
    check(atomic_load(&max_in_use) <= NBUSES, "jamais plus de 5 bus utilisés");
    check(buses_free_count() == NBUSES, "les 5 bus sont revenus");

    printf("\n%s\n", failures ? "CERTAINES VÉRIFICATIONS ONT ÉCHOUÉ" : "Toutes les vérifications passent.");
    return failures != 0;
}
