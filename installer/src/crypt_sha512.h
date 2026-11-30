#ifndef GOONR_CRYPT_SHA512_H
#define GOONR_CRYPT_SHA512_H

/* Returns a newly allocated "$6$<salt>$<hash>" (g_free it), or NULL if the
 * system random generator failed.  Uses a random 16-character salt. */
char *goonr_sha512_crypt(const char *key);
/* Same with a given salt (tests); at most 16 salt characters are used. */
char *goonr_sha512_crypt_salt(const char *key, const char *salt);

#endif
