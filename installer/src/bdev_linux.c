/* Linux raw disk backend for the privileged helper (libc only). */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "bdev.h"

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>   /* also BLKGETSIZE64, BLKSSZGET, BLKFLSBUF, BLKRRPART */
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>

struct bdev {
    int fd;
    int test_file;
    uint64_t size;
    uint32_t sector;
};

static int fail(char *err, size_t errlen, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(err, errlen, fmt, ap);
    va_end(ap);
    return -1;
}

static int read_line(const char *path, char *buf, size_t len)
{
    FILE *f = fopen(path, "re");
    if (!f) return -1;
    if (!fgets(buf, (int)len, f)) { fclose(f); return -1; }
    fclose(f);
    buf[strcspn(buf, "\n")] = 0;
    return 0;
}

static int dir_nonempty(const char *path)
{
    DIR *d = opendir(path);
    struct dirent *e;
    int n = 0;
    if (!d) return 0;
    while ((e = readdir(d)))
        if (strcmp(e->d_name, ".") && strcmp(e->d_name, "..")) { n = 1; break; }
    closedir(d);
    return n;
}

#define MAXDEVS 64
typedef struct {
    dev_t dev[MAXDEVS];
    int n;
} devset;

static int devset_has(const devset *s, dev_t d)
{
    for (int i = 0; i < s->n; i++) if (s->dev[i] == d) return 1;
    return 0;
}

static int add_devnum(devset *s, const char *sysdir)
{
    char path[512], line[64];
    unsigned maj, min;
    snprintf(path, sizeof path, "%s/dev", sysdir);
    if (read_line(path, line, sizeof line) != 0 || sscanf(line, "%u:%u", &maj, &min) != 2) return -1;
    if (s->n < MAXDEVS) s->dev[s->n++] = makedev(maj, min);
    return 0;
}

/* Decodes the \040-style escapes of /proc/self/mountinfo in place. */
static void unescape(char *s)
{
    char *o = s;
    while (*s) {
        if (s[0] == '\\' && isdigit((unsigned char)s[1]) && isdigit((unsigned char)s[2]) && isdigit((unsigned char)s[3])) {
            *o++ = (char)((s[1] - '0') * 64 + (s[2] - '0') * 8 + (s[3] - '0'));
            s += 4;
        } else {
            *o++ = *s++;
        }
    }
    *o = 0;
}

static int cmp_len_desc(const void *a, const void *b)
{
    size_t la = strlen(*(char *const *)a), lb = strlen(*(char *const *)b);
    return (la < lb) - (la > lb);
}

/* Unmounts everything mounted from the disk; refuses the running system. */
static int release_mounts(const devset *s, const char *name, char *err, size_t errlen)
{
    char *mps[128];
    int n = 0, rc = 0;
    char line[8192];
    FILE *f = fopen("/proc/self/mountinfo", "re");
    if (!f) return fail(err, errlen, "cannot read /proc/self/mountinfo");
    while (fgets(line, sizeof line, f)) {
        unsigned maj, min;
        char mp[4096];
        /* id parent maj:min root mountpoint ... */
        if (sscanf(line, "%*u %*u %u:%u %*s %4095s", &maj, &min, mp) != 3) continue;
        if (!devset_has(s, makedev(maj, min))) continue;
        unescape(mp);
        if (!strcmp(mp, "/") || !strcmp(mp, "/usr") || !strcmp(mp, "/boot") || !strcmp(mp, "/home") ||
            !strcmp(mp, "/var") || !strcmp(mp, "/boot/efi") || !strcmp(mp, "/efi") ||
            !strncmp(mp, "/run/artix/", 11) || !strncmp(mp, "/run/archiso/", 13)) {
            fclose(f);
            for (int i = 0; i < n; i++) free(mps[i]);
            return fail(err, errlen, "/dev/%s holds the running system (%s); refusing", name, mp);
        }
        if (n < 128) mps[n++] = strdup(mp);
    }
    fclose(f);
    qsort(mps, n, sizeof mps[0], cmp_len_desc);   /* nested mounts first */
    for (int i = 0; i < n; i++) {
        if (rc == 0 && umount2(mps[i], 0) != 0 && errno != EINVAL && errno != ENOENT)
            rc = fail(err, errlen, "cannot unmount %s (%s); close every program using the stick and try again",
                      mps[i], strerror(errno));
        free(mps[i]);
    }
    if (rc == 0 && n) sync();
    return rc;
}

