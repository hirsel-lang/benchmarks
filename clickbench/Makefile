HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/{split($$2,n,/[-,]/); print n[1]}' /proc/self/status)
THREADS ?= 1
WORKSPACE_MIB ?= 64
DUCKDB_MEMORY ?= 4GB
CLICKHOUSE_MEMORY ?= 4G
QUERY ?= all
HITS ?= target/hits.parquet
PAIRS ?= 3
NAME ?= run
OUT := target/$(NAME)
RUNS ?= $(NAME)
PORTABLE ?=
NATIVE ?= target/hirsel
DUCKDB := duckdb-shared-libs-linux-amd64.tar.gz
CLICKHOUSE := clickhouse-common-static-26.12.14.7
SQL := https://raw.githubusercontent.com/ClickHouse/ClickBench/6a24dbfc49a683e588ee3603e7fd02dc91509a69/duckdb/queries.sql

.DEFAULT_GOAL := check
.PHONY: check test native peer clickhouse inputs fixture differential measure full-data study report report-tool report-profile report-test report-check sweep-plan sweep-case
.DELETE_ON_ERROR:
.NOTPARALLEL:

include capture.mk compile.mk

check: test differential

test:
	$(HIRSEL) test . --locked --grant Fs

target:
	mkdir -p $@

native: | target
	$(HIRSEL) build . --locked --release --report-phases -o $(NATIVE) >target/build.log 2>&1 || { cat target/build.log >&2; exit 1; }

target/queries.sql: | target
	curl -fsSL --retry 3 "$(SQL)" -o $@

target/$(DUCKDB): | target
	curl -fsSL --retry 3 "https://github.com/duckdb/duckdb/releases/download/v2.0.1/$(DUCKDB)" -o $@

target/$(CLICKHOUSE)-amd64.tgz: | target
	curl -fsSL --retry 3 "https://github.com/ClickHouse/ClickHouse/releases/download/v26.12.14.7-stable/$(@F)" -o $@

inputs: target/queries.sql target/$(DUCKDB)
	cd target && sha256sum --quiet --ignore-missing -c ../reference/inputs.sha256

peer: inputs
	tar -C target -xzf target/$(DUCKDB) duckdb.h libduckdb.so
	$(CXX) $(CPPFLAGS) -std=c++17 -Wall -Wextra -O3 -Itarget peer.cpp -Ltarget -lduckdb -Wl,-rpath,'$$ORIGIN' -o target/duckdb

clickhouse: target/$(CLICKHOUSE)-amd64.tgz inputs
	tar -C target -xzf $< --strip-components=3 $(CLICKHOUSE)/usr/bin/clickhouse

fixture: native
	$(NATIVE) generate
	sha256sum --quiet -c reference/fixture.sha256

# Pure-Hirsel controlled cardinality/skew planning and generation. The normal
# measure target remains the paired runner and exact DuckDB oracle.
sweep-plan: native | target
	mkdir -p "$(OUT)"
	$(NATIVE) sweep-plan "$(OUT)/plan.json" "$(LIMIT)"

sweep-case: native | target
	test -n "$(CARDINALITY)"; test -n "$(ZIPF)"; test -n "$(NULL_RATE)"; test -n "$(WIDTH)"; test -n "$(LAYOUT)"
	mkdir -p "$(OUT)"
	$(NATIVE) sweep-generate "$(OUT)/input.parquet" "$(ROWS)" "$(GROUP)" "$(CARDINALITY)" "$(ZIPF)" "$(NULL_RATE)" "$(WIDTH)" "$(LAYOUT)"

# The only target that downloads the real dataset. Check existing files as well.
full-data: | target
	mkdir -p target/hits
	cd target && set -eu; while read -r hash path; do \
	  if ! test -f "$$path"; then \
	    curl -fsSL --retry 4 "https://datasets.clickhouse.com/hits_compatible/athena_partitioned/$${path##*/}" -o "$$path.part"; \
	    printf '%s  %s\n' "$$hash" "$$path.part" | sha256sum --quiet -c -; \
	    mv "$$path.part" "$$path"; \
	  fi; \
	done < ../reference/hits.sha256; sha256sum --quiet -c ../reference/hits.sha256; \
	  set -- hits/hits_*.parquet; test "$$#" -eq 100

