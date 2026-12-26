HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
SUITES := wc sort fd sd du awk csv loc bat hash grep sed fzf jq diff toml md ps

.PHONY: measure
measure:
	mkdir -p target
	$(HIRSEL) build . --release --dir target --grant Args --grant Stdout -o target/report
	@set -e; run=$$(mktemp -d target/run.XXXXXXXX); failed=0; \
	  for suite in $(SUITES); do \
	    $(MAKE) -C ../$$suite measure CPU="$(CPU)" FILTER=@suite SUMMARY="$$PWD/$$run/$$suite.tsv" || failed=1; \
	  done; \
	  target/report "$${run#target/}" "$(CPU)" $(SUITES) >"$$run/comparison.md"; \
	  echo "Results in $$run/comparison.md"; head -n 50 "$$run/comparison.md"; exit $$failed