static int check_swaps(const devset *s, const char *name, char *err, size_t errlen)
{
    char line[1024], path[1024];
    struct stat st;
    FILE *f = fopen("/proc/swaps", "re");
    if (!f) return 0;
    while (fgets(line, sizeof line, f)) {
        if (sscanf(line, "%1023s", path) != 1 || path[0] != '/') continue;
        unescape(path);
        if (stat(path, &st) == 0 && S_ISBLK(st.st_mode) && devset_has(s, st.st_rdev)) {
            fclose(f);
            return fail(err, errlen, "a swap area on /dev/%s is active (swapoff %s first)", name, path);
        }
    }
    fclose(f);
    return 0;
}

static char source_file[4096];

void bd_set_source_file(const char *path)
{
    snprintf(source_file, sizeof source_file, "%s", path ? path : "");
}

static int safety_checks(const char *path, const char *name, char *err, size_t errlen)
{
    char sys[512], buf[1024], real[4096];
    struct stat st;
    devset set = { .n = 0 };

    static const char *bad[] = { "loop", "dm-", "sr", "zram", "ram", "md", "nbd", "fd", NULL };
    for (int i = 0; bad[i]; i++)
        if (!strncmp(name, bad[i], strlen(bad[i])))
            return fail(err, errlen, "%s is not a USB disk", path);

    if (stat(path, &st) != 0 || !S_ISBLK(st.st_mode))
        return fail(err, errlen, "%s is not a block device", path);
    snprintf(sys, sizeof sys, "/sys/class/block/%s/partition", name);
    if (access(sys, F_OK) == 0)
        return fail(err, errlen, "%s is a partition; choose the whole stick", path);
    snprintf(sys, sizeof sys, "/sys/block/%s", name);
    if (access(sys, F_OK) != 0)
        return fail(err, errlen, "%s is not a whole disk", path);

    /* Removable media or a USB-attached disk only. */
    int removable = 0, usb = 0;
    snprintf(buf, sizeof buf, "%s/removable", sys);
    char line[64];
    if (read_line(buf, line, sizeof line) == 0 && !strcmp(line, "1")) removable = 1;
    if (realpath(sys, real) && strstr(real, "/usb")) usb = 1;
    if (!removable && !usb)
        return fail(err, errlen, "%s is neither removable nor attached over USB; refusing", path);

    add_devnum(&set, sys);
    if (st.st_rdev != set.dev[0])
        return fail(err, errlen, "%s does not match /sys/block/%s", path, name);

    snprintf(buf, sizeof buf, "%s/holders", sys);
    if (dir_nonempty(buf))
        return fail(err, errlen, "%s is in use by device-mapper/LUKS/LVM; close it first", path);

    DIR *d = opendir(sys);
    if (!d) return fail(err, errlen, "cannot list %s", sys);
    struct dirent *e;
    while ((e = readdir(d))) {
        if (strncmp(e->d_name, name, strlen(name)) != 0) continue;
        char part[800];
        snprintf(part, sizeof part, "%s/%s", sys, e->d_name);
        snprintf(buf, sizeof buf, "%.*s/partition", 900, part);
        if (access(buf, F_OK) != 0) continue;
        add_devnum(&set, part);
        snprintf(buf, sizeof buf, "%.*s/holders", 900, part);
        if (dir_nonempty(buf)) {
            closedir(d);
            return fail(err, errlen, "/dev/%s is in use by device-mapper (an open LUKS volume?); close it first",
                        e->d_name);
        }
    }
    closedir(d);

    if (source_file[0]) {
        struct stat fs;
        if (stat(source_file, &fs) == 0 && devset_has(&set, fs.st_dev))
            return fail(err, errlen, "the ISO file is stored on %s itself; copy it somewhere else first", path);
    }
    if (check_swaps(&set, name, err, errlen) != 0) return -1;
    return release_mounts(&set, name, err, errlen);
}

