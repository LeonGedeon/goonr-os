/* GoonR OS installer - flashing core (plain C, no GLib).
 *
 * Shared by the Linux privileged helper and the Windows GUI.  It writes the
 * GoonR OS ISO to a whole disk, adds the persistence + config partitions to
 * the ISO's MBR, writes the config block that goonr-liveuser reads at boot,
 * and verifies everything by reading it back.
 */
#ifndef GOONR_FLASHCORE_H
#define GOONR_FLASHCORE_H

#include <stddef.h>
#include <stdint.h>

#define FC_SECTOR            512u
#define FC_MIB               (1024u * 1024u)
#define FC_CHUNK             (4u * FC_MIB)
#define FC_CFG_SECTORS       2048u                 /* 1 MiB config partition */
#define FC_MIN_PERSIST_BYTES (512ull * FC_MIB)     /* same floor as flash-usb.sh */
#define FC_WIPE_HEAD_BYTES   (256ull * FC_MIB)     /* stale LUKS header wipe */
#define FC_CFG_BLOCK         4096u
#define FC_CFG_MAGIC         "GOONR-LIVECFG 1"
#define FC_TYPE_LINUX        0x83
#define FC_TYPE_CONFIG       0xda                  /* "non-FS data" */

enum fc_stage {
    FC_STAGE_PREPARE = 1,
    FC_STAGE_WRITE,
    FC_STAGE_VERIFY,
    FC_STAGE_FINISH,
};

typedef struct {
    char     iso_path[4096];
    char     device[512];
    uint64_t expect_size;      /* device size the user confirmed; 0 = skip */
    int      test_file;        /* target is a regular image file (tests) */
    int      persist;          /* create the (blank) persistence partition */
    int      autologin;
    char     user[33];
    char     hash[128];        /* $6$salt$hash */
    char     id[33];           /* 32 lowercase hex chars */
} fc_params;

typedef struct {
    uint64_t iso_bytes;
    uint64_t dev_bytes;
    uint32_t iso_end_lba;      /* first sector after the ISO's own partitions */
    uint32_t persist_start, persist_sectors;   /* 0 when no persistence */
    uint32_t cfg_start;
    int      persist_part;     /* MBR partition number (1-based) */
    int      cfg_part;
} fc_layout;

/* Progress callback.  stage is an fc_stage; done/total in bytes for the
 * write/verify stages, 0/0 otherwise.  msg may be NULL. */
typedef void (*fc_progress_fn)(void *ud, int stage, uint64_t done, uint64_t total, const char *msg);
/* Polled between chunks; return non-zero to abort. */
typedef int (*fc_cancel_fn)(void *ud);

/* Checks that path is a GoonR OS hybrid ISO this installer understands.
 * On success fills *iso_bytes and the ISO volume label (>= 33 bytes). */
int fc_check_iso(const char *path, uint64_t *iso_bytes, char *label, size_t label_len,
                 char *err, size_t errlen);

/* Computes the partition layout for an ISO of iso_bytes on a disk of
 * dev_bytes.  iso_end_lba is the end of the ISO's own partitions. */
int fc_plan(uint64_t iso_bytes, uint32_t iso_end_lba, uint64_t dev_bytes, int persist,
            fc_layout *out, char *err, size_t errlen);

/* Minimum disk size for this ISO (rounded up to MiB). */
uint64_t fc_min_disk_bytes(uint64_t iso_bytes, int persist);

/* Validation helpers shared with the GUI. */
int fc_valid_user(const char *user);
int fc_valid_hash(const char *hash);
int fc_valid_id(const char *id);

/* Builds the 4096-byte config block. */
int fc_build_config(const fc_params *p, const fc_layout *l, unsigned char block[FC_CFG_BLOCK]);

/* The whole job.  Returns 0 on success; on failure err holds a message. */
int fc_flash(const fc_params *p, fc_progress_fn progress, fc_cancel_fn cancel, void *ud,
             char *err, size_t errlen);

#endif
