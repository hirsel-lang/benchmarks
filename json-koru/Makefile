SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
HIRSEL ?= hirsel
GO ?= go
OUT ?= target
.PHONY: check build verify
check: build
	$(MAKE) verify OUT="$(OUT)"
build:
	mkdir -p "$(OUT)"
	"$(HIRSEL)" build . --locked --release --local -o "$(OUT)/hirsel"
	"$(GO)" build -trimpath -o "$(OUT)/go" peer.go
verify:
	sha256sum -c inputs.sha256
	for e in hirsel go; do
		program="$(OUT)/$$e"
		{
			for f in doc left24 right24 prose; do
				for mode in recognize tokens dom; do
					"$$program" "$$mode" "data/$$f.json" check
				done
			done
			"$$program" partial data/doc.json check
			"$$program" partial data/partial-reordered.json check
			"$$program" full data/uniform.json check
			"$$program" full data/reordered.json check
		} > "$(OUT)/$$e.txt"
		cmp expected.txt "$(OUT)/$$e.txt"
		for mode in recognize tokens dom partial full; do
			bad="invalid bad-tail"
			if [[ $$mode == partial || $$mode == full ]]; then bad="$$bad wrong-type"; fi
			for f in $$bad; do
				rc=0
				"$$program" "$$mode" "data/$$f.json" check >"$(OUT)/reject.out" 2>"$(OUT)/reject.err" || rc=$$?
				test $$rc -eq 1 && test ! -s "$(OUT)/reject.out" && grep -q 'invalid' "$(OUT)/reject.err" || exit 1
			done
		done
		echo "$$e matched all 16 answers and rejected all 12 invalid cases"
	done
