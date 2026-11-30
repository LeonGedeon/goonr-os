/* Linux: removable / USB whole disks from sysfs (no privileges needed).
 * The privileged helper repeats the safety checks before writing. */
#include "devices.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void goonr_device_free(gpointer p);

static char *sysfs_read(const char *path)
{
    char *s = NULL;
    if (!g_file_get_contents(path, &s, NULL, NULL)) return g_strdup("");
    g_strstrip(s);
    return s;
}

/* "maj:min" -> list of mount points, from /proc/self/mountinfo. */
static GHashTable *mount_table(void)
{
    GHashTable *t = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    char *all = NULL;
    if (!g_file_get_contents("/proc/self/mountinfo", &all, NULL, NULL)) return t;
    char **lines = g_strsplit(all, "\n", -1);
    for (char **l = lines; *l; l++) {
        char **f = g_strsplit(*l, " ", 6);
        if (g_strv_length(f) >= 5) {
            char *mp = g_strcompress(f[4]);   /* undo \040 escapes */
            const char *old = g_hash_table_lookup(t, f[2]);
            char *val = old ? g_strdup_printf("%s, %s", old, mp) : g_strdup(mp);
            g_hash_table_replace(t, g_strdup(f[2]), val);
            g_free(mp);
        }
        g_strfreev(f);
    }
    g_strfreev(lines);
    g_free(all);
    return t;
}

static gboolean is_system_mount(const char *mps)
{
    static const char *sys[] = { "/", "/usr", "/boot", "/boot/efi", "/efi", "/home", "/var", NULL };
    char **v = g_strsplit(mps, ", ", -1);
    gboolean hit = FALSE;
    for (char **m = v; *m && !hit; m++) {
        for (int i = 0; sys[i]; i++)
            if (!strcmp(*m, sys[i])) hit = TRUE;
        /* A live system's boot medium / persistence (GoonR OS, Artix, ...). */
        if (g_str_has_prefix(*m, "/run/artix/") || g_str_has_prefix(*m, "/run/archiso/")) hit = TRUE;
    }
    g_strfreev(v);
    return hit;
}

GPtrArray *goonr_list_devices(void)
{
    GPtrArray *out = g_ptr_array_new_with_free_func(goonr_device_free);
    GHashTable *mounts = mount_table();
    GDir *dir = g_dir_open("/sys/block", 0, NULL);
    const char *name;
    static const char *skip[] = { "loop", "dm-", "sr", "zram", "ram", "md", "nbd", "fd", NULL };

    while (dir && (name = g_dir_read_name(dir))) {
        gboolean bad = FALSE;
        for (int i = 0; skip[i]; i++)
            if (g_str_has_prefix(name, skip[i])) bad = TRUE;
        if (bad) continue;

        char *sys = g_build_filename("/sys/block", name, NULL);
        char *real = realpath(sys, NULL);
        char *p = g_build_filename(sys, "removable", NULL);
        char *rem = sysfs_read(p);
        g_free(p);
        gboolean usb = real && strstr(real, "/usb") != NULL;
        gboolean ok = usb || !strcmp(rem, "1");
        free(real);
        g_free(rem);

        p = g_build_filename(sys, "size", NULL);
        char *sz = sysfs_read(p);
        g_free(p);
        guint64 size = g_ascii_strtoull(sz, NULL, 10) * 512;
        g_free(sz);
        if (!ok || size == 0) { g_free(sys); continue; }

        /* Mount points of the disk and its partitions. */
        GString *where = g_string_new(NULL);
        gboolean system = FALSE;
        GDir *pd = g_dir_open(sys, 0, NULL);
        const char *pn;
        GPtrArray *nodes = g_ptr_array_new_with_free_func(g_free);
        g_ptr_array_add(nodes, g_strdup(sys));
        while (pd && (pn = g_dir_read_name(pd))) {
            if (!g_str_has_prefix(pn, name)) continue;
            char *pp = g_build_filename(sys, pn, "partition", NULL);
            if (g_file_test(pp, G_FILE_TEST_EXISTS)) g_ptr_array_add(nodes, g_build_filename(sys, pn, NULL));
            g_free(pp);
        }
        if (pd) g_dir_close(pd);
        for (guint i = 0; i < nodes->len; i++) {
            char *dp = g_build_filename(nodes->pdata[i], "dev", NULL);
            char *num = sysfs_read(dp);
            g_free(dp);
            const char *mps = g_hash_table_lookup(mounts, num);
            if (mps) {
                if (is_system_mount(mps)) system = TRUE;
                if (where->len) g_string_append(where, ", ");
                g_string_append(where, mps);
            }
            g_free(num);
        }
        g_ptr_array_unref(nodes);
        if (system) { g_string_free(where, TRUE); g_free(sys); continue; }

        p = g_build_filename(sys, "device", "vendor", NULL);
        char *vendor = sysfs_read(p);
        g_free(p);
        p = g_build_filename(sys, "device", "model", NULL);
        char *model = sysfs_read(p);
        g_free(p);

        GoonrDevice *d = g_new0(GoonrDevice, 1);
        d->path = g_strdup_printf("/dev/%s", name);
        d->model = g_strstrip(g_strdup_printf("%s %s", vendor, model));
        d->where = g_string_free(where, FALSE);
        d->size = size;
        g_ptr_array_add(out, d);
        g_free(vendor);
        g_free(model);
        g_free(sys);
    }
    if (dir) g_dir_close(dir);
    g_hash_table_unref(mounts);
    return out;
}
