/*
 * Bibliothèque commune : messages JSON d'une ligne sur TCP (M7).
 *
 * Contrat (voir README) : un objet JSON UTF-8 par ligne, terminé par '\n',
 * 8192 octets au plus, avec id, type, origin, timestamp_ns et payload.
 */
#ifndef NET_H
#define NET_H

#include <stdint.h>

#define LINE_MAX_BYTES 8192

/* Horloge monotone en nanosecondes. Sur une même machine, elle est commune à
 * tous les processus : on peut soustraire les dates de A, B et C. */
int64_t now_ns(void);

/* Serveur : écoute sur host:port ("127.0.0.1" = cette machine seulement,
 * "0.0.0.0" = toutes les interfaces). Renvoie le descripteur ou -1. */
int net_listen(const char *host, int port);

/* Client : connexion avec TCP_NODELAY et délais d'envoi/réception. -1 si échec. */
int net_connect(const char *host, int port, int timeout_ms);

/* Envoie tout le tampon (gère les envois partiels). 0 si tout est parti. */
int net_send_all(int fd, const char *buf, int len);

/* Ouvre, envoie une ligne, referme : style "une ligne par connexion" du nœud C. */
int net_send_once(const char *host, int port, const char *line, int timeout_ms);

/* Lecture ligne par ligne d'un flux TCP. TCP ne garde pas les frontières des
 * messages : on accumule les octets et on découpe sur '\n'. */
typedef struct {
    int  fd;
    int  len;                     /* octets en attente dans buf */
    char buf[LINE_MAX_BYTES + 1];
} line_reader_t;

void lr_init(line_reader_t *lr, int fd);
/* Copie la prochaine ligne (sans '\n') dans out. Renvoie sa longueur, ou -1
 * (connexion fermée, délai dépassé ou ligne trop longue). */
int  lr_read_line(line_reader_t *lr, char *out, int cap);

/* Lecture des champs d'un message compact ("cle":valeur). Les nœuds A, B et C
 * produisent un JSON sans espaces : une recherche de texte suffit.
 * Renvoient 0 si le champ est trouvé. */
int json_str(const char *line, const char *key, char *out, int cap);
int json_num(const char *line, const char *key, double *out);

#endif
