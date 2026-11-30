/* GoonR OS installer - flashing core.  See flashcore.h. */
#include "flashcore.h"
#include "bdev.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#define MBR_TABLE   446
#define MBR_ENTRY   16
#define ISO_PVD     32768u
#define VERIFY_TAIL (16u * FC_MIB)   /* blank persistence head that is read back */

static int fail(char *err, size_t errlen, const char *fmt, ...)
{
    va_list ap;
    if (err && errlen) {
        va_start(ap, fmt);
        vsnprintf(err, errlen, fmt, ap);
        va_end(ap);
    }
    return -1;
}

static uint32_t le32(const unsigned char *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put_le32(unsigned char *p, uint32_t v)
{
    p[0] = (unsigned char)v;
    p[1] = (unsigned char)(v >> 8);
    p[2] = (unsigned char)(v >> 16);
    p[3] = (unsigned char)(v >> 24);
}

static int entry_is_zero(const unsigned char *e)
{
    for (int i = 0; i < MBR_ENTRY; i++)
        if (e[i]) return 0;
    return 1;
}

/* Reads exactly len bytes at off. */
static int read_at(FILE *f, uint64_t off, void *buf, size_t len)
{
    if (fc_fseek(f, off) != 0) return -1;
    return fread(buf, 1, len, f) == len ? 0 : -1;
}

/* Parses the ISO header block (first 64 KiB).  Fills iso_end_lba. */
static int parse_iso_header(const unsigned char *h, uint64_t iso_bytes, uint32_t *iso_end_lba,
                            char *label, size_t label_len, char *err, size_t errlen)
{
    if (h[510] != 0x55 || h[511] != 0xaa)
        return fail(err, errlen, "this ISO has no MBR boot record (not a hybrid USB image)");

    uint64_t end = 0;
    int used = 0;
    for (int i = 0; i < 4; i++) {
        const unsigned char *e = h + MBR_TABLE + i * MBR_ENTRY;
        if (entry_is_zero(e)) continue;
        if (i >= 2)
            return fail(err, errlen, "MBR partition %d of the ISO is in use; this installer needs slots 3 and 4 free", i + 1);
        uint64_t s = le32(e + 8), n = le32(e + 12);
        if (n == 0) continue;
        used++;
        if (s + n > end) end = s + n;
    }
    if (!used)
        return fail(err, errlen, "the ISO's MBR has no partitions");
    if (end * FC_SECTOR > iso_bytes)
        return fail(err, errlen, "the ISO's partitions end beyond the file (truncated download?)");
    *iso_end_lba = (uint32_t)end;

    const unsigned char *pvd = h + ISO_PVD;
    if (pvd[0] != 1 || memcmp(pvd + 1, "CD001", 5) != 0)
        return fail(err, errlen, "not an ISO 9660 image");
    char vol[33];
    memcpy(vol, pvd + 40, 32);
    vol[32] = 0;
    for (int i = 31; i >= 0 && (vol[i] == ' ' || vol[i] == 0); i--) vol[i] = 0;
    if (strncmp(vol, "GOONROS", 7) != 0)
        return fail(err, errlen, "this is not a GoonR OS ISO (volume label \"%s\")", vol);
    if (label && label_len) snprintf(label, label_len, "%s", vol);
    return 0;
}

int fc_check_iso(const char *path, uint64_t *iso_bytes, char *label, size_t label_len,
                 char *err, size_t errlen)
{
    static unsigned char h[64 * 1024];
    uint32_t end_lba;
    uint64_t size;
    FILE *f = fc_fopen_rb(path);
    if (!f) return fail(err, errlen, "cannot open the ISO file");
    if (fc_fsize(f, &size) != 0) { fclose(f); return fail(err, errlen, "cannot read the ISO size"); }
    if (size < 64ull * FC_MIB || size % 2048) {
        fclose(f);
        return fail(err, errlen, "the ISO size (%llu bytes) is not a valid image size", (unsigned long long)size);
    }
    if (read_at(f, 0, h, sizeof h) != 0) { fclose(f); return fail(err, errlen, "cannot read the ISO header"); }
    fclose(f);
    if (parse_iso_header(h, size, &end_lba, label, label_len, err, errlen) != 0) return -1;
    if (iso_bytes) *iso_bytes = size;
    return 0;
}

static uint64_t align_up_mib_lba(uint64_t lba)
{
    return (lba + FC_CFG_SECTORS - 1) / FC_CFG_SECTORS * FC_CFG_SECTORS;
}

int fc_plan(uint64_t iso_bytes, uint32_t iso_end_lba, uint64_t dev_bytes, int persist,
            fc_layout *l, char *err, size_t errlen)
{
    memset(l, 0, sizeof *l);
    uint64_t iso_lba = iso_bytes / FC_SECTOR;
    uint64_t used = iso_lba > iso_end_lba ? iso_lba : iso_end_lba;
    /* Same rule as flash-usb.sh: first free MiB after the ISO image. */
    uint64_t start = align_up_mib_lba(used);
    uint64_t disk_lba = dev_bytes / FC_SECTOR;
    if (disk_lba > 0xffffffffull) disk_lba = 0xffffffffull;     /* MBR limit (2 TiB) */
    uint64_t end = disk_lba / FC_CFG_SECTORS * FC_CFG_SECTORS;  /* last whole MiB */
    uint64_t need = fc_min_disk_bytes(iso_bytes, persist);

    l->iso_bytes = iso_bytes;
    l->dev_bytes = dev_bytes;
    l->iso_end_lba = iso_end_lba;
    if (persist) {
        if (end < FC_CFG_SECTORS || end - FC_CFG_SECTORS <= start ||
            (end - FC_CFG_SECTORS - start) * FC_SECTOR < FC_MIN_PERSIST_BYTES)
            return fail(err, errlen, "the stick is too small: it needs at least %llu MiB for the ISO plus persistence",
                        (unsigned long long)(need / FC_MIB));
        l->cfg_start = (uint32_t)(end - FC_CFG_SECTORS);
        l->persist_start = (uint32_t)start;
        l->persist_sectors = (uint32_t)(l->cfg_start - start);
        l->persist_part = 3;
        l->cfg_part = 4;
    } else {
        if (start + FC_CFG_SECTORS > end)
            return fail(err, errlen, "the stick is too small: it needs at least %llu MiB",
                        (unsigned long long)(need / FC_MIB));
        l->cfg_start = (uint32_t)start;
        l->persist_part = 3;   /* unused, keeps the config line valid */
        l->cfg_part = 3;
    }
    return 0;
}

uint64_t fc_min_disk_bytes(uint64_t iso_bytes, int persist)
{
    uint64_t start = align_up_mib_lba((iso_bytes + FC_SECTOR - 1) / FC_SECTOR) * FC_SECTOR;
    return start + (persist ? FC_MIN_PERSIST_BYTES : 0) + FC_MIB;
}

int fc_valid_user(const char *u)
{
    size_t n = strlen(u);
    if (n < 1 || n > 32) return 0;
    if (!((u[0] >= 'a' && u[0] <= 'z') || u[0] == '_')) return 0;
    for (size_t i = 1; i < n; i++) {
        char c = u[i];
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) return 0;
    }
    return 1;
}

