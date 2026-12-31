HIRSEL ?= hirsel
DUCKDB ?= duckdb
SOURCES ?= .

.PHONY: check profile build instrument

check: build
profile: instrument

check profile:
	@set -eu; \
	run=$$(mktemp -d "target/$@.XXXXXXXX"); \
	echo "Results in $$run"; \
	cd "$$run"; \
	if test "$@" = profile; then \
	  $(HIRSEL) prof exec ../sales-tasks --tasks --debug .. --source-root "$(abspath $(SOURCES))" --out sales.hprof > result.csv; \
	  $(HIRSEL) prof tail sales.hprof --limit 12 > tasks.json; \
	else \
	  /usr/bin/time -v -o process.time ../sales > result.csv; \
	fi; \
	$(DUCKDB) -no-agent -csv -bail < ../../oracle.sql > oracle.csv; \
	cat oracle.csv

build:
	mkdir -p target
	$(HIRSEL) build . --locked --release -o target/sales

instrument:
	mkdir -p target
	$(HIRSEL) build . --locked --release --runtime @prof-tasks --report-frames --json -o target/sales-tasks > target/frames.json
