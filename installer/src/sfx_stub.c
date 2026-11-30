/* GoonR-Installer.exe: a self-extracting launcher for the Windows build.
 *
 * GTK needs its DLLs, icons and schemas next to the program, so the real
 * installer is a folder.  This stub carries that folder as a zlib-compressed
 * payload appended to itself, extracts it into a fresh %TEMP% directory,
 * runs bin\goonr-installer.exe there, waits, and deletes the directory.
 *
 * Layout of the file: [stub][blob 0]...[blob n][index][trailer]
 *   index entry: u16 path_len, path (UTF-8, '/' separated), u64 offset,
 *                u64 packed_size, u64 size
 *   trailer:     u64 index_offset, u64 index_size, u32 count, "GOONRSFX1"
 * The stub's manifest requires elevation, so the child inherits it.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#include <zlib.h>

#define MAGIC "GOONRSFX1"
#define TRAILER (8 + 8 + 4 + 9)

static void die(const wchar_t *what, DWORD code)
{
    wchar_t msg[1024];
    swprintf(msg, 1024, L"%ls\n\n(error %lu)", what, (unsigned long)code);
    MessageBoxW(NULL, msg, L"GoonR OS Installer", MB_ICONERROR | MB_OK);
    ExitProcess(1);
}

static uint64_t rd64(const unsigned char *p)
{
    uint64_t v = 0;
    for (int i = 7; i >= 0; i--) v = (v << 8) | p[i];
    return v;
}

static int read_at(HANDLE f, uint64_t off, void *buf, DWORD len)
{
    OVERLAPPED ov;
    DWORD got = 0;
    memset(&ov, 0, sizeof ov);
    ov.Offset = (DWORD)off;
    ov.OffsetHigh = (DWORD)(off >> 32);
    return ReadFile(f, buf, len, &got, &ov) && got == len ? 0 : -1;
}

static void mkdirs(wchar_t *path)
{
    for (wchar_t *p = path + 3; *p; p++) {
        if (*p == L'\\') {
            *p = 0;
            CreateDirectoryW(path, NULL);
            *p = L'\\';
        }
    }
}

static void rmtree(const wchar_t *dir)
{
    wchar_t pat[MAX_PATH * 2];
    WIN32_FIND_DATAW fd;
    swprintf(pat, MAX_PATH * 2, L"%ls\\*", dir);
    HANDLE h = FindFirstFileW(pat, &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            if (!wcscmp(fd.cFileName, L".") || !wcscmp(fd.cFileName, L"..")) continue;
            wchar_t p[MAX_PATH * 2];
            swprintf(p, MAX_PATH * 2, L"%ls\\%ls", dir, fd.cFileName);
            if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) rmtree(p);
            else { SetFileAttributesW(p, FILE_ATTRIBUTE_NORMAL); DeleteFileW(p); }
        } while (FindNextFileW(h, &fd));
        FindClose(h);
    }
    RemoveDirectoryW(dir);
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmd, int show)
{
    (void)inst; (void)prev; (void)cmd; (void)show;
    wchar_t self[MAX_PATH * 2];
    DWORD n = GetModuleFileNameW(NULL, self, MAX_PATH * 2);
    if (!n || n >= MAX_PATH * 2) die(L"Cannot find the installer's own file.", GetLastError());

    HANDLE f = CreateFileW(self, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) die(L"Cannot open the installer file.", GetLastError());
    LARGE_INTEGER fsz;
    GetFileSizeEx(f, &fsz);
    unsigned char tr[TRAILER];
    if ((uint64_t)fsz.QuadPart < TRAILER || read_at(f, (uint64_t)fsz.QuadPart - TRAILER, tr, TRAILER) != 0 ||
        memcmp(tr + 20, MAGIC, 9) != 0)
        die(L"The installer file is damaged (no payload). Download it again.", 0);
    uint64_t idx_off = rd64(tr), idx_size = rd64(tr + 8);
    uint32_t count = (uint32_t)tr[16] | (uint32_t)tr[17] << 8 | (uint32_t)tr[18] << 16 | (uint32_t)tr[19] << 24;
    if (idx_size > (64u << 20) || idx_off + idx_size > (uint64_t)fsz.QuadPart)
        die(L"The installer file is damaged (bad index). Download it again.", 0);
    unsigned char *idx = malloc((size_t)idx_size);
    if (!idx || read_at(f, idx_off, idx, (DWORD)idx_size) != 0) die(L"Cannot read the installer payload.", GetLastError());

    /* Fresh private directory in %TEMP%. */
    wchar_t tmp[MAX_PATH + 1], root[MAX_PATH * 2];
    if (!GetTempPathW(MAX_PATH, tmp)) die(L"No temporary directory.", GetLastError());
    swprintf(root, MAX_PATH * 2, L"%lsGoonR-Installer-%lu-%lu", tmp, (unsigned long)GetCurrentProcessId(),
             (unsigned long)GetTickCount());
    if (!CreateDirectoryW(root, NULL)) die(L"Cannot create a temporary directory.", GetLastError());

    const unsigned char *p = idx, *end = idx + idx_size;
    unsigned char *packed = NULL, *data = NULL;
    for (uint32_t i = 0; i < count; i++) {
        if (end - p < 2) die(L"Damaged payload index.", 0);
        unsigned plen = p[0] | p[1] << 8;
        if ((size_t)(end - p) < 2u + plen + 24u || plen == 0 || plen > 1000) die(L"Damaged payload index.", 0);
        char rel[1024];
        memcpy(rel, p + 2, plen);
        rel[plen] = 0;
        p += 2 + plen;
        uint64_t off = rd64(p), psz = rd64(p + 8), sz = rd64(p + 16);
        p += 24;
        if (strstr(rel, "..") || rel[0] == '/' || strchr(rel, ':')) die(L"Damaged payload index (path).", 0);
        if (psz > (512u << 20) || sz > (512u << 20) || off + psz > idx_off) die(L"Damaged payload index (size).", 0);

        wchar_t wrel[1024], out[MAX_PATH * 4];
        MultiByteToWideChar(CP_UTF8, 0, rel, -1, wrel, 1024);
        for (wchar_t *c = wrel; *c; c++) if (*c == L'/') *c = L'\\';
        swprintf(out, MAX_PATH * 4, L"%ls\\%ls", root, wrel);
        mkdirs(out);

        packed = realloc(packed, psz ? (size_t)psz : 1);
        data = realloc(data, sz ? (size_t)sz : 1);
        if (!packed || !data) die(L"Out of memory.", 0);
        if (read_at(f, off, packed, (DWORD)psz) != 0) die(L"Cannot read the installer payload.", GetLastError());
        uLongf got = (uLongf)sz;
        if (uncompress(data, &got, packed, (uLong)psz) != Z_OK || got != sz)
            die(L"The installer payload is corrupt (checksum). Download it again.", 0);
        HANDLE o = CreateFileW(out, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        DWORD w = 0;
        if (o == INVALID_HANDLE_VALUE || !WriteFile(o, data, (DWORD)sz, &w, NULL) || w != sz) {
            DWORD e = GetLastError();
            if (o != INVALID_HANDLE_VALUE) CloseHandle(o);
            rmtree(root);
            die(L"Cannot write the temporary installer files (disk full?).", e);
        }
        CloseHandle(o);
    }
    free(packed);
    free(data);
    free(idx);
    CloseHandle(f);

    /* Tell the installer where it was started from (ISO auto-detection). */
    wchar_t selfdir[MAX_PATH * 2];
    wcscpy(selfdir, self);
    wchar_t *slash = wcsrchr(selfdir, L'\\');
    if (slash) *slash = 0;
    SetEnvironmentVariableW(L"GOONR_SFX_DIR", selfdir);

    wchar_t exe[MAX_PATH * 4], bindir[MAX_PATH * 4];
    swprintf(exe, MAX_PATH * 4, L"%ls\\bin\\goonr-installer.exe", root);
    swprintf(bindir, MAX_PATH * 4, L"%ls\\bin", root);
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof si);
    si.cb = sizeof si;
    if (!CreateProcessW(exe, NULL, NULL, NULL, FALSE, 0, NULL, bindir, &si, &pi)) {
        DWORD e = GetLastError();
        rmtree(root);
        die(L"Cannot start the installer.", e);
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);

    for (int i = 0; i < 20; i++) {
        rmtree(root);
        if (GetFileAttributesW(root) == INVALID_FILE_ATTRIBUTES) break;
        Sleep(250);
    }
    return (int)code;
}
