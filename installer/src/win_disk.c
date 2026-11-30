#include "win_disk.h"

#include <winioctl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

wchar_t *wd_utf8_to_w(const char *s)
{
    int n = MultiByteToWideChar(CP_UTF8, 0, s, -1, NULL, 0);
    if (n <= 0) return NULL;
    wchar_t *w = malloc((size_t)n * sizeof *w);
    if (w) MultiByteToWideChar(CP_UTF8, 0, s, -1, w, n);
    return w;
}

char *wd_w_to_utf8(const wchar_t *w)
{
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, NULL, 0, NULL, NULL);
    if (n <= 0) return NULL;
    char *s = malloc((size_t)n);
    if (s) WideCharToMultiByte(CP_UTF8, 0, w, -1, s, n, NULL, NULL);
    return s;
}

static void trim(char *s)
{
    size_t n = strlen(s);
    while (n && (s[n - 1] == ' ' || s[n - 1] == '\t')) s[--n] = 0;
    size_t i = 0;
    while (s[i] == ' ') i++;
    if (i) memmove(s, s + i, n - i + 1);
}

int wd_query(int number, wd_info *info)
{
    wchar_t path[64];
    memset(info, 0, sizeof *info);
    info->number = number;
    swprintf(path, 64, L"\\\\.\\PhysicalDrive%d", number);
    /* IOCTL_DISK_GET_LENGTH_INFO needs read access (we run elevated); the
     * geometry fallback below works with a zero-access handle too. */
    HANDLE h = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE)
        h = CreateFileW(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return -1;

    DWORD got = 0;
    STORAGE_PROPERTY_QUERY q;
    memset(&q, 0, sizeof q);
    q.PropertyId = StorageDeviceProperty;
    q.QueryType = PropertyStandardQuery;
    union { STORAGE_DEVICE_DESCRIPTOR d; unsigned char raw[1024]; } desc;
    memset(&desc, 0, sizeof desc);
    if (DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, &q, sizeof q, &desc, sizeof desc, &got, NULL)) {
        info->bus_type = (int)desc.d.BusType;
        info->removable = desc.d.RemovableMedia ? 1 : 0;
        char vendor[128] = "", product[128] = "";
        if (desc.d.VendorIdOffset && desc.d.VendorIdOffset < sizeof desc)
            snprintf(vendor, sizeof vendor, "%s", (const char *)desc.raw + desc.d.VendorIdOffset);
        if (desc.d.ProductIdOffset && desc.d.ProductIdOffset < sizeof desc)
            snprintf(product, sizeof product, "%s", (const char *)desc.raw + desc.d.ProductIdOffset);
        trim(vendor);
        trim(product);
        snprintf(info->model, sizeof info->model, "%s%s%s", vendor, (*vendor && *product) ? " " : "", product);
    }
    GET_LENGTH_INFORMATION len;
    DISK_GEOMETRY_EX geo;
    if (DeviceIoControl(h, IOCTL_DISK_GET_LENGTH_INFO, NULL, 0, &len, sizeof len, &got, NULL))
        info->size = (uint64_t)len.Length.QuadPart;
    else if (DeviceIoControl(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, NULL, 0, &geo, sizeof geo, &got, NULL))
        info->size = (uint64_t)geo.DiskSize.QuadPart;
    CloseHandle(h);
    return 0;
}

int wd_is_usb_like(const wd_info *i)
{
    return i->bus_type == BusTypeUsb || i->bus_type == BusTypeSd || i->bus_type == BusTypeMmc || i->removable;
}

/* Disks of the volume opened as \\.\X: or \\?\Volume{...} (no trailing slash). */
static uint64_t disks_of_volume_device(const wchar_t *voldev)
{
    uint64_t mask = 0;
    HANDLE h = CreateFileW(voldev, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return 0;
    DWORD got = 0;
    size_t sz = sizeof(VOLUME_DISK_EXTENTS) + 31 * sizeof(DISK_EXTENT);
    VOLUME_DISK_EXTENTS *ext = calloc(1, sz);
    if (ext && DeviceIoControl(h, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, NULL, 0, ext, (DWORD)sz, &got, NULL)) {
        for (DWORD i = 0; i < ext->NumberOfDiskExtents; i++)
            if (ext->Extents[i].DiskNumber < WD_MAX_DISKS) mask |= 1ull << ext->Extents[i].DiskNumber;
    }
    free(ext);
    CloseHandle(h);
    return mask;
}

uint64_t wd_disks_of_path_w(const wchar_t *path)
{
    wchar_t root[MAX_PATH + 1], volname[64];
    if (!GetVolumePathNameW(path, root, MAX_PATH)) return 0;
    if (!GetVolumeNameForVolumeMountPointW(root, volname, 64)) return 0;
    size_t n = wcslen(volname);
    if (n && volname[n - 1] == L'\\') volname[n - 1] = 0;
    return disks_of_volume_device(volname);
}

uint64_t wd_system_disks(void)
{
    uint64_t mask = 0;
    wchar_t dir[MAX_PATH + 1];
    if (GetSystemWindowsDirectoryW(dir, MAX_PATH)) mask |= wd_disks_of_path_w(dir);
    if (GetSystemDirectoryW(dir, MAX_PATH)) mask |= wd_disks_of_path_w(dir);
    DWORD n = GetEnvironmentVariableW(L"SystemDrive", dir, MAX_PATH);
    if (n && n < MAX_PATH - 1) { wcscat(dir, L"\\"); mask |= wd_disks_of_path_w(dir); }
    /* Volumes with a page file must not be touched either. */
    for (wchar_t l = L'A'; l <= L'Z'; l++) {
        wchar_t pf[] = L"?:\\pagefile.sys";
        pf[0] = l;
        if (GetFileAttributesW(pf) != INVALID_FILE_ATTRIBUTES) {
            wchar_t r[] = L"?:\\";
            r[0] = l;
            mask |= wd_disks_of_path_w(r);
        }
    }
    return mask;
}

void wd_letters(int number, char *out, size_t len)
{
    out[0] = 0;
    DWORD drives = GetLogicalDrives();
    for (int i = 0; i < 26; i++) {
        if (!(drives & (1u << i))) continue;
        wchar_t dev[] = L"\\\\.\\?:";
        dev[4] = (wchar_t)(L'A' + i);
        if (disks_of_volume_device(dev) & (1ull << number)) {
            size_t n = strlen(out);
            snprintf(out + n, len - n, "%s%c:", n ? ", " : "", 'A' + i);
        }
    }
}
