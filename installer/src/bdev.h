/* Raw whole-disk access, one implementation per platform. */
#ifndef GOONR_BDEV_H
#define GOONR_BDEV_H

#include <stddef.h>
#include <stdint.h>

typedef struct bdev bdev;

/* Opens the whole disk for exclusive read/write after the platform safety
 * checks (removable/USB, not the system disk, nothing mounted that cannot be
 * released).  test_file=1 opens a regular image file instead (tests only). */
int  bd_open(const char *path, int test_file, bdev **out, char *err, size_t errlen);
/* The ISO being written: bd_open refuses a disk that holds this file. */
void bd_set_source_file(const char *utf8_path);
uint64_t bd_size(bdev *d);
uint32_t bd_sector_size(bdev *d);
/* off and len must be multiples of 512 and buf must come from bd_alloc. */
int  bd_write(bdev *d, const void *buf, size_t len, uint64_t off, char *err, size_t errlen);
int  bd_read(bdev *d, void *buf, size_t len, uint64_t off, char *err, size_t errlen);
int  bd_flush(bdev *d, char *err, size_t errlen);
/* Makes the next reads come from the medium, not from a cache. */
int  bd_drop_cache(bdev *d, char *err, size_t errlen);
/* Asks the OS to re-read the partition table (best effort). */
void bd_reread_partitions(bdev *d);
void bd_close(bdev *d);

/* Page-aligned buffers (direct I/O needs sector alignment). */
void *bd_alloc(size_t len);
void  bd_free(void *p);

/* ISO file access with UTF-8 paths and 64-bit offsets. */
#include <stdio.h>
FILE *fc_fopen_rb(const char *utf8_path);
int   fc_fseek(FILE *f, uint64_t off);
int   fc_fsize(FILE *f, uint64_t *size);

/* Cryptographically secure random bytes. */
int  fc_random(void *buf, size_t len);

#endif
