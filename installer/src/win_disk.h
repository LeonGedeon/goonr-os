/* Windows disk helpers shared by the device list and the raw writer. */
#ifndef GOONR_WIN_DISK_H
#define GOONR_WIN_DISK_H

#include <windows.h>
#include <stdint.h>

#define WD_MAX_DISKS 64

typedef struct {
    int      number;
    uint64_t size;
    int      bus_type;      /* STORAGE_BUS_TYPE */
    int      removable;     /* RemovableMedia flag */
    char     model[256];    /* vendor + product, UTF-8 */
} wd_info;

/* Fills *info for \\.\PhysicalDrive<number>; 0 on success. */
int  wd_query(int number, wd_info *info);
/* 1 for USB / SD / MMC buses or removable media. */
int  wd_is_usb_like(const wd_info *info);
/* Bitmask (1 << disk number) of the disks holding Windows itself
 * (system directory volume, boot volume, page file volumes...). */
uint64_t wd_system_disks(void);
/* Bitmask of disks a path (UTF-8 or wide) lives on; 0 if unknown. */
uint64_t wd_disks_of_path_w(const wchar_t *path);
/* Comma separated drive letters ("E:, F:") on disk number, UTF-8. */
void wd_letters(int number, char *out, size_t len);

/* UTF-8 <-> UTF-16 helpers (caller frees with free()). */
wchar_t *wd_utf8_to_w(const char *s);
char    *wd_w_to_utf8(const wchar_t *s);

#endif
