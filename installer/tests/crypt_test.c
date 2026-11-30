/* Prints goonr_sha512_crypt_salt(argv[1], argv[2]). */
#include <stdio.h>
#include <glib.h>
#include "../src/crypt_sha512.h"
int main(int argc, char **argv)
{
    if (argc != 3) return 2;
    char *h = goonr_sha512_crypt_salt(argv[1], argv[2]);
    puts(h);
    g_free(h);
    return 0;
}