# Change row-group boundaries, split the input and force disk runs.
differential: native peer
	@set -eu; dir=$$(mktemp -d target/cases.XXXXXXXX); \
	for tuple in '0 3 0' '1 1 0' '1023 17 1000005' '32768 4096 23' '250000 32768 0'; do \
	  set -- $$tuple; prefix="$$dir/$$1"; file="$$prefix.parquet"; \
	  $(NATIVE) generate "$$file" "$$1" "$$2" "$$3"; \
	  target/duckdb answers "$$file" > "$$prefix.expected"; \
	  for width in 1 4; do \
	    $(NATIVE) "$$file" all $$width 1 "$$prefix.$$width.csv" > "$$prefix.$$width"; \
	    cut -d' ' -f1,3- "$$prefix.$$width" | cmp "$$prefix.expected" -; \
	  done; \
	  test "$$(wc -l < "$$prefix.expected")" -eq 43; \
	  sha256sum "$$prefix.expected"; \
	done; \
	awk -F, 'NR > 1 && $$8 > 0 {spilled++} END {exit !spilled}' "$$dir/250000.4.csv"; \
	$(NATIVE) generate "$$dir/part-0.parquet" 32768 4096 23; \
	$(NATIVE) generate "$$dir/part-1.parquet" 32767 16384 32791; \
	$(NATIVE) generate "$$dir/whole.parquet" 65535 1024 23; \
	target/duckdb answers "$$dir/whole.parquet" > "$$dir/whole.expected"; \
	target/duckdb answers "$$dir/part-*.parquet" > "$$dir/parts.expected"; \
	cmp "$$dir/whole.expected" "$$dir/parts.expected"; \
	$(NATIVE) "$$dir/part-*.parquet" all 4 1 "$$dir/parts.csv" > "$$dir/parts"; \
	cut -d' ' -f1,3- "$$dir/parts" | cmp "$$dir/whole.expected" -; \
	sha256sum "$$dir/whole.expected"; \
	echo "43 queries matched across worker counts, row groups and files"

ifeq ($(HITS),target/hits.parquet)
measure capture: fixture
else
measure capture: native
endif

# Keep the root manifest and lock first. A local library edit can change the
# binary without changing the lock. Copy and hash the same workspace files.
define workspace_sources
	names="$(1)/source.names"; \
	find . \( -name target -o -name .git \) -prune -o \
	  \( -name '*.hirsel' -o -name hirsel.hdata -o -name hirsel.lock \) \
	  ! -path ./hirsel.hdata ! -path ./hirsel.lock -type f -printf '%P\0' > "$$names.unsorted"; \
	printf '%s\0' hirsel.hdata hirsel.lock > "$$names"; \
	LC_ALL=C sort -z "$$names.unsorted" >> "$$names"; \
	rm -- "$$names.unsorted"
endef

define identity
	{ date -u; hostname; uname -smr; uptime; lscpu | grep -E '^Model name|^Thread\(s\) per core'; \
	  $(HIRSEL) --version; } > "$$sink/host.txt"; \
	printf 'input=%s\ncpu=%s\nthreads=%s\nworkspace_mib=%s\nduckdb_memory=%s\nclickhouse_memory=%s\nquery=%s\n' \
	  "$(HITS)" "$(CPU)" "$(THREADS)" "$(WORKSPACE_MIB)" "$(DUCKDB_MEMORY)" "$(CLICKHOUSE_MEMORY)" "$(QUERY)" > "$$sink/settings.txt"; \
	$(call workspace_sources,$$sink); \
	xargs -0 sha256sum -- < "$$names" > "$$sink/source.sha256"; \
	rm -- "$$names"; \
	case "$(HITS)" in \
	  'target/hits/hits_*.parquet') \
	    (cd target && sha256sum --quiet -c ../reference/hits.sha256 && set -- hits/hits_*.parquet && test "$$#" -eq 100); \
	    cp reference/hits.sha256 "$$sink/input.sha256" ;; \
	  *) pattern="$(HITS)"; (IFS=; set -- $$pattern; sha256sum -- "$$@") > "$$sink/input.sha256" ;; \
	esac
endef

