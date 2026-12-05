/*
 * Nœud A : ressources partagées de l'aéroport (M4).
 *
 *   Portes G12, G15, G18 : un sémaphore compteur (nombre de portes libres)
 *                          + un mutex qui protège l'état de chaque porte
 *                          (protocole PIP, chapitre 8 : PTHREAD_PRIO_INHERIT).
 *   Bus (5)              : un sémaphore compteur seul (bus identiques).
 *
 * Règle tenue en permanence (invariant) :
 *   valeur du sémaphore des portes == nombre de portes ouvertes et sans vol.
 */
#ifndef RESOURCES_H
#define RESOURCES_H

#define NGATES     3
#define NBUSES     5
#define FLIGHT_LEN 16

typedef struct {
    char name[8];             /* "G12", "G15", "G18" */
    char owner[FLIGHT_LEN];   /* vol qui occupe la porte, "" si libre */
    int  unavailable;         /* 1 = porte fermée (panne, travaux...) */
} gate_t;

/* Codes de retour */
#define RES_OK        0
#define RES_TIMEOUT  -1   /* rien de libre avant la fin du délai */
#define RES_BUSY     -2   /* la porte demandée est déjà prise ou fermée */
#define RES_UNKNOWN  -3   /* nom de porte inconnu */

/* ---- Portes ---- */
void gates_init(void);                         /* G12 occupée par TU701, G15 et G18 libres */
int  gate_reserve_any(const char *flight, int timeout_ms, char *got, int got_len);
int  gate_reserve(const char *flight, const char *gate);   /* porte précise (décision de C) */
int  gate_release(const char *gate);
int  gate_close(const char *gate, char *evicted, int evicted_len); /* rend la porte indisponible */
int  gate_of(const char *flight, char *out, int out_len);  /* porte actuelle d'un vol */
int  gates_free_count(void);                   /* valeur du sémaphore */
void gates_print(void);

/* ---- Bus ---- */
void buses_init(void);
int  bus_take(int timeout_ms);                 /* RES_OK ou RES_TIMEOUT */
void bus_give(void);
int  buses_free_count(void);

#endif
