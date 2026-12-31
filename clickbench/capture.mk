PROF ?= $(HIRSEL) prof
PROFILE_SOURCE ?= $(OUT)/profiles/sources.hdb
# Short fixture queries need more samples. High rates on four busy cores can
# trigger kernel throttling and leave less event coverage on the real input.
SAMPLE_HZ ?= $(if $(filter target/hits.parquet,$(HITS)),997,199)
HOTSPOTS ?=

REFINE_HZ ?= 99

# A separate system pass can focus on a subset of the original queries.
KERNEL_QUERIES ?= $(QUERY)

.PHONY: capture explain profile refine kernel
profile: capture explain

define collect_functions
	check_answer() { \
	  awk -v q="$$q" '$$1!=q || $$2!~/^[0-9]+$$/ || $$2<=0 {bad=1} END {exit bad || NR!=1}' "$$dir/$$1.raw"; \
	  cut -d' ' -f1,3- "$$dir/$$1.raw" | cmp "$$dir/peer.answers" -; \
	}; \
	capture() { \
	  mode=$$1; image=$$2; shift 2; \
	  taskset -c "$(CPU)" $(PROF) exec "$$image" --source-root "$(PROFILE_SOURCE)" "$$@" \
	    --out "$$dir/$$mode.hprof" -- "$(HITS)" "$$q" "$(THREADS)" "$(WORKSPACE_MIB)" "$$dir/$$mode.scan.csv" \
	    > "$$dir/$$mode.raw" 2> "$$dir/$$mode.log" || { tail -20 "$$dir/$$mode.log" >&2; exit 1; }; \
	  check_answer "$$mode"; \
	}
endef

define rank_cpu
	  for event in cycles instructions; do \
	    $(PROF) top "$$dir/cpu.hprof" --event "$$event" --limit 40 --json > "$$dir/$$event.json" || { \
	      tail -20 "$$dir/cpu.log" >&2; exit 1; \
	    }; \
	  done
endef

define explain_cpu
	  $(rank_cpu); \
	  $(PROF) costs "$$dir/cpu.hprof" --observed --limit 1000000 --json > "$$dir/costs.json"; \
	  hot=$$(target/report --focus "$$dir" "$$release"); \
	  rm -f "$$dir/leads.jsonl" "$$dir/asm.json" "$$dir/callers.json"; \
	  if test -n "$(HOTSPOTS)" && test -n "$$hot"; then \
	    awk 1 "$$root/frames.json" "$$dir/costs.json" | "$(HOTSPOTS)" "clickbench/q$$q" "$$release" "$$source_path/costs.json" > "$$dir/leads.jsonl"; \
	  fi; \
	  if test -n "$$hot"; then \
	    $(PROF) annotate "$$dir/cpu.hprof" "$$hot" --code --debug "$(abspath $(OUT)/profiles/hirsel)" --limit 40 --json > "$$dir/asm.json"; \
	    $(PROF) callers "$$dir/cpu.hprof" "$$hot" --depth 5 --json > "$$dir/callers.json"; \
	  fi
endef

capture: peer
	@set -eu; export LC_ALL=C; \
	root="$(OUT)/profiles"; \
	mkdir -p "$(OUT)"; mkdir "$$root" || { echo "Use a new NAME or move $$root before profiling" >&2; exit 1; }; \
	$(HIRSEL) build . --locked --release --report-frames --json -o "$$root/hirsel" > "$$root/frames.json"; \
	cmp "$(NATIVE)" "$$root/hirsel"; \
	$(HIRSEL) build . --locked --release --runtime @prof-tasks --json -o "$$root/hirsel-tasks" > "$$root/task-build.json"; \
	sha256sum "$$root/hirsel" "$$root/hirsel-tasks" target/duckdb target/libduckdb.so target/queries.sql hirsel.lock > "$$root/build.sha256"; \
	sink="$$root"; $(identity); \
	if test "$(PROFILE_SOURCE)" = "$$root/sources.hdb"; then \
	  $(HIRSEL) debug bundle . --frozen --out "$$root/sources.hdb"; \
	fi; \
	if test -f "$(PROFILE_SOURCE)"; then sha256sum "$(PROFILE_SOURCE)" > "$$root/bundle.sha256"; fi; \
	taskset -c "$(CPU)" target/duckdb "$(HITS)" "$(QUERY)" "$(THREADS)" "$(DUCKDB_MEMORY)" 64GB > "$$root/peer.raw"; \
	awk -v q="$(QUERY)" '$$1!=(q=="all"?NR:q) || $$2!~/^[0-9]+$$/ || $$2<=0 {bad=1} \
	  END {exit bad || NR!=(q=="all"?43:1)}' "$$root/peer.raw"; \
	cut -d' ' -f1,3- "$$root/peer.raw" > "$$root/peer.answers"; \
	if test -e "$(OUT)/1.hirsel.answers"; then cmp "$(OUT)/1.hirsel.answers" "$$root/peer.answers"; fi; \
	$(collect_functions); \
	pmu="$(CPU)"; if test -r /sys/devices/cpu_core/cpus; then pmu=$$(cat /sys/devices/cpu_core/cpus); fi; \
	for q in $$(cut -d' ' -f1 "$$root/peer.answers"); do \
	  dir="$$root/q$$q"; mkdir "$$dir"; \
	  awk -v q="$$q" '$$1==q' "$$root/peer.answers" > "$$dir/peer.answers"; \
	  if command -v perf >/dev/null && taskset -c "$$pmu" perf stat -j -o "$$dir/perf.attempt" \
	    -e cycles:u,instructions:u,cache-references:u,cache-misses:u,branches:u,branch-misses:u \
	    -- taskset -c "$(CPU)" "$(NATIVE)" "$(HITS)" "$$q" "$(THREADS)" "$(WORKSPACE_MIB)" \
	    > "$$dir/counters.raw" 2> "$$dir/perf.log"; then \
	    check_answer counters; \
	    mv "$$dir/perf.attempt" "$$dir/perf.jsonl"; \
	  else \
	    echo "Q$$q process counters unavailable" >&2; \
	  fi; \
	  capture cpu "$(NATIVE)" --debug "$(abspath $(OUT)/profiles)" --set host.prof.stack_bytes=65408 --set host.prof.cpu_hz=$(SAMPLE_HZ) --pmu cycles,instructions; \
	  capture memory "$(NATIVE)" --no-cpu --mem=sampled; \
	  capture tasks "$$root/hirsel-tasks" --no-cpu --tasks; \
	  (cd "$$dir" && sha256sum cpu.hprof memory.hprof tasks.hprof peer.answers > capture.sha256); \
	  echo "Q$$q matched"; \
	done

