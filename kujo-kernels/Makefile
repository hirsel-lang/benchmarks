SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
OUT ?= target
HIRSEL ?= hirsel
GO ?= $(shell command -v go || echo "$(HOME)/.local/go/bin/go")
.PHONY: build check
build:
	mkdir -p "$(OUT)"
	cp hirsel.hdata hirsel.lock main.hirsel laws.hirsel "$(OUT)/"
	cp -a data "$(OUT)/data"
	(cd "$(OUT)" && "$(HIRSEL)" build . --locked --release -o hirsel)
	"$(GO)" build -trimpath -o "$(OUT)/go" peer.go
	"$(OUT)/go" prepare > "$(OUT)/payload.json"
	(cd "$(OUT)" && echo '3e902759134b5aea659e3c8204569a7fd767aaf81e6aa6afe8815b2c10f4c156  payload.json' | sha256sum -c -)
	for engine in hirsel go; do
		program="$(OUT)/$$engine"
		for item in empty:0 nested:3 escaped:1; do
			path=data/$${item%:*}.json
			expect=$$(printf '{"answer":%s,"work":%s}' "$${item#*:}" "$$(wc -c < "$$path")")
			test "$$("$$program" json-count "$$path")" = "$$expect"
		done
		for file in bad-tail invalid object; do
			rc=0
			"$$program" json-count "data/$$file.json" > "$(OUT)/reject.out" 2> "$(OUT)/reject.err" || rc=$$?
			test $$rc -eq 1 && test ! -s "$(OUT)/reject.out" && grep -q 'invalid' "$(OUT)/reject.err" || exit 1
		done
		echo "$$engine matched three array fixtures and rejected three invalid inputs"
	done
check: build
	cd "$(OUT)"
	for engine in hirsel go; do
		while read -r row answer work; do
			extra=()
			if [[ $$row == json-count ]]; then extra=(payload.json); fi
			result=$$("./$$engine" "$$row" "$${extra[@]}")
			echo "$$engine $$row $$result"
			test "$$result" = "$$(printf '{"answer":%s,"work":%s}' "$$answer" "$$work")"
		done < "$(CURDIR)/expected.txt"
	done
