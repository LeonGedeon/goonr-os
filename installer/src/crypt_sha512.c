/* SHA-512 crypt ($6$, Ulrich Drepper's "Unix crypt using SHA-256 and SHA-512",
 * default 5000 rounds), the format /etc/shadow and `chpasswd -e` use.
 * Implemented on GLib's GChecksum so Linux and Windows hash identically;
 * tests/test-installer.sh compares it with `openssl passwd -6`. */
#include "crypt_sha512.h"
#include "bdev.h"

#include <glib.h>
#include <string.h>

#define ROUNDS 5000
static const char b64[] = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";

static void digest(GChecksum *c, guint8 out[64])
{
    gsize len = 64;
    g_checksum_get_digest(c, out, &len);
}

static void put(GString *s, guint8 b2, guint8 b1, guint8 b0, int n)
{
    unsigned w = ((unsigned)b2 << 16) | ((unsigned)b1 << 8) | b0;
    while (n-- > 0) {
        g_string_append_c(s, b64[w & 0x3f]);
        w >>= 6;
    }
}

char *goonr_sha512_crypt_salt(const char *key, const char *salt_in)
{
    guint8 A[64], B[64], DP[64], DS[64], C[64];
    size_t klen = strlen(key);
    size_t slen = strcspn(salt_in, "$");
    if (slen > 16) slen = 16;
    const char *salt = salt_in;
    GChecksum *c;

    /* B = H(key salt key) */
    c = g_checksum_new(G_CHECKSUM_SHA512);
    g_checksum_update(c, (const guchar *)key, klen);
    g_checksum_update(c, (const guchar *)salt, slen);
    g_checksum_update(c, (const guchar *)key, klen);
    digest(c, B);
    g_checksum_free(c);

    /* A = H(key salt B-repeated-to-klen, then per bit of klen: B or key) */
    c = g_checksum_new(G_CHECKSUM_SHA512);
    g_checksum_update(c, (const guchar *)key, klen);
    g_checksum_update(c, (const guchar *)salt, slen);
    size_t n;
    for (n = klen; n > 64; n -= 64) g_checksum_update(c, B, 64);
    g_checksum_update(c, B, n);
    for (n = klen; n > 0; n >>= 1) {
        if (n & 1) g_checksum_update(c, B, 64);
        else g_checksum_update(c, (const guchar *)key, klen);
    }
    digest(c, A);
    g_checksum_free(c);

    /* DP = H(key repeated klen times); P = DP repeated to klen */
    c = g_checksum_new(G_CHECKSUM_SHA512);
    for (n = 0; n < klen; n++) g_checksum_update(c, (const guchar *)key, klen);
    digest(c, DP);
    g_checksum_free(c);
    guint8 *P = g_malloc(klen ? klen : 1);
    for (n = 0; n + 64 <= klen; n += 64) memcpy(P + n, DP, 64);
    memcpy(P + n, DP, klen - n);

    /* DS = H(salt repeated 16 + A[0] times); S = DS repeated to slen */
    c = g_checksum_new(G_CHECKSUM_SHA512);
    for (n = 0; n < 16u + A[0]; n++) g_checksum_update(c, (const guchar *)salt, slen);
    digest(c, DS);
    g_checksum_free(c);
    guint8 S[16];
    memcpy(S, DS, slen);

    memcpy(C, A, 64);
    for (int i = 0; i < ROUNDS; i++) {
        c = g_checksum_new(G_CHECKSUM_SHA512);
        if (i & 1) g_checksum_update(c, P, klen);
        else g_checksum_update(c, C, 64);
        if (i % 3) g_checksum_update(c, S, slen);
        if (i % 7) g_checksum_update(c, P, klen);
        if (i & 1) g_checksum_update(c, C, 64);
        else g_checksum_update(c, P, klen);
        digest(c, C);
        g_checksum_free(c);
    }

    GString *out = g_string_new("$6$");
    g_string_append_len(out, salt, (gssize)slen);
    g_string_append_c(out, '$');
    static const int order[21][3] = {
        {0, 21, 42}, {22, 43, 1}, {44, 2, 23}, {3, 24, 45}, {25, 46, 4}, {47, 5, 26}, {6, 27, 48},
        {28, 49, 7}, {50, 8, 29}, {9, 30, 51}, {31, 52, 10}, {53, 11, 32}, {12, 33, 54}, {34, 55, 13},
        {56, 14, 35}, {15, 36, 57}, {37, 58, 16}, {59, 17, 38}, {18, 39, 60}, {40, 61, 19}, {62, 20, 41},
    };
    for (int i = 0; i < 21; i++) put(out, C[order[i][0]], C[order[i][1]], C[order[i][2]], 4);
    put(out, 0, 0, C[63], 2);

    memset(A, 0, sizeof A); memset(B, 0, sizeof B); memset(C, 0, sizeof C);
    memset(DP, 0, sizeof DP); memset(DS, 0, sizeof DS);
    memset(P, 0, klen);
    g_free(P);
    return g_string_free(out, FALSE);
}

char *goonr_sha512_crypt(const char *key)
{
    guint8 rnd[16];
    char salt[17];
    if (fc_random(rnd, sizeof rnd) != 0) return NULL;
    for (int i = 0; i < 16; i++) salt[i] = b64[rnd[i] & 0x3f];   /* 64 | 256: unbiased */
    salt[16] = 0;
    return goonr_sha512_crypt_salt(key, salt);
}