explain: report-tool
	@set -eu; export LC_ALL=C; \
	root="$(OUT)/profiles"; \
	release=$$(awk 'NR==1 {print $$1}' "$$root/build.sha256"); \
	tasks=$$(awk 'NR==2 {print $$1}' "$$root/build.sha256"); \
	printf '%s  %s\n%s  %s\n' "$$release" "$$root/hirsel" "$$tasks" "$$root/hirsel-tasks" | sha256sum --quiet -c -; \
	for q in $$(cut -d' ' -f1 "$$root/peer.answers"); do \
	  dir="$$root/q$$q"; \
	  (cd "$$dir" && sha256sum --quiet -c capture.sha256); \
	  source_path="$$dir"; $(explain_cpu); \
	  $(PROF) peak-mem "$$dir/memory.hprof" --limit 40 --json > "$$dir/memory.json"; \
	  $(PROF) tail "$$dir/tasks.hprof" --limit 40 --json > "$$dir/tasks.json"; \
	  echo "Q$$q $${hot:-no cycle ranking}"; \
	done

# Both passes preserve the original CPU profile and enforce its input identity.
refine kernel: report-tool
	@set -eu; export LC_ALL=C; \
	pass=$(if $(filter kernel,$@),kernel,refined); \
	root="$(OUT)/profiles"; \
	release=$$(awk 'NR==1 {print $$1}' "$$root/build.sha256"); \
	printf '%s  %s\n' "$$release" "$$root/hirsel" | sha256sum --quiet -c -; \
	if test -f "$$root/bundle.sha256"; then sha256sum --quiet -c "$$root/bundle.sha256"; fi; \
	test ! -e "$$root/$$pass" || { echo "$$pass captures already exist" >&2; exit 1; }; \
	sink=$$(mktemp -d "$$root/extra.XXXXXXXX"); \
	$(identity); \
	for check in settings.txt input.sha256 source.sha256; do cmp "$$root/$$check" "$$sink/$$check"; done; \
	$(collect_functions); \
	queries=$$(cut -d' ' -f1 "$$root/peer.answers"); \
	if test "$$pass" = kernel && test "$(KERNEL_QUERIES)" != all; then queries="$(KERNEL_QUERIES)"; fi; \
	test -n "$$queries" || { echo 'Missing queries' >&2; exit 1; }; set -f; \
	for q in $$queries; do \
	  case "$$q" in ''|*[!0-9]*) echo "Invalid query number" >&2; exit 1;; esac; \
	  original="$$root/q$$q"; \
	  test -f "$$original/peer.answers" || { echo "Q$$q is absent from the capture" >&2; exit 1; }; \
	  if test "$$pass" = refined; then \
	    wanted=$$(target/report --needs "$$original" "$$release" "$(REFINE_HZ)"); \
	    test "$$wanted" = yes || continue; \
	    set -- --set host.prof.cpu_hz=$(REFINE_HZ); \
	  else \
	    set -- --kernel --set host.prof.cpu_hz=$(SAMPLE_HZ); \
	  fi; \
	  dir="$$sink/q$$q"; mkdir "$$dir"; \
	  cp "$$original/peer.answers" "$$dir/peer.answers"; \
	  capture cpu "$$root/hirsel" --debug "$(abspath $(OUT)/profiles)" --set host.prof.stack_bytes=65408 "$$@" --pmu cycles,instructions; \
	  (cd "$$dir" && sha256sum cpu.hprof peer.answers > capture.sha256); \
	  if test "$$pass" = refined; then \
	    source_path="$$root/refined/q$$q"; $(explain_cpu); \
	    echo "Q$$q alternate rate $(REFINE_HZ) Hz $$hot"; \
	  else \
	    $(rank_cpu); \
	    needs=$$(target/report --kernel-callers "$$dir" "$$release"); \
	    if test "$$needs" = yes; then \
	      $(PROF) callers "$$dir/cpu.hprof" '[kernel]' --depth 1 --limit 1024 --json > "$$dir/callers.json"; \
	    fi; \
	    echo "Q$$q user and kernel $(SAMPLE_HZ) Hz"; \
	  fi; \
	done; \
	mv -T "$$sink" "$$root/$$pass"
