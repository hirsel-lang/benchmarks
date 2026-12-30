HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/{split($$2,n,/[-,]/); print n[1]}' /proc/self/status)
THREADS ?= 1
WORKSPACE_MIB ?= 64
DUCKDB_MEMORY ?= 4GB
QUERY ?= all
HITS ?= target/hits.parquet
PAIRS ?= 3
NAME ?= run
OUT := target/$(NAME)
NATIVE ?= target/hirsel
DUCKDB := duckdb-shared-libs-linux-amd64.tar.gz
SQL := https://raw.githubusercontent.com/ClickHouse/ClickBench/6a24dbfc49a683e588ee3603e7fd02dc91509a69/duckdb/queries.sql

.PHONY: check test native peer inputs fixture differential measure full-data profile
.DELETE_ON_ERROR:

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

inputs: target/queries.sql target/$(DUCKDB)
	cd target && sha256sum --quiet -c ../reference/inputs.sha256

peer: inputs
	tar -C target -xzf target/$(DUCKDB) duckdb.h libduckdb.so
	$(CXX) $(CPPFLAGS) -std=c++17 -Wall -Wextra -O3 -Itarget peer.cpp -Ltarget -lduckdb -Wl,-rpath,'$$ORIGIN' -o target/duckdb

fixture: native
	$(NATIVE) generate
	sha256sum --quiet -c reference/fixture.sha256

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
measure profile: fixture
else
measure profile: native
endif

# Each process emits one complete line per query. Never reuse an earlier arm.
measure: peer
	@set -eu; \
	test "$(PAIRS)" -ge 1; mkdir -p "$(OUT)"; \
	expected=""; if test "$(QUERY)" = all; then \
	  case "$(HITS)" in \
	    target/hits.parquet) expected=fixture ;; \
	    'target/hits/hits_*.parquet') expected=full ;; \
	  esac; \
	fi; \
	printf 'input=%s\ncpu=%s\nthreads=%s\nworkspace_mib=%s\nduckdb_memory=%s\nquery=%s\npairs=%s\n' \
	  "$(HITS)" "$(CPU)" "$(THREADS)" "$(WORKSPACE_MIB)" "$(DUCKDB_MEMORY)" "$(QUERY)" "$(PAIRS)" > "$(OUT)/settings.txt"; \
	sha256sum $(NATIVE) target/duckdb target/libduckdb.so target/queries.sql hirsel.lock > "$(OUT)/build.sha256"; \
	echo 'engine,pair,qid,ns' > "$(OUT)/samples.csv"; \
	for i in $$(seq 1 "$(PAIRS)"); do \
	  order="hirsel duckdb"; if test $$((i % 2)) -eq 0; then order="duckdb hirsel"; fi; \
	  for e in $$order; do \
	    prefix="$(OUT)/$$i.$$e"; \
	    if test "$$e" = hirsel; then \
	      set -- $(NATIVE) "$(HITS)" "$(QUERY)" "$(THREADS)" "$(WORKSPACE_MIB)" "$$prefix.scan.csv"; \
	    else \
	      set -- target/duckdb "$(HITS)" "$(QUERY)" "$(THREADS)" "$(DUCKDB_MEMORY)" 64GB; \
	    fi; \
	    /usr/bin/time -v -o "$$prefix.time" taskset -c "$(CPU)" "$$@" > "$$prefix.raw"; \
	    awk -v q="$(QUERY)" -v e="$$e" -v i="$$i" \
	      '$$1!=(q=="all"?NR:q) || $$2!~/^[0-9]+$$/ || $$2<=0 {bad=1} \
	       {print e "," i "," $$1 "," $$2} END {exit bad || NR!=(q=="all"?43:1)}' \
	      "$$prefix.raw" >> "$(OUT)/samples.csv"; \
	    cut -d' ' -f1,3- "$$prefix.raw" > "$$prefix.answers"; \
	  done; \
	  cmp "$(OUT)/$$i.hirsel.answers" "$(OUT)/$$i.duckdb.answers"; \
	  cmp "$(OUT)/1.duckdb.answers" "$(OUT)/$$i.duckdb.answers"; \
	  sha256sum "$(OUT)/$$i.duckdb.answers"; \
	  if test -n "$$expected"; then \
	    hash=$$(awk -v k="$$expected" '$$2==k { print $$1 }' reference/answers.sha256); \
	    printf '%s  %s\n' "$$hash" "$(OUT)/$$i.duckdb.answers" | sha256sum --quiet -c -; \
	  fi; \
	done; \
	awk -F, 'NR>1 {s[$$1 "," $$2]+=$$4} END {for (k in s) printf "%s,%.6f\n",k,s[k]/1e9}' "$(OUT)/samples.csv" | sort

profile: peer
	@set -eu; mkdir -p "$(OUT)"; \
	taskset -c "$(CPU)" target/duckdb "$(HITS)" "$(QUERY)" "$(THREADS)" "$(DUCKDB_MEMORY)" 64GB > "$(OUT)/peer.raw"; \
	cut -d' ' -f1,3- "$(OUT)/peer.raw" > "$(OUT)/peer.answers"; \
	taskset -c "$(CPU)" $(HIRSEL) prof run . --frozen --release --set host.prof.stack_bytes=65408 --set host.prof.cpu_hz=997 \
	  --pmu cycles,instructions --out "$(OUT)/cpu.hprof" -- "$(HITS)" "$(QUERY)" "$(THREADS)" "$(WORKSPACE_MIB)" > "$(OUT)/cpu.raw"; \
	taskset -c "$(CPU)" $(HIRSEL) prof run . --frozen --release --no-cpu --mem=sampled \
	  --out "$(OUT)/memory.hprof" -- "$(HITS)" "$(QUERY)" "$(THREADS)" "$(WORKSPACE_MIB)" > "$(OUT)/memory.raw"; \
	cut -d' ' -f1,3- "$(OUT)/cpu.raw" > "$(OUT)/cpu.answers"; \
	cmp "$(OUT)/peer.answers" "$(OUT)/cpu.answers"; \
	cut -d' ' -f1,3- "$(OUT)/memory.raw" | cmp "$(OUT)/cpu.answers" -; \
	$(HIRSEL) prof top "$(OUT)/cpu.hprof" --event cycles > "$(OUT)/cycles.json"; \
	$(HIRSEL) prof top "$(OUT)/cpu.hprof" --event instructions > "$(OUT)/instructions.json"; \
	cat "$(OUT)/cycles.json"; \
	$(HIRSEL) prof peak-mem "$(OUT)/memory.hprof" > "$(OUT)/memory.json"; \
	cat "$(OUT)/memory.json"
