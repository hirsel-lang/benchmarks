SUITE := jq
FIXTURES := events.ndjson array15m.json
JAQ ?= $(shell command -v jaq)
BASE_ENGINES := hjq jq kjq bjq
ENGINES = $(BASE_ENGINES) $(if $(JAQ),jaq) $(FTL)
HJQ ?= target/hjq
HJQ_REV := 6cb3e65d93ede9f3a0ab6a4bf750e938e6ddf3fa
SOURCE := $(HJQ)
REV := $(HJQ_REV)
NATIVE_BIN := target/bin/hjq
UPSTREAM := upstream
PEER_BIN := $(BJQ)
PEER_VERSION := 0.1.2
PEER_SHA := 8757312032b4f1be78102a0773683cab7369937d70bacd451622c1c1d7fa939e
KOVA := 1a0ea9365aaa1f46d55ded52a994b9f62d01d3c6
include ../cli/compare.mk

.PHONY: conformance refs
prepare conformance: refs
refs: peers
	install -m 555 "$(HJQ)/target/bin/jq" "$(HJQ)/target/bin/kjq" target/bin/
ifneq ($(JAQ),)
	install -m 555 "$(JAQ)" target/bin/jaq
endif

sync-fixtures:
	@set -e; \
	  kova_mismatch=0; \
	  if [ -d target/kova/.git ] && [ "$$(git -C target/kova rev-parse HEAD 2>/dev/null)" != "$(KOVA)" ]; then kova_mismatch=1; fi; \
	  if [ "$$kova_mismatch" = 1 ] || ! (cd target 2>/dev/null && sha256sum --status -c ../fixtures.sha256); then \
	    if [ ! -d target/kova/.git ]; then rm -rf target/kova && mkdir -p target/kova && git init -q target/kova; fi; \
	    if [ "$$(git -C target/kova rev-parse HEAD 2>/dev/null)" != "$(KOVA)" ] || [ ! -f target/kova/bench/build_vs_run/checks.py ]; then \
	      { git -C target/kova cat-file -e "$(KOVA)^{commit}" 2>/dev/null || git -C target/kova fetch -q --depth=1 https://github.com/kovalang-org/kova.git "$(KOVA)"; } && \
	      git -C target/kova checkout -q --force --detach "$(KOVA)" && \
	      git -C target/kova clean -qfd; \
	    fi; \
	    mkdir -p target/inputs; \
	    (cd target && PYTHONPATH=kova/bench python3 -B -c 'from build_vs_run.checks import filters,Path; filters(Path.cwd()/"inputs")'); \
	  fi; \
	  cd target && sha256sum -c ../fixtures.sha256

conformance: ENGINES := $(BASE_ENGINES)
conformance:
	@set -eu; dir=$$(mktemp -d target/conformance.XXXXXXXX); echo "Results in $$dir"; \
	  $(receipt); failed=0; for engine in $(ENGINES); do \
	    for mode in values strict; do \
	      if [ "$$mode" = values ]; then flag=--values; total=879; else flag=--no-known; total=881; fi; \
	      log="$$dir/$$engine.$$mode"; \
	      python3 -B "$(HJQ)/target/kjq/tools/conformance" --jobs 4 --list --show 0 "$$flag" \
	        "$(abspath target/bin)/$$engine" >"$$log" 2>&1 || failed=1; \
	      printf '%-5s %-7s ' "$$engine" "$$mode"; tail -1 "$$log"; \
	      grep -qx "total: $$total of $$total pass" "$$log" || failed=1; \
	    done; \
	  done; exit $$failed
