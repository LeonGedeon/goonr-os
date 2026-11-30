/* goonr-flash-helper: the privileged half of the Linux installer.
 *
 * The GTK front end runs unprivileged and starts this static binary through
 * pkexec (or sudo -A).  Protocol, all line based:
 *
 *   helper -> GUI   READY            started (elevation worked)
 *   GUI -> helper   key=value ...    iso, device, expect_size, persist,
 *                                    autologin, user, hash, id[, test_file]
 *   GUI -> helper   go
 *   helper -> GUI   P <stage> <done> <total>
 *                   M <message>
 *                   ERR <message> | OK
 *   GUI -> helper   cancel           (or closing stdin) aborts between chunks
 *
 * The password never reaches this process: the GUI sends only its SHA-512
 * crypt hash.  test_file (writing a regular image file) is refused when
 * running as root, so the privileged helper only ever writes real USB disks.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "bdev.h"
#include "flashcore.h"

#include <errno.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int cancelled;

static void out(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void out(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
    fflush(stdout);
}

static void sanitize(char *s)
{
    for (; *s; s++) if (*s == '\n' || *s == '\r') *s = ' ';
}

static void on_progress(void *ud, int stage, uint64_t done, uint64_t total, const char *msg)
{
    (void)ud;
    if (msg) {
        char m[512];
        snprintf(m, sizeof m, "%s", msg);
        sanitize(m);
        out("M %s", m);
    }
    out("P %d %llu %llu", stage, (unsigned long long)done, (unsigned long long)total);
}

/* Non-blocking look at stdin: only an explicit "cancel" line aborts.  EOF
 * just stops the polling (if the GUI died, the next progress line raises
 * SIGPIPE anyway, and a stick without a finished MBR is the same state a
 * cancel leaves behind). */
static int stdin_closed;

static int on_cancel(void *ud)
{
    (void)ud;
    struct pollfd pfd = { .fd = 0, .events = POLLIN };
    while (!cancelled && !stdin_closed && poll(&pfd, 1, 0) > 0) {
        char line[64];
        if (!fgets(line, sizeof line, stdin)) { stdin_closed = 1; break; }
        if (!strncmp(line, "cancel", 6)) cancelled = 1;
    }
    return cancelled;
}

static int set_field(fc_params *p, const char *key, const char *val)
{
#define COPY(dst) do { if (strlen(val) >= sizeof(dst)) return -1; strcpy(dst, val); } while (0)
    if (!strcmp(key, "iso")) COPY(p->iso_path);
    else if (!strcmp(key, "device")) COPY(p->device);
    else if (!strcmp(key, "user")) COPY(p->user);
    else if (!strcmp(key, "hash")) COPY(p->hash);
    else if (!strcmp(key, "id")) COPY(p->id);
    else if (!strcmp(key, "expect_size")) {
        char *end;
        errno = 0;
        unsigned long long v = strtoull(val, &end, 10);
        if (errno || *end || end == val) return -1;
        p->expect_size = v;
    } else if (!strcmp(key, "persist")) p->persist = !strcmp(val, "1");
    else if (!strcmp(key, "autologin")) p->autologin = !strcmp(val, "1");
    else if (!strcmp(key, "test_file")) p->test_file = !strcmp(val, "1");
    else return -1;
    return 0;
#undef COPY
}

int main(void)
{
    fc_params p;
    char line[8192], err[1024] = "";
    int go = 0;

    memset(&p, 0, sizeof p);
    setvbuf(stdout, NULL, _IOLBF, 0);
    out("READY");

    while (fgets(line, sizeof line, stdin)) {
        size_t n = strcspn(line, "\n");
        if (line[n] != '\n') { out("ERR request line too long"); return 2; }
        line[n] = 0;
        if (!strcmp(line, "go")) { go = 1; break; }
        char *eq = strchr(line, '=');
        if (!eq) { out("ERR malformed request"); return 2; }
        *eq = 0;
        if (set_field(&p, line, eq + 1) != 0) { out("ERR bad request field '%s'", line); return 2; }
    }
    if (!go) { out("ERR no request received"); return 2; }
    if (p.test_file && geteuid() == 0) { out("ERR test images are not allowed as root"); return 2; }
    if (!p.iso_path[0] || !p.device[0]) { out("ERR missing iso or device"); return 2; }

    bd_set_source_file(p.iso_path);
    if (fc_flash(&p, on_progress, on_cancel, NULL, err, sizeof err) != 0) {
        sanitize(err);
        out("ERR %s", err);
        return 1;
    }
    out("OK");
    return 0;
}
