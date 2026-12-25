HIRSEL ?= hirsel
HJQ ?= target/hjq
HJQ_REV := f334382c827f493ea54df36f358c90b5ac0291d7
KOVA := 1a0ea9365aaa1f46d55ded52a994b9f62d01d3c6
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
POLICY := target/exec.policy hjq,jq,kjq
.PHONY: measure prepare conformance sync-hjq sync-fixtures
.DELETE_ON_ERROR:

measure: prepare
	$(HIRSEL) build tool --release --grant 'Exec=$(POLICY)' --grant Args --grant Dir=. --grant Tasks --grant Clock --grant Stdout -o target/compare
	@set -e; dir=$$(mktemp -d target/run.XXXXXXXX); echo "Results in $$dir"; \
	  sha256sum target/bin/hjq target/bin/jq target/bin/kjq cases.json >"$$dir/inputs.sha256"; \
	  $(HIRSEL) --version >"$$dir/compiler"; git -C "$(HJQ)" rev-parse HEAD >"$$dir/revision"; \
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
	  if [ "$$kova_mismatch" = 1 ] || ! (cd target 2>/dev/null && sha256sum -c --status ../fixtures.sha256); then \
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

conformance: sync-hjq
	$(MAKE) -C "$(HJQ)" HIRSEL="$(HIRSEL)" compare

prepare: sync-hjq sync-fixtures
	$(MAKE) -C "$(HJQ)" HIRSEL="$(HIRSEL)" build upstream
	mkdir -p target/bin
	for engine in hjq jq kjq; do rm -f "target/bin/$$engine" && install -m 555 "$(HJQ)/target/bin/$$engine" "target/bin/$$engine"; done
	awk -v path="$$PWD" '{gsub("@ROOT@",path);print}' exec.policy.in >target/exec.policy
