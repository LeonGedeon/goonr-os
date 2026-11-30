/* Windows raw disk backend (the GUI runs elevated, see app.manifest). */
#include "bdev.h"
#include "win_disk.h"

#include <windows.h>
#include <winioctl.h>
#include <bcrypt.h>
#include <io.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define MAX_LOCKS 32

struct bdev {
    HANDLE   h;
    int      test_file;
    uint64_t size;
    uint32_t sector;
    HANDLE   locks[MAX_LOCKS];
    int      nlocks;
};

static wchar_t source_file[4096];

static int fail(char *err, size_t errlen, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(err, errlen, fmt, ap);
    va_end(ap);
    return -1;
}

static const char *winerr(DWORD code)
{
    static char buf[256];
    wchar_t w[256];
    if (!FormatMessageW(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, code, 0, w, 256, NULL)) {
        snprintf(buf, sizeof buf, "Windows error %lu", (unsigned long)code);
        return buf;
    }
    char *u = wd_w_to_utf8(w);
    snprintf(buf, sizeof buf, "%s (error %lu)", u ? u : "?", (unsigned long)code);
    free(u);
    size_t n = strlen(buf);
    for (size_t i = 0; i < n; i++) if (buf[i] == '\r' || buf[i] == '\n') buf[i] = ' ';
    return buf;
}

void bd_set_source_file(const char *path)
{
    source_file[0] = 0;
    if (!path) return;
    wchar_t *w = wd_utf8_to_w(path);
    if (w) { wcsncpy(source_file, w, 4095); source_file[4095] = 0; free(w); }
}

/* Locks and dismounts every volume that has an extent on disk `number`. */
static int lock_volumes(struct bdev *d, int number, char *err, size_t errlen)
{
    wchar_t vol[MAX_PATH + 1];
    HANDLE f = FindFirstVolumeW(vol, MAX_PATH);
    if (f == INVALID_HANDLE_VALUE) return 0;
    int rc = 0;
    do {
        size_t n = wcslen(vol);
        if (n && vol[n - 1] == L'\\') vol[n - 1] = 0;
        HANDLE h = CreateFileW(vol, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                               NULL, OPEN_EXISTING, 0, NULL);
        if (h == INVALID_HANDLE_VALUE) continue;
        DWORD got = 0;
        size_t sz = sizeof(VOLUME_DISK_EXTENTS) + 31 * sizeof(DISK_EXTENT);
        VOLUME_DISK_EXTENTS *ext = calloc(1, sz);
        int on_disk = 0;
        if (ext && DeviceIoControl(h, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, NULL, 0, ext, (DWORD)sz, &got, NULL))
            for (DWORD i = 0; i < ext->NumberOfDiskExtents; i++)
                if ((int)ext->Extents[i].DiskNumber == number) on_disk = 1;
        free(ext);
        if (!on_disk) { CloseHandle(h); continue; }

        int locked = 0;
        for (int tries = 0; tries < 40 && !locked; tries++) {
            if (DeviceIoControl(h, FSCTL_LOCK_VOLUME, NULL, 0, NULL, 0, &got, NULL)) locked = 1;
            else Sleep(250);
        }
        if (!locked) {
            CloseHandle(h);
            rc = fail(err, errlen, "a drive on the stick is in use (%s); close Explorer windows and programs that use it, then try again",
                      winerr(GetLastError()));
            break;
        }
        DeviceIoControl(h, FSCTL_DISMOUNT_VOLUME, NULL, 0, NULL, 0, &got, NULL);
        if (d->nlocks < MAX_LOCKS) d->locks[d->nlocks++] = h;
        else CloseHandle(h);
    } while (FindNextVolumeW(f, vol, MAX_PATH));
    FindVolumeClose(f);
    return rc;
}

static void release(struct bdev *d)
{
    if (d->h != INVALID_HANDLE_VALUE && d->h) CloseHandle(d->h);
    for (int i = 0; i < d->nlocks; i++) CloseHandle(d->locks[i]);   /* also unlocks */
    free(d);
}

