# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

PREFIX ?= /usr/local
PKG_CONFIG ?= pkg-config
WAYLAND_SCANNER ?= wayland-scanner
PYTEST ?= pytest
WAYLAND_PROTOCOLS_DIR ?= $(shell $(PKG_CONFIG) --variable=pkgdatadir wayland-protocols)
SECURITY_CONTEXT_XML = $(WAYLAND_PROTOCOLS_DIR)/staging/security-context/security-context-v1.xml

CFLAGS ?= -O2 -g
CFLAGS += -std=gnu17 -Wall -Wextra -Wshadow -Wstrict-prototypes -Wmissing-prototypes
CPPFLAGS += -I. $(shell $(PKG_CONFIG) --cflags wayland-client)
LDLIBS += $(shell $(PKG_CONFIG) --libs wayland-client)

# wl-sandbox-proxy-sanitized has its own objects, thus it does not need a
# clean before or after the normal build. Any sanitizer report stops the
# process, and the tests fail on the reports.
SANITIZERS ?= address,undefined
SANITIZER_FLAGS = -fsanitize=$(SANITIZERS) -fno-sanitize-recover=all -fno-omit-frame-pointer
ASAN_OPTIONS ?= detect_leaks=1
UBSAN_OPTIONS ?= print_stacktrace=1

GENERATED = security-context-v1-client-protocol.h security-context-v1-protocol.c

wl-sandbox-proxy: wl-sandbox-proxy.o security-context-v1-protocol.o
	$(CC) $(LDFLAGS) -o $@ $^ $(LDLIBS)

wl-sandbox-proxy.o: wl-sandbox-proxy.c security-context-v1-client-protocol.h

wl-sandbox-proxy-sanitized: wl-sandbox-proxy.sanitized.o security-context-v1-protocol.sanitized.o
	$(CC) $(LDFLAGS) $(SANITIZER_FLAGS) -o $@ $^ $(LDLIBS)

wl-sandbox-proxy.sanitized.o: wl-sandbox-proxy.c security-context-v1-client-protocol.h

%.sanitized.o: %.c
	$(CC) $(CPPFLAGS) $(CFLAGS) $(SANITIZER_FLAGS) -c -o $@ $<

security-context-v1-client-protocol.h: $(SECURITY_CONTEXT_XML)
	$(WAYLAND_SCANNER) client-header $< $@

security-context-v1-protocol.c: $(SECURITY_CONTEXT_XML)
	$(WAYLAND_SCANNER) private-code $< $@

install: wl-sandbox-proxy
	install -D -m 0755 wl-sandbox-proxy $(DESTDIR)$(PREFIX)/bin/wl-sandbox-proxy

check: wl-sandbox-proxy
	WL_SANDBOX_PROXY=$(CURDIR)/wl-sandbox-proxy $(PYTEST) tests

check-sanitizers: wl-sandbox-proxy-sanitized
	ASAN_OPTIONS=$(ASAN_OPTIONS) UBSAN_OPTIONS=$(UBSAN_OPTIONS) \
		WL_SANDBOX_PROXY=$(CURDIR)/wl-sandbox-proxy-sanitized $(PYTEST) tests

clean:
	rm -f wl-sandbox-proxy wl-sandbox-proxy-sanitized *.o $(GENERATED)

.PHONY: install check check-sanitizers clean