static int crypt64(char c)
{
    return c == '.' || c == '/' || (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
}

int fc_valid_hash(const char *h)
{
    /* $6$<1-16 salt chars>$<86 chars>, exactly what goonr-liveuser accepts. */
    if (strncmp(h, "$6$", 3) != 0) return 0;
    const char *s = h + 3, *d = strchr(s, '$');
    if (!d || d == s || d - s > 16) return 0;
    for (const char *p = s; p < d; p++) if (!crypt64(*p)) return 0;
    if (strlen(d + 1) != 86) return 0;
    for (const char *p = d + 1; *p; p++) if (!crypt64(*p)) return 0;
    return 1;
}

int fc_valid_id(const char *id)
{
    if (strlen(id) != 32) return 0;
    for (const char *p = id; *p; p++)
        if (!((*p >= '0' && *p <= '9') || (*p >= 'a' && *p <= 'f'))) return 0;
    return 1;
}

int fc_build_config(const fc_params *p, const fc_layout *l, unsigned char block[FC_CFG_BLOCK])
{
    if (!fc_valid_user(p->user) || !fc_valid_hash(p->hash) || !fc_valid_id(p->id)) return -1;
    memset(block, 0, FC_CFG_BLOCK);
    int n = snprintf((char *)block, FC_CFG_BLOCK,
                     FC_CFG_MAGIC "\n"
                     "id=%s\n"
                     "user=%s\n"
                     "hash=%s\n"
                     "autologin=%d\n"
                     "persist=%s\n"
                     "persist_part=%d\n"
                     "end\n",
                     p->id, p->user, p->hash, p->autologin ? 1 : 0,
                     p->persist ? "setup" : "none", l->persist_part);
    return (n > 0 && n < (int)FC_CFG_BLOCK) ? 0 : -1;
}

static void set_entry(unsigned char *mbr, int part, uint8_t type, uint32_t start, uint32_t count)
{
    unsigned char *e = mbr + MBR_TABLE + (part - 1) * MBR_ENTRY;
    memset(e, 0, MBR_ENTRY);
    /* CHS fields set to the "use LBA" maximum (head 254, sector 63, cyl 1023). */
    e[1] = 0xfe; e[2] = 0xff; e[3] = 0xff;
    e[4] = type;
    e[5] = 0xfe; e[6] = 0xff; e[7] = 0xff;
    put_le32(e + 8, start);
    put_le32(e + 12, count);
}

static void report(fc_progress_fn cb, void *ud, int stage, uint64_t done, uint64_t total, const char *msg)
{
    if (cb) cb(ud, stage, done, total, msg);
}

/* Writes zeros over [off, off+len). */
static int write_zeros(bdev *d, const void *zero, size_t zlen, uint64_t off, uint64_t len,
                       char *err, size_t errlen)
{
    while (len) {
        size_t n = len > zlen ? zlen : (size_t)len;
        if (bd_write(d, zero, n, off, err, errlen) != 0) return -1;
        off += n;
        len -= n;
    }
    return 0;
}

int fc_flash(const fc_params *p, fc_progress_fn progress, fc_cancel_fn cancel, void *ud,
             char *err, size_t errlen)
{
    int rc = -1;
    FILE *iso = NULL;
    bdev *dev = NULL;
    unsigned char *buf = NULL, *chunk0 = NULL, *zero = NULL, *rbuf = NULL;
    unsigned char cfg[FC_CFG_BLOCK];
    char label[40];
    uint64_t iso_bytes = 0, dev_bytes;
    fc_layout L;

    if (!fc_valid_user(p->user)) return fail(err, errlen, "invalid user name");
    if (!fc_valid_hash(p->hash)) return fail(err, errlen, "invalid password hash");
    if (!fc_valid_id(p->id)) return fail(err, errlen, "invalid install id");

    report(progress, ud, FC_STAGE_PREPARE, 0, 0, "Checking the ISO image");
    if (fc_check_iso(p->iso_path, &iso_bytes, label, sizeof label, err, errlen) != 0) return -1;

    buf = bd_alloc(FC_CHUNK);
    rbuf = bd_alloc(FC_CHUNK);
    chunk0 = bd_alloc(FC_CHUNK);
    zero = bd_alloc(FC_CHUNK);
    if (!buf || !rbuf || !chunk0 || !zero) { fail(err, errlen, "out of memory"); goto out; }
    memset(zero, 0, FC_CHUNK);

    iso = fc_fopen_rb(p->iso_path);
    if (!iso) { fail(err, errlen, "cannot open the ISO file"); goto out; }
    size_t c0 = iso_bytes < FC_CHUNK ? (size_t)iso_bytes : FC_CHUNK;
    memset(chunk0, 0, FC_CHUNK);
    if (read_at(iso, 0, chunk0, c0) != 0) { fail(err, errlen, "cannot read the ISO file"); goto out; }
    uint32_t iso_end_lba;
    if (parse_iso_header(chunk0, iso_bytes, &iso_end_lba, NULL, 0, err, errlen) != 0) goto out;

    report(progress, ud, FC_STAGE_PREPARE, 0, 0, "Opening the USB stick");
    if (bd_open(p->device, p->test_file, &dev, err, errlen) != 0) goto out;
    if (bd_sector_size(dev) != FC_SECTOR) {
        fail(err, errlen, "the stick uses %u-byte sectors; only 512-byte sectors are supported",
             bd_sector_size(dev));
        goto out;
    }
    dev_bytes = bd_size(dev);
    if (p->expect_size && dev_bytes != p->expect_size) {
        fail(err, errlen, "the stick's size changed (%llu instead of %llu bytes); was it replaced?",
             (unsigned long long)dev_bytes, (unsigned long long)p->expect_size);
        goto out;
    }
    if (fc_plan(iso_bytes, iso_end_lba, dev_bytes, p->persist, &L, err, errlen) != 0) goto out;
    if (fc_build_config(p, &L, cfg) != 0) { fail(err, errlen, "cannot build the config block"); goto out; }

    /* Patched copy of the ISO's MBR: entries 3/4 are known to be empty. */
    if (p->persist) {
        set_entry(chunk0, L.persist_part, FC_TYPE_LINUX, L.persist_start, L.persist_sectors);
        set_entry(chunk0, L.cfg_part, FC_TYPE_CONFIG, L.cfg_start, FC_CFG_SECTORS);
    } else {
        set_entry(chunk0, L.cfg_part, FC_TYPE_CONFIG, L.cfg_start, FC_CFG_SECTORS);
    }

    /* 1. Invalidate the old partition table first (start and the backup GPT
     *    at the very end), so the OS stops using old volumes and a stick
     *    whose flash is interrupted holds no half-written bootable image. */
    report(progress, ud, FC_STAGE_PREPARE, 0, 0, "Clearing the old partition table");
    if (write_zeros(dev, zero, FC_CHUNK, 0, FC_MIB, err, errlen) != 0) goto out;
    {
        uint64_t tail = dev_bytes / FC_SECTOR * FC_SECTOR;
        uint64_t tail_off = tail - FC_MIB;   /* fc_plan guarantees tail > ISO + 1 MiB */
        if (write_zeros(dev, zero, FC_CHUNK, tail_off, tail - tail_off, err, errlen) != 0) goto out;
    }
    if (bd_flush(dev, err, errlen) != 0) goto out;
    bd_reread_partitions(dev);

    /* 2. The ISO, except its first chunk (written last, with the MBR). */
    uint64_t off;
    for (off = FC_CHUNK; off < iso_bytes; off += FC_CHUNK) {
        if (cancel && cancel(ud)) { fail(err, errlen, "cancelled"); goto out; }
        size_t n = iso_bytes - off < FC_CHUNK ? (size_t)(iso_bytes - off) : FC_CHUNK;
        if (read_at(iso, off, buf, n) != 0) { fail(err, errlen, "reading the ISO failed at %llu", (unsigned long long)off); goto out; }
        if (bd_write(dev, buf, n, off, err, errlen) != 0) goto out;
        report(progress, ud, FC_STAGE_WRITE, off + n - FC_CHUNK, iso_bytes, NULL);
    }

    /* 3. Blank persistence head (stale LUKS headers must not survive), and
     *    the config partition. */
    if (p->persist) {
        report(progress, ud, FC_STAGE_WRITE, iso_bytes - c0, iso_bytes, "Preparing the persistence partition");
        uint64_t wipe = (uint64_t)L.persist_sectors * FC_SECTOR;
        if (wipe > FC_WIPE_HEAD_BYTES) wipe = FC_WIPE_HEAD_BYTES;
        if (write_zeros(dev, zero, FC_CHUNK, (uint64_t)L.persist_start * FC_SECTOR, wipe, err, errlen) != 0) goto out;
    }
    memcpy(buf, cfg, FC_CFG_BLOCK);
    memset(buf + FC_CFG_BLOCK, 0, FC_MIB - FC_CFG_BLOCK);
    if (bd_write(dev, buf, FC_MIB, (uint64_t)L.cfg_start * FC_SECTOR, err, errlen) != 0) goto out;
    if (bd_flush(dev, err, errlen) != 0) goto out;

    /* 4. First chunk with the final partition table. */
    if (bd_write(dev, chunk0, c0, 0, err, errlen) != 0) goto out;
    if (bd_flush(dev, err, errlen) != 0) goto out;
    report(progress, ud, FC_STAGE_WRITE, iso_bytes, iso_bytes, NULL);

    /* 5. Verify by reading everything back from the medium. */
    report(progress, ud, FC_STAGE_VERIFY, 0, iso_bytes, "Verifying");
    if (bd_drop_cache(dev, err, errlen) != 0) goto out;
    for (off = 0; off < iso_bytes; off += FC_CHUNK) {
        if (cancel && cancel(ud)) { fail(err, errlen, "cancelled"); goto out; }
        size_t n = iso_bytes - off < FC_CHUNK ? (size_t)(iso_bytes - off) : FC_CHUNK;
        const unsigned char *want;
        if (off == 0) {
            want = chunk0;
        } else {
            if (read_at(iso, off, buf, n) != 0) { fail(err, errlen, "reading the ISO failed at %llu", (unsigned long long)off); goto out; }
            want = buf;
        }
        if (bd_read(dev, rbuf, n, off, err, errlen) != 0) goto out;
        if (memcmp(rbuf, want, n) != 0) {
            fail(err, errlen, "verification failed near byte %llu: the stick returned different data (faulty or fake-capacity stick?)",
                 (unsigned long long)off);
            goto out;
        }
        report(progress, ud, FC_STAGE_VERIFY, off + n, iso_bytes, NULL);
    }
    if (bd_read(dev, rbuf, FC_MIB, (uint64_t)L.cfg_start * FC_SECTOR, err, errlen) != 0) goto out;
    if (memcmp(rbuf, cfg, FC_CFG_BLOCK) != 0 || memcmp(rbuf + FC_CFG_BLOCK, zero, FC_MIB - FC_CFG_BLOCK) != 0) {
        fail(err, errlen, "verification of the settings partition failed");
        goto out;
    }
    if (p->persist) {
        uint64_t chk = (uint64_t)L.persist_sectors * FC_SECTOR;
        if (chk > VERIFY_TAIL) chk = VERIFY_TAIL;
        for (uint64_t done = 0; done < chk; done += FC_CHUNK) {
            size_t n = chk - done < FC_CHUNK ? (size_t)(chk - done) : FC_CHUNK;
            if (bd_read(dev, rbuf, n, (uint64_t)L.persist_start * FC_SECTOR + done, err, errlen) != 0) goto out;
            if (memcmp(rbuf, zero, n) != 0) {
                fail(err, errlen, "verification of the persistence partition failed");
                goto out;
            }
        }
    }

    report(progress, ud, FC_STAGE_FINISH, 0, 0, "Finishing");
    bd_reread_partitions(dev);
    rc = 0;

out:
    if (dev) bd_close(dev);
    if (iso) fclose(iso);
    bd_free(buf);
    bd_free(rbuf);
    bd_free(chunk0);
    bd_free(zero);
    return rc;
}