int bd_open(const char *path, int test_file, bdev **out, char *err, size_t errlen)
{
    struct bdev *d = calloc(1, sizeof *d);
    if (!d) return fail(err, errlen, "out of memory");
    d->h = INVALID_HANDLE_VALUE;
    d->test_file = test_file;
    d->sector = 512;

    if (test_file) {
        wchar_t *w = wd_utf8_to_w(path);
        d->h = w ? CreateFileW(w, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                               FILE_ATTRIBUTE_NORMAL, NULL) : INVALID_HANDLE_VALUE;
        free(w);
        LARGE_INTEGER sz;
        if (d->h == INVALID_HANDLE_VALUE || !GetFileSizeEx(d->h, &sz)) {
            release(d);
            return fail(err, errlen, "cannot open test image %s", path);
        }
        d->size = (uint64_t)sz.QuadPart;
        *out = d;
        return 0;
    }

    int number = -1;
    char extra;
    if (sscanf(path, "\\\\.\\PhysicalDrive%d%c", &number, &extra) != 1 || number < 0 || number >= WD_MAX_DISKS) {
        release(d);
        return fail(err, errlen, "bad device path %s", path);
    }

    wd_info info;
    if (wd_query(number, &info) != 0) { release(d); return fail(err, errlen, "the stick is gone (disk %d)", number); }
    if (!wd_is_usb_like(&info)) {
        release(d);
        return fail(err, errlen, "disk %d is neither removable nor attached over USB; refusing", number);
    }
    if (wd_system_disks() & (1ull << number)) {
        release(d);
        return fail(err, errlen, "disk %d holds Windows; refusing", number);
    }
    if (source_file[0] && (wd_disks_of_path_w(source_file) & (1ull << number))) {
        release(d);
        return fail(err, errlen, "the ISO file is stored on this stick itself; copy it somewhere else first");
    }

    if (lock_volumes(d, number, err, errlen) != 0) { release(d); return -1; }

    wchar_t wp[64];
    swprintf(wp, 64, L"\\\\.\\PhysicalDrive%d", number);
    d->h = CreateFileW(wp, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING,
                       FILE_FLAG_NO_BUFFERING | FILE_FLAG_WRITE_THROUGH, NULL);
    if (d->h == INVALID_HANDLE_VALUE) {
        DWORD e = GetLastError();
        release(d);
        return fail(err, errlen, "cannot open disk %d: %s", number, winerr(e));
    }

    DWORD got = 0;
    if (!DeviceIoControl(d->h, IOCTL_DISK_IS_WRITABLE, NULL, 0, NULL, 0, &got, NULL)) {
        DWORD e = GetLastError();
        release(d);
        if (e == ERROR_WRITE_PROTECT) return fail(err, errlen, "the stick is write-protected");
        return fail(err, errlen, "the stick is not writable: %s", winerr(e));
    }
    GET_LENGTH_INFORMATION len;
    DISK_GEOMETRY_EX geo;
    if (!DeviceIoControl(d->h, IOCTL_DISK_GET_LENGTH_INFO, NULL, 0, &len, sizeof len, &got, NULL) ||
        !DeviceIoControl(d->h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, NULL, 0, &geo, sizeof geo, &got, NULL)) {
        DWORD e = GetLastError();
        release(d);
        return fail(err, errlen, "cannot query disk %d: %s", number, winerr(e));
    }
    d->size = (uint64_t)len.Length.QuadPart;
    d->sector = geo.Geometry.BytesPerSector;
    if (d->size == 0) { release(d); return fail(err, errlen, "the stick has no medium"); }
    /* Allow writes to sectors outside any (now dismounted) volume. */
    DeviceIoControl(d->h, FSCTL_ALLOW_EXTENDED_DASD_IO, NULL, 0, NULL, 0, &got, NULL);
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
        DWORD chunk = len > (1u << 30) ? (1u << 30) : (DWORD)len, done = 0;
        OVERLAPPED ov;
        memset(&ov, 0, sizeof ov);
        ov.Offset = (DWORD)off;
        ov.OffsetHigh = (DWORD)(off >> 32);
        if (!WriteFile(d->h, p, chunk, &done, &ov) || done == 0)
            return fail(err, errlen, "write error at byte %llu: %s", (unsigned long long)off, winerr(GetLastError()));
        p += done;
        off += done;
        len -= done;
    }
    return 0;
}

int bd_read(bdev *d, void *buf, size_t len, uint64_t off, char *err, size_t errlen)
{
    char *p = buf;
    if (off + len > d->size) return fail(err, errlen, "read beyond the end of the stick");
    while (len) {
        DWORD chunk = len > (1u << 30) ? (1u << 30) : (DWORD)len, done = 0;
        OVERLAPPED ov;
        memset(&ov, 0, sizeof ov);
        ov.Offset = (DWORD)off;
        ov.OffsetHigh = (DWORD)(off >> 32);
        if (!ReadFile(d->h, p, chunk, &done, &ov) || done == 0)
            return fail(err, errlen, "read error at byte %llu: %s", (unsigned long long)off, winerr(GetLastError()));
        p += done;
        off += done;
        len -= done;
    }
    return 0;
}

int bd_flush(bdev *d, char *err, size_t errlen)
{
    if (!FlushFileBuffers(d->h)) return fail(err, errlen, "flushing the stick failed: %s", winerr(GetLastError()));
    return 0;
}

int bd_drop_cache(bdev *d, char *err, size_t errlen)
{
    /* The disk handle is unbuffered (FILE_FLAG_NO_BUFFERING): reads go to
     * the device.  Test images are regular files and are just flushed. */
    return bd_flush(d, err, errlen);
}

void bd_reread_partitions(bdev *d)
{
    DWORD got = 0;
    if (!d->test_file) DeviceIoControl(d->h, IOCTL_DISK_UPDATE_PROPERTIES, NULL, 0, NULL, 0, &got, NULL);
}

void bd_close(bdev *d)
{
    if (!d) return;
    if (d->h != INVALID_HANDLE_VALUE) FlushFileBuffers(d->h);
    release(d);
}

void *bd_alloc(size_t len)
{
    return VirtualAlloc(NULL, len, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
}

void bd_free(void *p)
{
    if (p) VirtualFree(p, 0, MEM_RELEASE);
}

FILE *fc_fopen_rb(const char *path)
{
    wchar_t *w = wd_utf8_to_w(path);
    if (!w) return NULL;
    FILE *f = _wfopen(w, L"rb");
    free(w);
    return f;
}

int fc_fseek(FILE *f, uint64_t off) { return _fseeki64(f, (__int64)off, SEEK_SET); }

int fc_fsize(FILE *f, uint64_t *size)
{
    __int64 n = _filelengthi64(_fileno(f));
    if (n < 0) return -1;
    *size = (uint64_t)n;
    return 0;
}

int fc_random(void *buf, size_t len)
{
    return BCryptGenRandom(NULL, buf, (ULONG)len, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0 ? 0 : -1;
}
