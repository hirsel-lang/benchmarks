.PHONY: build-profile

build-profile:
	@set -eu; export LC_ALL=C; \
	dir="$(OUT)/build"; mkdir -p "$(OUT)"; mkdir "$$dir" || { echo "Use a new NAME for a new build probe" >&2; exit 1; }; \
	src=$$(mktemp -d "$$dir/probe.XXXXXXXXXXXX"); \
	trap 'rm -rf -- "$${src:?}"' EXIT; \
	$(call workspace_sources,$$dir); \
	xargs -0 cp --parents -t "$$src" -- < "$$names"; \
	(cd "$$src" && xargs -0 sha256sum --) < "$$names" > "$$dir/inputs.sha256"; \
	rm -- "$$names"; \
	binding=top_k_$$(printf '%s' "$${src##*.}" | tr '[:upper:]' '[:lower:]'); \
	awk -v binding="$$binding" '/^fn grouped_answer\(/ { print; print "    let " binding " = 10u64"; inserted++; next } \
	  p && $$1=="10," {used++; sub(/10,/, binding ",")} \
	  {p=index($$0,"\"SearchPhrase\", false, NullsLast"); print} END{exit inserted!=1 || used!=1}' \
	  grouped.hirsel > "$$src/grouped.hirsel"; \
	delta() { diff -u --label grouped.hirsel --label grouped.hirsel "$$1" "$$2" > "$$3" || test $$? -eq 1; test -s "$$3"; }; \
	delta grouped.hirsel "$$src/grouped.hirsel" "$$dir/setup.diff"; \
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
	awk -v binding="$$binding" '$$1=="let" && $$2==binding && $$4=="10u64" {n++; sub(/10u64$$/, "11u64")} \
	  {print} END{exit n!=1}' \
	  "$$src/grouped.hirsel" > "$$src/edited"; \
	delta "$$src/grouped.hirsel" "$$src/edited" "$$dir/edit.diff"; \
	mv "$$src/edited" "$$src/grouped.hirsel"; \
	build edit; \
	test "$$(cat "$$dir/warm.sha256")" != "$$(cat "$$dir/edit.sha256")"; \
	sha256sum --quiet -c "$$dir/inputs.sha256"; \
	"$$h" prof builds "$$dir/first.json" "$$dir/warm.json" "$$dir/edit.json" > "$$dir/comparison.txt"; \
	grep -Eq '"artifact_hit"[[:space:]]*:[[:space:]]*true' "$$dir/warm.json" && \
	grep -Eq '"body_changed"[[:space:]]*:[[:space:]]*1[[:space:]]*[,}]' "$$dir/edit.json" || \
	  { echo "Expected executable reuse then exactly one changed body. See $$dir/comparison.txt" >&2; exit 1; }; \
	printf '{"reports":["first.json","warm.json","edit.json"],"comparison":"comparison.txt","edit":"edit.diff","inputs":"inputs.sha256","setup":"setup.diff"}\n' > "$$dir/comparison.json"