# The table takes its columns from the files. Only the two time fields change type.
define clickhouse_sql
	{ target/clickhouse local --schema_inference_make_columns_nullable 0 \
	    --query "DESCRIBE file('$(abspath $(HITS))', Parquet)" | awk -F'\t' '\
	      $$1=="EventDate" {$$2="Date"} $$1=="EventTime" {$$2="DateTime"} \
	      {printf "%s%s %s", (NR==1 ? "CREATE TABLE hits (" : ", "), $$1, $$2}'; \
	  echo ") ENGINE = File(Parquet, '$(abspath $(HITS))');"; \
	  sed -f clickhouse.sed target/queries.sql | sed -n "$(QUERY:all=)p"; \
	} > "$(OUT)/clickhouse.sql"
endef

# The first time is the table's. The others pair up with the answers.
define clickhouse_lines
	awk -v q="$(QUERY)" 'NR==FNR {ns[NR-1]=sprintf("%.0f",$$1*1e9); next} \
	  {id=q=="all"?FNR:q} id<=7 || id==21 || id==30 {sub(/[|]$$/,"")} {print id, ns[FNR], $$0}'
endef

# Each process emits one complete line per query. Never reuse an earlier arm.
measure: peer clickhouse
	@set -eu; export LC_ALL=C; \
	test "$(PAIRS)" -ge 1; mkdir -p "$(OUT)"; sink="$(OUT)"; \
	test ! -e "$$sink/samples.csv" || { echo "Use a new NAME to keep measurements separate" >&2; exit 1; }; \
	expected=""; if test "$(QUERY)" = all; then \
	  case "$(HITS)" in \
	    target/hits.parquet) expected=fixture ;; \
	    'target/hits/hits_*.parquet') expected=full ;; \
	  esac; \
	fi; \
	$(identity); \
	printf 'pairs=%s\n' "$(PAIRS)" >> "$(OUT)/settings.txt"; \
	sha256sum $(NATIVE) target/duckdb target/libduckdb.so target/queries.sql hirsel.lock target/clickhouse > "$(OUT)/build.sha256"; \
	$(clickhouse_sql); newline=$$(printf '\n.'); newline=$${newline%.}; \
	echo 'engine,pair,qid,ns' > "$(OUT)/samples.csv"; \
	for i in $$(seq 1 "$(PAIRS)"); do \
	  case $$((i % 3)) in \
	    1) order="hirsel duckdb clickhouse" ;; \
	    2) order="duckdb clickhouse hirsel" ;; \
	    0) order="clickhouse hirsel duckdb" ;; \
	  esac; \
	  for e in $$order; do \
	    prefix="$(OUT)/$$i.$$e"; \
	    case "$$e" in \
	      hirsel) set -- $(NATIVE) "$(HITS)" "$(QUERY)" "$(THREADS)" "$(WORKSPACE_MIB)" "$$prefix.scan.csv" ;; \
	      duckdb) set -- target/duckdb "$(HITS)" "$(QUERY)" "$(THREADS)" "$(DUCKDB_MEMORY)" 64GB ;; \
	      clickhouse) set -- target/clickhouse local --path "$$prefix.data" --queries-file "$(OUT)/clickhouse.sql" \
	        --time --max_threads "$(THREADS)" --max_memory_usage "$(CLICKHOUSE_MEMORY)" --session_timezone UTC \
	        --output-format CustomSeparated --format_custom_escaping_rule Raw --format_custom_field_delimiter '|' \
	        --format_custom_row_after_delimiter '|' --format_custom_result_after_delimiter "$$newline" ;; \
	    esac; \
	    /usr/bin/time -v -o "$$prefix.time" taskset -c "$(CPU)" "$$@" > "$$prefix.raw" 2> "$$prefix.log" || { \
	      tail -5 "$$prefix.log" >&2; exit 1; }; \
	    if test "$$e" = clickhouse; then \
	      $(clickhouse_lines) "$$prefix.log" "$$prefix.raw" > "$$prefix.lines"; mv "$$prefix.lines" "$$prefix.raw"; \
	    fi; \
	    awk -v q="$(QUERY)" -v e="$$e" -v i="$$i" \
	      '$$1!=(q=="all"?NR:q) || $$2!~/^[0-9]+$$/ || $$2<=0 {bad=1} \
	       {print e "," i "," $$1 "," $$2} END {exit bad || NR!=(q=="all"?43:1)}' \
	      "$$prefix.raw" >> "$(OUT)/samples.csv"; \
	    cut -d' ' -f1,3- "$$prefix.raw" > "$$prefix.answers"; \
	  done; \
	  for e in $$order; do cmp "$(OUT)/1.duckdb.answers" "$(OUT)/$$i.$$e.answers"; done; \
	  sha256sum "$(OUT)/$$i.duckdb.answers"; \
	  if test -n "$$expected"; then \
	    hash=$$(awk -v k="$$expected" '$$2==k { print $$1 }' reference/answers.sha256); \
	    printf '%s  %s\n' "$$hash" "$(OUT)/$$i.duckdb.answers" | sha256sum --quiet -c -; \
	  fi; \
	done; \
	awk -F, 'NR>1 {s[$$1 "," $$2]+=$$4} END {for (k in s) printf "%s,%.6f\n",k,s[k]/1e9}' "$(OUT)/samples.csv" | sort

