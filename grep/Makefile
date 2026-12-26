SUITE := grep
FIXTURES := log50m.txt tree
ENGINES = hgrep bgrep rg $(FTL)
HGREP ?= target/hgrep
HGREP_REV := 2e824f11b5efa4c7e5a8f3a300b4302d0ef8e0c7
SOURCE := $(HGREP)
REV := $(HGREP_REV)
NATIVE_BIN := target/hgrep
PEER_BIN := $(BGREP)
PEER_VERSION := 0.1.9
PEER_SHA := 329abdc0d96467cb97d56cbfdc4f8c64dff051c97ae284deccbf1e81ac6d37fb
RG := ripgrep-15.1.0-x86_64-unknown-linux-musl
RG_SHA := 1c9297be4a084eea7ecaedf93eb03d058d6faae29bbc57ecdaf5063921491599
SQLITE := sqlite-amalgamation-3500400
SQLITE_SHA := 1d3049dd0f830a025a53105fc79fd2ab9431aea99e137809d064d8ee8356b032
include ../cli/compare.mk

target/$(RG).tar.gz:
	mkdir -p target
	curl -fsSL "https://github.com/BurntSushi/ripgrep/releases/download/15.1.0/$(RG).tar.gz" -o $@

target/$(SQLITE).zip:
	mkdir -p target
	curl -fsSL "https://www.sqlite.org/2025/$(SQLITE).zip" -o $@

.PHONY: ripgrep
prepare: ripgrep
ripgrep: target/$(RG).tar.gz
	echo "$(RG_SHA)  $<" | sha256sum -c
	mkdir -p target/bin
	tar -xzf $< --strip-components=1 -C target/bin $(RG)/rg
	chmod 555 target/bin/rg

sync-fixtures: target/$(SQLITE).zip
	echo "$(SQLITE_SHA)  $<" | sha256sum -c
	python3 -m zipfile -e $< target
	$(HIRSEL) build fixtures --release --dir target -o target/generate
	target/generate
	cp target/$(SQLITE)/sqlite3.c target/inputs/
	cd target && find inputs -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum >fixtures.sha256
	cd target && sha256sum -c ../fixtures.sha256
