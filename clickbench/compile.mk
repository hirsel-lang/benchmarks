.PHONY: build-profile

build-profile:
	@set -eu; export LC_ALL=C; \
	dir="$(OUT)/build"; mkdir -p "$(OUT)"; mkdir "$$dir" || { echo "Use a new NAME for a new build probe" >&2; exit 1; }; \
	src=$$(mktemp -d "$$dir/probe.XXXXXXXXXXXX"); \
	trap 'rm -rf -- "$${src:?}"' EXIT; \
	cp hirsel.hdata hirsel.lock *.hirsel "$$src/"; \
	(cd "$$src" && sha256sum hirsel.hdata hirsel.lock *.hirsel) > "$$dir/inputs.sha256"; \
	printf '\n// ClickBench build probe %s\n' "$${src##*.}" > "$$dir/source_suffix"; \
	cat "$$dir/source_suffix" >> "$$src/main.hirsel"; \
	h=$$(readlink -f "$$(command -v "$(HIRSEL)")"); \
	"$$h" --version > "$$dir/toolchain.txt"; \
	printf 'cpu=%s\njobs=%s\n' "$(CPU)" "$${HIRSEL_MAX_JOBS:-default}" > "$$dir/settings.txt"; \
	build() { \
		/usr/bin/time -v -o "$$dir/$$1.time" taskset -c "$(CPU)" "$$h" build "$$src" \
		  --release --frozen --self-profile --generate-trace "$$dir/$$1.trace.json" \
		  --json -o "$$src/program" > "$$dir/$$1.json" || { cat "$$dir/$$1.json" >&2; exit 1; }; \
		test -s "$$dir/$$1.trace.json"; test -s "$$src/program"; \
		digest=$$(sha256sum "$$src/program"); printf '%s\n' "$${digest%% *}" > "$$dir/$$1.sha256"; \
	}; \
	build first; build warm; \
	cmp "$$dir/first.sha256" "$$dir/warm.sha256"; \
	awk 'p && $$1=="10," {n++; sub(/10,/, "11,")} \
	  {p=index($$0,"\"SearchPhrase\", false, NullsLast"); print} END{exit n!=1}' \
	  "$$src/grouped.hirsel" > "$$src/edited"; \
	mv "$$src/edited" "$$src/grouped.hirsel"; \
	diff -u --label grouped.hirsel --label grouped.hirsel grouped.hirsel "$$src/grouped.hirsel" > "$$dir/edit.diff" || test $$? -eq 1; \
	build edit; \
	test "$$(cat "$$dir/warm.sha256")" != "$$(cat "$$dir/edit.sha256")"; \
	sha256sum --quiet -c "$$dir/inputs.sha256"; \
	"$$h" prof builds "$$dir/first.json" "$$dir/warm.json" "$$dir/edit.json" > "$$dir/comparison.txt"; \
	grep -Eq '"artifact_hit"[[:space:]]*:[[:space:]]*true' "$$dir/warm.json" && \
	grep -Eq '"body_changed"[[:space:]]*:[[:space:]]*1[[:space:]]*[,}]' "$$dir/edit.json" || \
	  { echo "Expected executable reuse then exactly one changed body. See $$dir/comparison.txt" >&2; exit 1; }; \
	printf '{"reports":["first.json","warm.json","edit.json"],"comparison":"comparison.txt","edit":"edit.diff","inputs":"inputs.sha256","append_to_main":"source_suffix"}\n' > "$$dir/comparison.json"
