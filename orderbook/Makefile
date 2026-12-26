HIRSEL ?= hirsel
CPU ?= 25
.ONESHELL:
.SHELLFLAGS := -eu -c
.PHONY: build check test bench
build: target/hirsel target/cpp

target/hirsel: main.hirsel hirsel.hdata hirsel.lock
	mkdir -p target
	$(HIRSEL) build . --release -o $@

target/cpp: peer.cpp
	mkdir -p target
	$(CXX) -O3 -march=native -Wall -Wextra $< -lcrypto -o $@

test:
	$(HIRSEL) test . --all --locked

check: build test
	@for peer in cpp hirsel; do
	  taskset -c $(CPU) target/$$peer check > target/$$peer.check
	  cmp target/$$peer.check expected.txt
	done
	tee < target/hirsel.check

bench: check
	@echo 'mode peer trades volume sha256 ns peak_KiB p50 p99 p99.9 p99.99' > target/results.tmp
	for mode in stream sample clock; do
	  arg=$$mode
	  if [ $$mode = sample ]; then arg=; fi
	  for peer in cpp hirsel hirsel cpp cpp hirsel; do
	    taskset -c $(CPU) /usr/bin/time -f %M -o target/rss target/$$peer $$arg > target/out
	    read count volume sha ns tail < target/out
	    if [ $$mode != clock ]; then
	      echo "$$count $$volume $$sha" | cmp - expected.txt
	    fi
	    read rss < target/rss
	    if [ $$mode = stream ]; then tail="- - - -"; else
	      echo "$$tail" | grep -Eq '^[0-9]+ [0-9]+ [0-9]+ [0-9]+$$'
	    fi
	    echo "$$mode $$peer $$count $$volume $$sha $$ns $$rss $$tail" >> target/results.tmp
	  done
	done
	mv target/results.tmp target/results.txt
	echo 'peer p99.99 add slow cancel slow modify slow sweep0-1 slow sweep2+ slow' > target/tail.tmp
	for peer in cpp hirsel; do
	  taskset -c $(CPU) target/$$peer diagnose > target/out
	  read count volume sha ns tail < target/out
	  echo "$$count $$volume $$sha" | cmp - expected.txt
	  echo "$$peer $$tail" >> target/tail.tmp
	done
	awk 'NR>1 {if (NF!=12 || $$3+$$5+$$7+$$9+$$11!=10000000) exit 1}' target/tail.tmp
	mv target/tail.tmp target/tail.txt
