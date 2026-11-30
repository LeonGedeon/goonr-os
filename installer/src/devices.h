/* USB stick enumeration for the GUI (unprivileged on Linux). */
#ifndef GOONR_DEVICES_H
#define GOONR_DEVICES_H

#include <glib.h>

typedef struct {
    char   *path;     /* /dev/sdX or \\.\PhysicalDriveN */
    char   *model;    /* vendor + model, may be "" */
    char   *where;    /* mount points / drive letters, may be "" */
    guint64 size;
} GoonrDevice;

/* Removable / USB disks only, never the disk the running system lives on.
 * Returns a GPtrArray of GoonrDevice* (free with g_ptr_array_unref). */
GPtrArray *goonr_list_devices(void);
/* Stable string describing the list, to detect hot-plug changes. */
char *goonr_devices_signature(GPtrArray *devs);

#endif
