HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/{split($$2,n,/[-,]/); print n[1]}' /proc/self/status)
THREADS ?= 1
SCALE ?= 0.1
MEMORY ?= 16GB
QUERIES ?= 1 3 5 6 12 18
ENGINES ?= hirsel duckdb clickhouse
ROUNDS ?= 3
NAME ?= run
OUT := target/$(NAME)
DATA := target/sf$(SCALE)
TABLES := customer lineitem nation orders region supplier
DUCKDB := duckdb-cli-linux-amd64.tar.gz
CLICKHOUSE := clickhouse-common-static-26.12.14.7

.DEFAULT_GOAL := check
.PHONY: check native peers measure
.DELETE_ON_ERROR:
.NOTPARALLEL:

check:
	$(MAKE) measure ROUNDS=1 THREADS=1 NAME=$(NAME).one
	$(MAKE) measure ROUNDS=1 THREADS=4 CPU=0-3 NAME=$(NAME).four

target:
	mkdir -p $@

native: | target
	$(HIRSEL) build . --locked --release -o target/hirsel >target/build.log 2>&1 || { cat target/build.log >&2; exit 1; }

target/$(DUCKDB): | target
	curl -fsSL --retry 3 "https://github.com/duckdb/duckdb/releases/download/v2.0.1/$(@F)" -o $@

target/$(CLICKHOUSE)-amd64.tgz: | target
	curl -fsSL --retry 3 "https://github.com/ClickHouse/ClickHouse/releases/download/v26.12.14.7-stable/$(@F)" -o $@

peers: target/$(DUCKDB) target/$(CLICKHOUSE)-amd64.tgz
	cd target && sha256sum --quiet -c ../inputs.sha256
	tar -C target -xzf target/$(DUCKDB) duckdb
	tar -C target -xzf target/$(CLICKHOUSE)-amd64.tgz --strip-components=3 $(CLICKHOUSE)/usr/bin/clickhouse

$(DATA): | peers
	mkdir -p $@.part
	target/duckdb -c "INSTALL tpch; LOAD tpch; CALL dbgen(sf=$(SCALE)); \
	  $(foreach t,$(TABLES),COPY $(t) TO '$@.part/$(t).parquet' (FORMAT parquet);)" > target/dbgen.log
	mv $@.part $@

# The queries come from DuckDB's extension. Averages are binary floating point in both peers,
# so query 1 rounds them to hundredths before they are compared.
define sql
	text=$$(target/duckdb -noheader -list -c "LOAD tpch; SELECT query FROM tpch_queries() WHERE query_nr=$$q"); \
	if test $$q = 1; then \
	  mean() { echo "CAST(round($$1, 2) AS DECIMAL(18, 2)) AS $$1"; }; \
	  text="SELECT * REPLACE ($$(mean avg_qty), $$(mean avg_price), $$(mean avg_disc)) FROM ($${text%;*});"; \
	fi
endef

measure: native peers | $(DATA)
	@set -eu; export LC_ALL=C; mkdir "$(OUT)" || { echo "Use a new NAME to keep measurements separate" >&2; exit 1; }; \
	{ date -u; hostname; uname -smr; uptime; lscpu | grep -E '^Model name|^Thread\(s\) per core'; $(HIRSEL) --version; \
	  echo "scale=$(SCALE) cpu=$(CPU) threads=$(THREADS) memory=$(MEMORY) rounds=$(ROUNDS)"; \
	  sha256sum target/hirsel target/duckdb target/clickhouse hirsel.lock $(TABLES:%=$(DATA)/%.parquet); \
	} > "$(OUT)/host.txt"; \
	for q in $(QUERIES); do \
	  $(sql); \
	  { echo "SET threads=$(THREADS); SET memory_limit='$(MEMORY)';"; \
	    for t in $(TABLES); do echo "CREATE VIEW $$t AS FROM '$(DATA)/$$t.parquet';"; done; \
	    printf '%s\n' "$$text"; } > "$(OUT)/$$q.duckdb.sql"; \
	  { for t in $(TABLES); do echo "CREATE TABLE $$t ENGINE = File(Parquet, '$(abspath $(DATA))/$$t.parquet');"; done; \
	    printf '%s\n' "$$text"; } > "$(OUT)/$$q.clickhouse.sql"; \
	done; \
	echo 'query,engine,round,ns,cpu_s,rss_kib' > "$(OUT)/samples.csv"; \
	order="$(ENGINES)"; \
	for i in $$(seq 1 "$(ROUNDS)"); do \
	  for q in $(QUERIES); do \
	    for e in $$order; do \
	      at="$(OUT)/$$q.$$e.$$i"; \
	      case "$$e" in \
	        hirsel) set -- target/hirsel "$(DATA)" $$q "$(THREADS)" "$$at.ns" ;; \
	        duckdb) set -- target/duckdb -noheader -list -cmd '.timer on' -f "$(OUT)/$$q.duckdb.sql" ;; \
	        clickhouse) set -- target/clickhouse local --path "$$at.data" --queries-file "$(OUT)/$$q.clickhouse.sql" \
	          --time --max_threads "$(THREADS)" --max_memory_usage "$(MEMORY:B=)" \
	          --schema_inference_make_columns_nullable 0 --output_format_decimal_trailing_zeros 1 \
	          --output-format CSV --format_csv_delimiter '|' ;; \
	      esac; \
	      /usr/bin/time -f '%U %S %M' -o "$$at.time" taskset -c "$(CPU)" "$$@" > "$$at.raw" 2> "$$at.log" || { \
	        tail -5 "$$at.log" >&2; exit 1; }; \
	      case "$$e" in \
	        duckdb) awk '/^Run Time/ {for (k=1;k<NF;k++) if ($$k=="real") s=$$(k+1)} END {printf "%.0f\n", s*1e9}' "$$at.raw" > "$$at.ns" ;; \
	        clickhouse) awk 'END {printf "%.0f\n", $$1*1e9}' "$$at.log" > "$$at.ns" ;; \
	      esac; \
	      sed '/^Run Time/d; s/"//g' "$$at.raw" > "$$at.answer"; \
	      test "$$(cat "$$at.ns")" -gt 0; test -s "$$at.answer"; \
	      cmp "$(OUT)/$$q.$(firstword $(ENGINES)).1.answer" "$$at.answer"; \
	      awk -v k="$$q,$$e,$$i,$$(cat "$$at.ns")" '{print k "," $$1+$$2 "," $$3}' "$$at.time" >> "$(OUT)/samples.csv"; \
	    done; \
	  done; \
	  order="$${order#* } $${order%% *}"; \
	done; \
	sort -t, -k1,1n -k2,2 -k4,4n "$(OUT)/samples.csv" | awk -F, '$$1+0 { \
	    k=$$1 "," $$2; if (!(k in runs)) keys[++m]=k; \
	    ns[k,++runs[k]]=$$4; cpu[k]+=$$5; if ($$6>rss[k]) rss[k]=$$6} \
	  END {printf "%-6s %-11s %9s %9s %9s\n","query","engine","median_ms","cpu_s","peak_mib"; \
	    for (i=1;i<=m;i++) {k=keys[i]; split(k,p,","); \
	      printf "%-6s %-11s %9.1f %9.2f %9.0f\n",p[1],p[2],ns[k,int((runs[k]+1)/2)]/1e6,cpu[k]/runs[k],rss[k]/1024}}'
