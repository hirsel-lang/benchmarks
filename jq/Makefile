HIRSEL ?= hirsel
HJQ ?= target/hjq
HJQ_REV := cb3c84d85bf50beec6d09f14c684714364567ad0
BjqArchive := bjq-0.1.2-linux-x64.tar.gz
BjqSHA := 8757312032b4f1be78102a0773683cab7369937d70bacd451622c1c1d7fa939e
KOVA := 1a0ea9365aaa1f46d55ded52a994b9f62d01d3c6
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
ENGINES := hjq jq kjq bjq
comma := ,
space := $(subst ,, )
POLICY := target/exec.policy $(subst $(space),$(comma),$(ENGINES))
.PHONY: measure prepare conformance sync-hjq sync-fixtures peers
.DELETE_ON_ERROR:

define receipt
sha256sum $(addprefix target/bin/,$(ENGINES)) >"$$dir/inputs.sha256"; \
for engine in $(ENGINES); do printf '%s\t' "$$engine"; "target/bin/$$engine" --version; done >"$$dir/versions"; \
$(HIRSEL) --version >"$$dir/compiler"; git -C "$(HJQ)" rev-parse HEAD >"$$dir/revision"
endef

measure: prepare
	$(HIRSEL) build tool --release --grant 'Exec=$(POLICY)' --grant Args --grant Dir=. --grant Tasks --grant Clock --grant Stdout -o target/compare
	@set -e; dir=$$(mktemp -d target/run.XXXXXXXX); echo "Results in $$dir"; \
	  $(receipt); sha256sum cases.json target/compare >>"$$dir/inputs.sha256"; \
	  echo "$(CPU)" >"$$dir/cpu"; \
	  taskset -c "$(CPU)" target/compare '--hirsel-exec=$(POLICY)' "$$dir" $(if $(FILTER),"$(FILTER)") >"$$dir/results.tsv" || status=$$?; \
	  if [ -f "$$dir/summary.tsv" ]; then head -n 39 "$$dir/summary.tsv"; fi; exit $${status:-0}

sync-hjq:
	@if [ "$(HJQ)" = "target/hjq" ]; then \
	  if [ ! -d target/hjq/.git ]; then mkdir -p target/hjq && git init -q target/hjq; fi; \
	  if [ "$$(git -C target/hjq rev-parse HEAD 2>/dev/null)" != "$(HJQ_REV)" ] || [ ! -f target/hjq/Makefile ] || ! git -C target/hjq diff --quiet; then \
	    { git -C target/hjq cat-file -e "$(HJQ_REV)^{commit}" 2>/dev/null || git -C target/hjq fetch -q --depth=1 https://github.com/hirsel-lang/hjq.git "$(HJQ_REV)"; } && \
	    git -C target/hjq checkout -q --force --detach "$(HJQ_REV)" && \
	    git -C target/hjq clean -qfd; \
	  fi; \
	else \
	  test -f "$(HJQ)/Makefile"; \
	fi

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

conformance: peers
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

target/$(BjqArchive):
	mkdir -p target
	curl -fsSL "https://anoma.ly/release/bjq/files/$(BjqSHA)/$(BjqArchive)" -o $@

peers: sync-hjq $(if $(BJQ),,target/$(BjqArchive))
	$(MAKE) -C "$(HJQ)" HIRSEL="$(HIRSEL)" build upstream
	mkdir -p target/bin
	set -e; for engine in hjq jq kjq; do install -m 555 "$(HJQ)/target/bin/$$engine" "target/bin/$$engine"; done
ifneq ($(BJQ),)
	install -m 555 "$(BJQ)" target/bin/bjq
else
	echo "$(BjqSHA)  target/$(BjqArchive)" | sha256sum -c
	tar -xzf target/$(BjqArchive) -C target/bin bjq
	chmod 555 target/bin/bjq
endif

prepare: peers sync-fixtures
	awk -v path="$$PWD" '{gsub("@ROOT@",path);print}' exec.policy.in >target/exec.policy
