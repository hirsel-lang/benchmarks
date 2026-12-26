HIRSEL ?= hirsel
SERVER_CPU ?= 2
LOAD_CPUS ?= 8,10
UPSTREAM_CPU ?= 0
CC ?= cc
CFLAGS ?= -O3 -Wall -Wextra
NET = Listen 127.0.0.1/32 $(PORT)-$(PORT)$(EXTRA_NET)

.PHONY: build check bench
build: target/server target/load $(PEER)

target/server: main.hirsel hirsel.hdata hirsel.lock Makefile ../resp-kv/compare.mk
	mkdir -p target
	$(HIRSEL) build --release --locked . --grant 'Net=$(NET)' $(GRANTS) -o $@

target/load: load.c ../resp-kv/driver.h Makefile ../resp-kv/compare.mk
	mkdir -p target
	$(CC) $(CPPFLAGS) $(CFLAGS) $< $(LDFLAGS) -pthread $(LIBS) -o $@

target/peer: peer.c Makefile ../resp-kv/compare.mk
	mkdir -p target
	$(CC) $(CPPFLAGS) $(CFLAGS) $< $(LDFLAGS) $(PEER_LIBS) -o $@

check bench: build
	taskset -c $(LOAD_CPUS) target/load $@ $(SERVER_CPU) $(UPSTREAM_CPU)
