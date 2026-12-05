/* Bibliothèque commune : messages JSON d'une ligne sur TCP (voir net.h). */
#define _POSIX_C_SOURCE 200809L
#include "net.h"

#include <arpa/inet.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

int64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000000LL + t.tv_nsec;
}

int net_listen(const char *host, int port)
{
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);  /* relance immédiate */
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(port) };
    if (inet_pton(AF_INET, host, &addr.sin_addr) != 1) { close(fd); return -1; }
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr) < 0 || listen(fd, 64) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

int net_connect(const char *host, int port, int timeout_ms)
{
    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_STREAM }, *res;
    char service[8];
    snprintf(service, sizeof service, "%d", port);
    if (getaddrinfo(host, service, &hints, &res) != 0) return -1;   /* "127.0.0.1" ou un nom */

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd >= 0) {
        struct timeval tv = { timeout_ms / 1000, (timeout_ms % 1000) * 1000 };
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
        /* Sans TCP_NODELAY, l'algorithme de Nagle peut retenir un petit message
         * jusqu'à ~40 ms : inacceptable avec des deadlines de 50 à 100 ms. */
        int one = 1;
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        if (connect(fd, res->ai_addr, res->ai_addrlen) < 0) {
            close(fd);
            fd = -1;
        }
    }
    freeaddrinfo(res);
    return fd;
}

int net_send_all(int fd, const char *buf, int len)
{
    while (len > 0) {
        ssize_t n = send(fd, buf, len, MSG_NOSIGNAL);   /* MSG_NOSIGNAL : pas de SIGPIPE */
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        buf += n;
        len -= n;
    }
    return 0;
}

int net_send_once(const char *host, int port, const char *line, int timeout_ms)
{
    int fd = net_connect(host, port, timeout_ms);
    if (fd < 0) return -1;
    int rc = net_send_all(fd, line, (int)strlen(line));
    close(fd);
    return rc;
}

void lr_init(line_reader_t *lr, int fd)
{
    lr->fd = fd;
    lr->len = 0;
}

int lr_read_line(line_reader_t *lr, char *out, int cap)
{
    for (;;) {
        char *nl = memchr(lr->buf, '\n', lr->len);
        if (nl) {                                        /* une ligne complète est là */
            int n = (int)(nl - lr->buf);
            if (n >= cap) return -1;
            memcpy(out, lr->buf, n);
            out[n] = '\0';
            lr->len -= n + 1;                            /* on garde la suite pour la prochaine fois */
            memmove(lr->buf, nl + 1, lr->len);
            return n;
        }
        if (lr->len >= LINE_MAX_BYTES) return -1;        /* ligne trop longue */
        ssize_t r = recv(lr->fd, lr->buf + lr->len, LINE_MAX_BYTES - lr->len, 0);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) return -1;                           /* fermée ou délai dépassé */
        lr->len += (int)r;
    }
}

/* Trouve "key": dans la ligne et renvoie un pointeur sur la valeur. */
static const char *find_value(const char *line, const char *key)
{
    char pattern[80];
    snprintf(pattern, sizeof pattern, "\"%s\":", key);
    const char *p = strstr(line, pattern);
    return p ? p + strlen(pattern) : NULL;
}

int json_str(const char *line, const char *key, char *out, int cap)
{
    const char *v = find_value(line, key);
    if (!v || *v != '"') return -1;                      /* absent, ou null / nombre */
    v++;
    int n = 0;
    while (v[n] && v[n] != '"' && n < cap - 1) n++;
    if (v[n] != '"') return -1;
    memcpy(out, v, n);
    out[n] = '\0';
    return 0;
}

int json_num(const char *line, const char *key, double *out)
{
    const char *v = find_value(line, key);
    if (!v) return -1;
    char *end;
    double d = strtod(v, &end);
    if (end == v) return -1;                             /* pas un nombre (null, texte...) */
    *out = d;
    return 0;
}
