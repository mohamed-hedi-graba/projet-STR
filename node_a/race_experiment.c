/*
 * Expérience M4 : montrer le bug d'allocation de porte, puis sa correction.
 *
 * Deux threads (TU701 et TU702) demandent une porte AU MÊME INSTANT.
 * G12 est fermée, G15 et G18 sont libres : chaque vol doit avoir sa porte.
 *
 *   SANS      : "tester puis réserver" sans aucune protection -> double allocation possible
 *   MUTEX     : tester + réserver dans une section critique (pthread_mutex)
 *   SEM+MUTEX : le module resources.c (sémaphore compteur + mutex PIP)
 *
 * Chaque mode : N essais (10 000 par défaut), répétés R fois (30 par défaut).
 * On compte les essais où les deux vols ont reçu LA MÊME porte.
 *
 * Usage : ./race_experiment [-n essais] [-r répétitions] [-o fichier.json]
 */
#define _GNU_SOURCE
#include "resources.h"

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum { SANS, MUTEX, SEM_MUTEX, NMODES };
static const char *mode_name[NMODES] = { "SANS", "MUTEX", "SEM+MUTEX" };
static const int delays_us[] = { 0, 1, 10 };    /* fenêtre artificielle entre tester et réserver */
#define NDELAYS 3

/* ---- Portes "naïves" pour les modes SANS et MUTEX ---- */
static volatile int naive_owner[NGATES];        /* 0 = libre, sinon numéro du vol ; G12 fermée */
static pthread_mutex_t naive_lock = PTHREAD_MUTEX_INITIALIZER;

static int mode, delay_us;
static pthread_barrier_t go, done;               /* départ et arrivée de chaque essai */
static volatile int stop;
static int chosen[2];                           /* porte obtenue par chaque thread (-1 = aucune) */

static int64_t mono_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000000LL + t.tv_nsec;
}

/* Attente active de quelques microsecondes : élargit la fenêtre entre test et réservation. */
static void spin_us(int us)
{
    if (us <= 0) return;
    int64_t end = mono_ns() + us * 1000LL;
    while (mono_ns() < end) {}
}

/* Version naïve : premier index libre (G12 = index 0 fermée), puis réservation. */
static int naive_reserve(int me)
{
    for (int i = 1; i < NGATES; i++) {          /* i = 0 : G12, fermée */
        if (naive_owner[i] == 0) {              /* 1. TESTER : la porte est libre ? */
            spin_us(delay_us);                  /*    ... l'autre thread peut passer ici ... */
            naive_owner[i] = me;                /* 2. RÉSERVER : elle est à moi */
            return i;
        }
    }
    return -1;
}

static void *flight_thread(void *arg)
{
    int me = (int)(long)arg;                    /* 1 = TU701, 2 = TU702 */
    const char *flight = me == 1 ? "TU701" : "TU702";
    for (;;) {
        pthread_barrier_wait(&go);              /* les deux threads partent ensemble */
        if (stop) break;
        int g = -1;
        if (mode == SANS) {
            g = naive_reserve(me);
        } else if (mode == MUTEX) {
            pthread_mutex_lock(&naive_lock);    /* tester + réserver = une seule section critique */
            g = naive_reserve(me);
            pthread_mutex_unlock(&naive_lock);
        } else {
            char got[8];
            if (gate_reserve_any(flight, 1000, got, sizeof got) == RES_OK)
                g = strcmp(got, "G15") == 0 ? 1 : strcmp(got, "G18") == 0 ? 2 : 0;
        }
        chosen[me - 1] = g;
        pthread_barrier_wait(&done);
    }
    return NULL;
}

static const char *gate_label(int i) { return i == 1 ? "G15" : i == 2 ? "G18" : "?"; }

/* Un essai : remise à zéro, départ simultané, puis vérification. Renvoie 1 si double allocation. */
static int one_trial(void)
{
    if (mode != SEM_MUTEX) {
        naive_owner[0] = -1; naive_owner[1] = 0; naive_owner[2] = 0;
    }
    pthread_barrier_wait(&go);
    pthread_barrier_wait(&done);
    int dup = chosen[0] >= 0 && chosen[0] == chosen[1];
    if (mode == SEM_MUTEX) {                     /* rendre les portes pour l'essai suivant */
        if (chosen[0] > 0) gate_release(gate_label(chosen[0]));
        if (chosen[1] > 0 && chosen[1] != chosen[0]) gate_release(gate_label(chosen[1]));
    }
    return dup;
}

