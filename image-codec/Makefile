SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
HIRSEL ?= hirsel
CPU ?= 25
PNG ?= -lpng
PIN = taskset -c $(CPU)
.PHONY: measure check test

measure: target/peer target/hirsel
	@cd target
	$(PIN) ./peer > c.ns
	cd ..
	$(PIN) target/hirsel > target/hirsel.ns
	cd target
	$(PIN) ./peer verify
	for i in {0..3}; do cmp $$i.half $$i.hirsel.half; done
	sha256sum [0-3].rgba [0-3].qoi [0-3].half > pixels.sha256
	cmp pixels.sha256 ../expected.sha256
	paste hirsel.ns c.ns | awk 'BEGIN{print "stage Hirsel-ms MPix/s C-ms MPix/s"} NF!=4 || $$1!=$$3 || $$2<=0 || $$4<=0{exit 1} END{if(NR!=5)exit 1} {printf "%s %.3f %.2f %.3f %.2f\n",$$1,$$2/1e6,8294400000/$$2,$$4/1e6,8294400000/$$4}'

test:
	$(HIRSEL) test . --all --locked

check: measure test

target/peer: peer.c qoi.h Makefile
	mkdir -p target
	$(CC) $(CPPFLAGS) -O3 -march=native -Wall -Wextra peer.c -o $@ $(PNG)

target/hirsel: main.hirsel hirsel.hdata hirsel.lock Makefile
	mkdir -p target
	$(HIRSEL) build . --locked --release --dir target --grant Tasks --grant Clock --grant Stdout -o $@