study: measure build-profile profile report

report-tool: | target
	cd .. && $(HIRSEL) build tools/profile/clickbench --frozen --release -o "$(CURDIR)/target/report"

report-test:
	cd .. && $(HIRSEL) test tools/profile/lib --locked
	cd .. && $(HIRSEL) test tools/profile/clickbench --locked

report-check:
	cd "$(OUT)" && sha256sum --quiet -c study.sha256
	node ../tools/profile/clickbench/check.mjs "$(OUT)"

REPORT_ARGS = $(RUNS) $(if $(PORTABLE),--portable "$(PORTABLE)")

report: report-tool
	mkdir -p "$(OUT)"
	cp ../tools/profile/clickbench/explorer.html target/explorer.html
	target/report "$(NAME)" $(REPORT_ARGS)
	cd "$(OUT)" && sha256sum study.json functions.jsonl hotspots.jsonl index.html > study.sha256

# Exercise the receipt library and renderer on a real corpus, off the timed path.
report-profile: report
	@set -eu; export LC_ALL=C; dir="$(OUT)-report"; mkdir "$$dir"; \
	  (cd .. && $(HIRSEL) debug bundle tools/profile/clickbench --frozen --out "$(CURDIR)/$$dir/source.hdb"); \
	  (cd .. && $(HIRSEL) build tools/profile/clickbench --frozen --release --report-frames --json \
	    -o "$(CURDIR)/$$dir/report") > "$$dir/frames.json"; \
	  cmp target/report "$$dir/report"; \
	  for event in cpu memory; do \
	    set -- --pmu cycles,instructions; \
	    if test "$$event" = memory; then set -- --no-cpu --mem=sampled; fi; \
	    taskset -c "$(CPU)" $(PROF) exec "$$dir/report" --debug "$(abspath $(OUT)-report)" \
	      --source-root "$$dir/source.hdb" "$$@" --out "$$dir/$$event.hprof" -- \
	      "$(NAME)-report" $(REPORT_ARGS); \
	    (cd "$$dir" && sha256sum --quiet -c ../$(NAME)/study.sha256); \
	  done; \
	  $(PROF) top "$$dir/cpu.hprof" --event cycles --json > "$$dir/cycles.json"; \
	  $(PROF) top "$$dir/cpu.hprof" --event instructions --json > "$$dir/instructions.json"; \
	  $(PROF) peak-mem "$$dir/memory.hprof" --json > "$$dir/memory.json"; \
	  $(PROF) costs "$$dir/cpu.hprof" --observed --limit 1000000 --json > "$$dir/costs.json"; \
	  image=$$(sha256sum "$$dir/report" | cut -d' ' -f1); \
	  hot=$$(target/report --focus "$$dir" "$$image"); \
	  if test -n "$$hot"; then \
	    $(PROF) annotate "$$dir/cpu.hprof" "$$hot" --code --debug "$(abspath $(OUT)-report/report)" --json > "$$dir/asm.json"; \
	    if test -n "$(HOTSPOTS)"; then \
	      awk 1 "$$dir/frames.json" "$$dir/costs.json" | "$(HOTSPOTS)" "tools/profile" "$$image" "$$dir/costs.json" > "$$dir/leads.jsonl"; \
	    fi; \
	  fi
