SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.ONESHELL:
.PHONY: check measure

PORT ?= 28480
# make measure: the server's CPU, and the generator's CPUs on other physical cores
SERVER_CPU ?= 0
LOAD_CPUS ?= 2-7
ROUNDS ?= 5

HIRSEL := target/hirsel/hirsel
TOOL := target/http-bench

check: $(TOOL)
	$(TOOL) check $(PORT)

measure: $(TOOL)
	taskset -c $(LOAD_CPUS) $(TOOL) measure $(PORT) $(ROUNDS) $(SERVER_CPU) "$$(taskset -c $(LOAD_CPUS) nproc)" $(LOAD_CPUS)

$(TOOL): $(HIRSEL) $(wildcard tool/*)
	$(HIRSEL) build --release tool --grant Exec=host -o $@

$(HIRSEL): pins.json
	mkdir -p target/hirsel
	curl -fsSL --retry 3 "$$(jq -r .hirsel.url pins.json)" -o target/hirsel.tar.gz
	echo "$$(jq -r .hirsel.sha256 pins.json)  target/hirsel.tar.gz" | sha256sum --check --quiet
	tar -xzf target/hirsel.tar.gz -C target/hirsel
	touch $@
