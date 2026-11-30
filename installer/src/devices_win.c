/* Windows: USB / removable physical drives, never the system disk. */
#include "devices.h"
#include "win_disk.h"

void goonr_device_free(gpointer p);

GPtrArray *goonr_list_devices(void)
{
    GPtrArray *out = g_ptr_array_new_with_free_func(goonr_device_free);
    uint64_t system = wd_system_disks();
    for (int n = 0; n < WD_MAX_DISKS; n++) {
        wd_info info;
        if (wd_query(n, &info) != 0) continue;
        if (!wd_is_usb_like(&info) || info.size == 0) continue;
        if (system & (1ull << n)) continue;
        char letters[128];
        wd_letters(n, letters, sizeof letters);
        GoonrDevice *d = g_new0(GoonrDevice, 1);
        d->path = g_strdup_printf("\\\\.\\PhysicalDrive%d", n);
        d->model = g_strdup(info.model);
        d->where = g_strdup(letters);
        d->size = info.size;
        g_ptr_array_add(out, d);
    }
    return out;
}