int bd_open(const char *path, int test_file, bdev **out, char *err, size_t errlen)
{
    struct bdev *d = calloc(1, sizeof *d);
    if (!d) return fail(err, errlen, "out of memory");
    d->test_file = test_file;
    d->sector = 512;

    if (test_file) {
        struct stat st;
        d->fd = open(path, O_RDWR | O_CLOEXEC);
        if (d->fd < 0 || fstat(d->fd, &st) != 0 || !S_ISREG(st.st_mode)) {
            if (d->fd >= 0) close(d->fd);
            free(d);
            return fail(err, errlen, "cannot open test image %s", path);
        }
        d->size = (uint64_t)st.st_size;
        *out = d;
        return 0;
    }

    if (strncmp(path, "/dev/", 5) != 0 || !path[5]) { free(d); return fail(err, errlen, "bad device path"); }
    for (const char *p = path + 5; *p; p++)
        if (!islower((unsigned char)*p) && !isdigit((unsigned char)*p)) {
            free(d);
            return fail(err, errlen, "bad device path %s", path);
        }
    const char *name = path + 5;

    if (safety_checks(path, name, err, errlen) != 0) { free(d); return -1; }

    d->fd = open(path, O_RDWR | O_EXCL | O_DIRECT | O_CLOEXEC);
    if (d->fd < 0) {
        int e = errno;
        free(d);
        if (e == EBUSY) return fail(err, errlen, "%s is busy (still mounted or opened by another program)", path);
        return fail(err, errlen, "cannot open %s: %s", path, strerror(e));
    }
    int ssz = 0;
    if (ioctl(d->fd, BLKGETSIZE64, &d->size) != 0 || ioctl(d->fd, BLKSSZGET, &ssz) != 0 || ssz <= 0) {
        close(d->fd);
        free(d);
        return fail(err, errlen, "cannot query the size of %s", path);
    }
    d->sector = (uint32_t)ssz;
    if (d->size == 0) {
        close(d->fd);
        free(d);
        return fail(err, errlen, "%s has no medium", path);
    }
    *out = d;
    return 0;
}

uint64_t bd_size(bdev *d) { return d->size; }
uint32_t bd_sector_size(bdev *d) { return d->sector; }

int bd_write(bdev *d, const void *buf, size_t len, uint64_t off, char *err, size_t errlen)
{
    const char *p = buf;
    if (off + len > d->size) return fail(err, errlen, "write beyond the end of the stick");
    while (len) {
        ssize_t n = pwrite(d->fd, p, len, (off_t)off);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return fail(err, errlen, "write error at byte %llu: %s", (unsigned long long)off,
                                n < 0 ? strerror(errno) : "short write");
        p += n;
        off += (uint64_t)n;
        len -= (size_t)n;
    }
    return 0;
}

int bd_read(bdev *d, void *buf, size_t len, uint64_t off, char *err, size_t errlen)
{
    char *p = buf;
    if (off + len > d->size) return fail(err, errlen, "read beyond the end of the stick");
    while (len) {
        ssize_t n = pread(d->fd, p, len, (off_t)off);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return fail(err, errlen, "read error at byte %llu: %s", (unsigned long long)off,
                                n < 0 ? strerror(errno) : "unexpected end");
        p += n;
        off += (uint64_t)n;
        len -= (size_t)n;
    }
    return 0;
}

int bd_flush(bdev *d, char *err, size_t errlen)
{
    if (fsync(d->fd) != 0) return fail(err, errlen, "flushing the stick failed: %s", strerror(errno));
    return 0;
}

int bd_drop_cache(bdev *d, char *err, size_t errlen)
{
    if (bd_flush(d, err, errlen) != 0) return -1;
    /* Block devices are opened with O_DIRECT, so reads already bypass the
     * page cache; this also drops anything cached by other openers. */
    if (!d->test_file) (void)ioctl(d->fd, BLKFLSBUF, 0);
    (void)posix_fadvise(d->fd, 0, 0, POSIX_FADV_DONTNEED);
    return 0;
}

void bd_reread_partitions(bdev *d)
{
    if (d->test_file) return;
    for (int i = 0; i < 5; i++) {
        if (ioctl(d->fd, BLKRRPART, 0) == 0) return;
        if (errno != EBUSY) return;
        sleep(1);
    }
}

void bd_close(bdev *d)
{
    if (!d) return;
    fsync(d->fd);
    close(d->fd);
    free(d);
}

void *bd_alloc(size_t len)
{
    void *p = NULL;
    if (posix_memalign(&p, 4096, len) != 0) return NULL;
    return p;
}

void bd_free(void *p) { free(p); }

FILE *fc_fopen_rb(const char *path) { return fopen(path, "rbe"); }

int fc_fseek(FILE *f, uint64_t off) { return fseeko(f, (off_t)off, SEEK_SET); }

int fc_fsize(FILE *f, uint64_t *size)
{
    struct stat st;
    if (fstat(fileno(f), &st) != 0 || !S_ISREG(st.st_mode)) return -1;
    *size = (uint64_t)st.st_size;
    return 0;
}

int fc_random(void *buf, size_t len)
{
    unsigned char *p = buf;
    while (len) {
        ssize_t n = getrandom(p, len, 0);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}
