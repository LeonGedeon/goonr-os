#include "devices.h"

void goonr_device_free(gpointer p);
void goonr_device_free(gpointer p)
{
    GoonrDevice *d = p;
    if (!d) return;
    g_free(d->path);
    g_free(d->model);
    g_free(d->where);
    g_free(d);
}

char *goonr_devices_signature(GPtrArray *devs)
{
    GString *s = g_string_new(NULL);
    for (guint i = 0; i < devs->len; i++) {
        GoonrDevice *d = devs->pdata[i];
        g_string_append_printf(s, "%s|%s|%s|%" G_GUINT64_FORMAT ";", d->path, d->model, d->where, d->size);
    }
    return g_string_free(s, FALSE);
}
