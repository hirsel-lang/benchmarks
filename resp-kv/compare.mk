HIRSEL ?= hirsel
SERVER_CPU ?= 2
LOAD_CPUS ?= 8,10
UPSTREAM_CPU ?= 0
CC ?= cc
CFLAGS ?= -O3 -Wall -Wextra
NET = Listen 127.0.0.1/32 $(PORT)-$(PORT)$(EXTRA_NET)
TEST_NET ?= Listen 127.0.0.1/32 0-65535;Connect 127.0.0.1/32 0-65535
TEST_GRANTS ?= --grant Clock --grant Tasks

.PHONY: build test check bench
build: target/server target/load $(PEER)

test:
	$(HIRSEL) test . --all --locked --grant 'Net=$(TEST_NET)' $(TEST_GRANTS)

target/server: main.hirsel hirsel.hdata hirsel.lock Makefile ../resp-kv/compare.mk
	mkdir -p target
	$(HIRSEL) build --release --locked . --grant 'Net=$(NET)' $(GRANTS) -o $@

target/load: load.c ../resp-kv/driver.h Makefile ../resp-kv/compare.mk
	mkdir -p target
	$(CC) $(CPPFLAGS) $(CFLAGS) $< $(LDFLAGS) -pthread $(LIBS) -o $@

target/peer: peer.c Makefile ../resp-kv/compare.mk
	mkdir -p target
	$(CC) $(CPPFLAGS) $(CFLAGS) $< $(LDFLAGS) $(PEER_LIBS) -o $@

check: test build
	taskset -c $(LOAD_CPUS) target/load check $(SERVER_CPU) $(UPSTREAM_CPU)

bench: build
	taskset -c $(LOAD_CPUS) target/load bench $(SERVER_CPU) $(UPSTREAM_CPU)
