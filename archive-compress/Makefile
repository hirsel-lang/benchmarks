HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
ROUNDS ?= 3
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.ONESHELL:
.PHONY: measure test check
export LC_ALL := C

define timer
run() {
    local label=$$1 start=$$EPOCHREALTIME end
    shift
    "$$@"
    end=$$EPOCHREALTIME
    printf '%s\t%d us\n' "$$label" "$$(( $${end/./} - $${start/./} ))" >&2
}
endef

measure: target/bench
	$(timer)
	test $(ROUNDS) -gt 0
	taskset -pc $(CPU) $$$$ >/dev/null
	umask 022
	work=$$(mktemp -d "$$PWD/target/run.XXXXXXXX")
	trap 'rm -rf "$$work"' EXIT
	cd "$$work"
	mkdir source
	../bench fixture
	echo '053e6c2442e638506058b906be12766a8fb5fa15c789585919f917bafdb89926  mix' | sha256sum -c
	for ((r=0;r<$(ROUNDS);r++)); do
	    mkdir native hirsel
	    (cd source && run tar tar --format=ustar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf ../gnu.tar d*)
	    run h-tar ../bench create source h.tar
	    cmp gnu.tar h.tar
	    run untar tar -xf h.tar -C native
	    run h-untar ../bench extract gnu.tar hirsel
	    diff -qr source native
	    diff -qr source hirsel
	    rm -r native hirsel
	    run zstd zstd -q --single-thread -3 -c mix >c.zst
	    run h-zstd ../bench zstd mix h.zst
	    run unzstd zstd -q --single-thread -dc c.zst >native
	    run h-unzstd ../bench unzstd c.zst hirsel
	    cmp mix native; cmp mix hirsel
	    zstd -q -dc h.zst | cmp mix -
	    ../bench unzstd h.zst hirsel; cmp mix hirsel
	    run gzip gzip -n -6 -c mix >c.gz
	    run h-gzip ../bench gzip mix h.gz
	    run gunzip gzip -dc c.gz >native
	    run h-gunzip ../bench gunzip c.gz hirsel
	    cmp mix native; cmp mix hirsel
	    gzip -dc h.gz | cmp mix -
	    ../bench gunzip h.gz hirsel; cmp mix hirsel
	    rm native hirsel
	done
	test "$$(find source -type f | wc -l)" = 10000
	echo "33f8517545dd994dfe7ca24c8e88d68c6e887ba50f1bcc40090c8953fde85309  h.tar" | sha256sum -c
	wc -c mix *.zst *.gz

target/bench: main.hirsel hirsel.hdata hirsel.lock
	mkdir -p target
	$(HIRSEL) build . --locked --release --grant Args --grant Dir=. -o $@

test:
	$(HIRSEL) test . --all --locked --grant Dir=.

check: test
