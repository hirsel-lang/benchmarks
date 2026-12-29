HIRSEL ?= $(shell if [ -x "$$HOME/.cache/hirsel/compiler-kit/hirsel" ]; then echo "$$HOME/.cache/hirsel/compiler-kit/hirsel"; else echo hirsel; fi)
TARGET_CPU ?= x86-64-v3
CC ?= clang
CXX ?= g++
RUSTC ?= rustc
THREADS ?= $(shell nproc 2>/dev/null || echo 4)
HIRSEL_BIN ?= target/hirsel

ifeq ($(origin CC),default)
CC := clang
endif

.PHONY: test build build-peers verify race clean

test:
	"$(HIRSEL)" test . --all --locked --local

build:
	mkdir -p "$(dir $(HIRSEL_BIN))"
	"$(HIRSEL)" build . --release --target-cpu "$(TARGET_CPU)" --locked --offline --local -o "$(HIRSEL_BIN)"

build-peers:
	mkdir -p target
	$(CC) -O3 -DNDEBUG -march=$(TARGET_CPU) -std=c17 -pthread -Wall -Wextra -Werror reference/primes.c -o target/c
	$(CXX) -O3 -DNDEBUG -march=$(TARGET_CPU) -std=c++20 -pthread -Wall -Wextra -Werror reference/primes.cpp -o target/cpp
	$(RUSTC) -C opt-level=3 -C target-cpu=$(TARGET_CPU) reference/primes.rs -o target/rust

verify: build build-peers
	mkdir -p target
	"$(HIRSEL_BIN)" check > target/check.hirsel
	./target/c check > target/check.c
	./target/cpp check > target/check.cpp
	./target/rust check > target/check.rust
	diff -u target/check.c target/check.hirsel
	diff -u target/check.c target/check.cpp
	diff -u target/check.c target/check.rust
	cat target/check.hirsel

race: build build-peers
	./target/hirsel --all --threads "$(THREADS)"
	./target/c --all --threads "$(THREADS)"
	./target/cpp --all --threads "$(THREADS)"
	./target/rust --all --threads "$(THREADS)"

clean:
	rm -rf target
