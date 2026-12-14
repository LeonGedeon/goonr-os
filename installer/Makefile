# Native (Linux) development build: make && make test
CC      ?= gcc
CFLAGS  ?= -O2 -g
WARN    := -std=c11 -Wall -Wextra -Werror -D_GNU_SOURCE
GTK     := $(shell pkg-config --cflags --libs gtk+-3.0)
B       := build

all: $(B)/goonr-installer $(B)/goonr-flash-helper

$(B)/resources.c: data/goonr-installer.gresource.xml data/goonr-installer.png
	@mkdir -p $(B)
	glib-compile-resources --sourcedir=data --generate-source --target=$@ $<

$(B)/goonr-installer: src/main.c src/flashcore.c src/bdev_linux.c src/crypt_sha512.c src/devices_common.c src/devices_linux.c $(B)/resources.c src/*.h
	$(CC) $(CFLAGS) $(WARN) -Wno-unused-parameter -o $@ src/main.c src/flashcore.c src/bdev_linux.c src/crypt_sha512.c src/devices_common.c src/devices_linux.c $(B)/resources.c $(GTK)

# Static: it is copied out of the AppImage and run by pkexec/sudo with a clean environment.
$(B)/goonr-flash-helper: src/helper_main.c src/flashcore.c src/bdev_linux.c src/*.h
	@mkdir -p $(B)
	$(CC) $(CFLAGS) $(WARN) -static -o $@ src/helper_main.c src/flashcore.c src/bdev_linux.c

$(B)/crypt_test: tests/crypt_test.c src/crypt_sha512.c src/bdev_linux.c
	$(CC) $(CFLAGS) $(WARN) -o $@ $^ $(shell pkg-config --cflags --libs glib-2.0)

test: all $(B)/crypt_test
	tests/test-installer.sh

# Runs dist/GoonR-OS-Installer-$(ARCH).AppImage in containers of several distros.
ARCH ?= x86_64
test-appimage:
	ARCH=$(ARCH) tests/test-appimage.sh

clean:
	rm -rf $(B)

.PHONY: all test test-appimage clean