static int cmp_int(const void *a, const void *b) { return *(const int *)a - *(const int *)b; }

/* Temps passé dans la section critique des portes (blocage B du chapitre 8). */
static void measure_critical_section(FILE *json)
{
    enum { N = 200000 };
    static int ns[N];
    for (int i = 0; i < N; i++) {
        int64_t t = mono_ns();
        gate_reserve("TU799", "G18");            /* lock, tester, réserver, unlock */
        ns[i] = (int)(mono_ns() - t);
        gate_release("G18");
    }
    qsort(ns, N, sizeof ns[0], cmp_int);
    double sum = 0;
    for (int i = 0; i < N; i++) sum += ns[i];
    printf("\nDurée d'une réservation (section critique des portes), %d mesures :\n", N);
    printf("  moyenne %.0f ns   p99 %d ns   max %d ns\n", sum / N, ns[N * 99 / 100], ns[N - 1]);
    fprintf(json, "  \"critical_section_ns\": {\"count\": %d, \"mean\": %.1f, \"p99\": %d, \"max\": %d}\n",
            N, sum / N, ns[N * 99 / 100], ns[N - 1]);
}

int main(int argc, char **argv)
{
    int trials = 10000, reps = 30;
    const char *out = "../experiments/node_a/m4_race.json";
    int opt;
    while ((opt = getopt(argc, argv, "n:r:o:")) != -1) {
        if (opt == 'n') trials = atoi(optarg);
        else if (opt == 'r') reps = atoi(optarg);
        else if (opt == 'o') out = optarg;
        else { fprintf(stderr, "usage : %s [-n essais] [-r répétitions] [-o fichier]\n", argv[0]); return 2; }
    }

    gates_init();
    char evicted[FLIGHT_LEN];
    gate_close("G12", evicted, sizeof evicted);   /* état de l'énoncé : G15 et G18 libres */

    pthread_barrier_init(&go, NULL, 3);           /* 2 vols + le thread principal */
    pthread_barrier_init(&done, NULL, 3);
    pthread_t th[2];
    for (long i = 0; i < 2; i++) pthread_create(&th[i], NULL, flight_thread, (void *)(i + 1));

    FILE *json = fopen(out, "w");
    if (!json) { perror(out); return 1; }
    fprintf(json, "{\n  \"trials_per_run\": %d,\n  \"runs\": %d,\n  \"cpus\": %ld,\n  \"results\": [\n",
            trials, reps, sysconf(_SC_NPROCESSORS_ONLN));

    printf("%d essais x %d répétitions par ligne. Compté : les deux vols ont la MÊME porte.\n\n",
           trials, reps);
    printf("%-10s %-9s %12s %10s %10s %10s\n", "mode", "fenêtre", "total", "moy/run", "min", "max");
    int first = 1;
    for (mode = 0; mode < NMODES; mode++) {
        for (int d = 0; d < NDELAYS; d++) {
            delay_us = delays_us[d];
            if (mode == SEM_MUTEX && d > 0) break;   /* la fenêtre ne concerne que la version naïve */
            long total = 0;
            int mn = trials, mx = 0;
            for (int r = 0; r < reps; r++) {
                int dups = 0;
                for (int t = 0; t < trials; t++) dups += one_trial();
                total += dups;
                if (dups < mn) mn = dups;
                if (dups > mx) mx = dups;
            }
            double mean = (double)total / reps;
            char win[16];
            if (mode == SEM_MUTEX) snprintf(win, sizeof win, "-");
            else snprintf(win, sizeof win, "%d us", delay_us);
            printf("%-10s %-9s %12ld %10.1f %10d %10d   (%.2f %% des essais)\n",
                   mode_name[mode], win, total, mean, mn, mx, 100.0 * mean / trials);
            fprintf(json, "%s    {\"mode\": \"%s\", \"window_us\": %d, \"double_allocations_total\": %ld, "
                          "\"mean_per_run\": %.2f, \"min\": %d, \"max\": %d, \"percent\": %.3f}",
                    first ? "" : ",\n", mode_name[mode], mode == SEM_MUTEX ? 0 : delay_us,
                    total, mean, mn, mx, 100.0 * mean / trials);
            first = 0;
        }
    }
    fprintf(json, "\n  ],\n");

    stop = 1;
    pthread_barrier_wait(&go);
    for (int i = 0; i < 2; i++) pthread_join(th[i], NULL);

    measure_critical_section(json);
    fprintf(json, "}\n");
    fclose(json);
    printf("\nRésultats : %s\n", out);
    return 0;
}
