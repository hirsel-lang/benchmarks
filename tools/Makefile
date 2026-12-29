HIRSEL ?= hirsel
export HIRSEL_MAX_JOBS := 2
export TAG SOURCE_COMMIT

.PHONY: build test manifest
build:
	@mkdir -p target
	@flock target/judge.lock "$(HIRSEL)" build tools --frozen --grant Stdin --grant Stdout --grant ReadOnlyDir=. -o target/judge >&2

test: build test-r4
	@"$(HIRSEL)" check tools --locked
	@"$(HIRSEL)" test tools --all --frozen --grant Fs --rerun -j 2 --test-timeout 300
	@set -eu; \
	tree=$$(mktemp -d "$(CURDIR)/target/manifest-test.XXXXXXXX"); \
	trap 'rm -rf -- "$$tree"' EXIT; \
	git -C "$$tree" init -q; \
	mkdir -p "$$tree/kyber" "$$tree/speedtest" "$$tree/tools/fixtures"; \
	cp tools/fixtures/kyber-results.json "$$tree/kyber/results.json"; \
	cp tools/fixtures/speedtest-results.json "$$tree/speedtest/results.json"; \
	git -C "$$tree" add kyber speedtest; \
	git -C "$$tree" commit -qm fixture; \
	cp -r tools/fixtures/kyber "$$tree/tools/fixtures"; \
	echo null > "$$tree/speedtest/results.json"; \
	GIT_DIR="$$tree/.git" GIT_WORK_TREE="$$tree" $(MAKE) --no-print-directory -f tools/Makefile manifest \
	    TAG=v0.9.0 SOURCE_COMMIT=1111111111111111111111111111111111111111 > "$$tree/report"; \
	jq -e '([.rows[] | select(.suite == "speedtest")] | length == 68) and ([.rows[] | select(.suite == "kyber")] | length == 0) and any(.pending[]; .suite == "kyber")' "$$tree/report" >/dev/null

manifest: build
	@set -eu; \
	: "$${TAG:?set TAG}" "$${SOURCE_COMMIT:?set SOURCE_COMMIT}"; \
	head=$$(git rev-parse --verify HEAD); \
	time=$$(git show -s --format=%cI "$$head"); \
	tmp=$$(mktemp -d "$(CURDIR)/target/snapshot.XXXXXXXX"); \
	trap 'rm -rf -- "$$tmp"' EXIT; \
	git archive --output="$$tmp/source.tar" "$$head"; \
	git ls-tree -r --name-only -z "$$head" > "$$tmp/files"; \
	mkdir "$$tmp/tree"; \
	tar -xf "$$tmp/source.tar" -C "$$tmp/tree"; \
	cd "$$tmp/tree"; \
	"$(CURDIR)/target/judge" manifest "$$TAG" "$$SOURCE_COMMIT" "$$head" "$$time" < "$$tmp/files"

.PHONY: counters
counters:
	@mkdir -p target
	@flock target/counters.lock "$(HIRSEL)" build tools/counters --frozen -o target/counters \
	    --grant ReadOnlyDir=/sys/devices --grant ReadOnlyDir=/sys/fs/cgroup \
	    --grant ReadOnlyDir=/proc --grant Clock --grant Stdout

.PHONY: churn-plan
churn-plan:
	@mkdir -p target
	@"$(HIRSEL)" build tools --frozen --entry local/judge@1/plan/main --grant Stdin --grant Stdout -o target/churn-plan

.PHONY: counted
counted:
	@mkdir -p target
	@"$(HIRSEL)" build tools --frozen --entry local/judge@1/counted/main \
	    --grant ReadOnlyDir=. --grant Stdout -o target/counted

.PHONY: latency
latency:
	@mkdir -p target
	@"$(HIRSEL)" build tools --frozen --entry local/judge@1/latency/main \
	    --grant Stdin --grant Stdout -o target/latency

.PHONY: financial
financial:
	@mkdir -p target
	@"$(HIRSEL)" build tools --frozen --entry local/judge@1/financial/main \
	    --grant Stdout -o target/financial

.PHONY: fetch
SECTION ?= datasets
export CACHE DATASET SECTION
fetch:
	@set -eu; \
	test -n "$$CACHE" && test -n "$$DATASET" || { echo "set CACHE and DATASET" >&2; exit 1; }; \
	mkdir -p -- "$$CACHE"; \
	exec 3<store-bench/datasets/MANIFEST.json; \
	cd "$$CACHE"; \
	plan=$$(mktemp .plan.XXXXXXXX); tmp=; \
	trap 'rm -f -- "$$plan" "$$tmp"' EXIT; \
	"$(CURDIR)/target/judge" dataset "$$SECTION" "$$DATASET" <&3 > "$$plan"; \
	while read -r role file state local pin url remote; do \
	    if test "$$state" = fetch; then \
	        tmp=$$(mktemp .input.XXXXXXXX); \
	        if test "$$local" != - && test -f "$$local"; then \
	            cp -- "$$local" "$$tmp"; \
	        else \
	            curl -q -fsSLg --proto '=https' --connect-timeout 120 --speed-time 120 --speed-limit 1 --output "$$tmp" --url "$$url"; \
	            pin=$$remote; \
	        fi; \
	        printf '%s  %s\n' "$$pin" "$$tmp" | sha256sum --check --status - || { echo "$$file: SHA-256 mismatch" >&2; exit 1; }; \
	        mv -fT -- "$$tmp" "$$file"; tmp=; \
	    fi; \
	    printf '%s\t%s\n' "$$role" "$$file"; \
	done < "$$plan"

.PHONY: r4
r4:
	@mkdir -p target
	@"$(HIRSEL)" build tools --frozen --entry local/judge@1/r4/main \
	    --dir . --grant Stdout -o target/r4

.PHONY: test-r4
test-r4: r4
	@set -eu; \
	tree=$$(mktemp -d "$(CURDIR)/target/r4-test.XXXXXXXX"); \
	trap 'rm -rf -- "$$tree"' EXIT; \
	cd "$$tree"; mkdir input; \
	echo '{"arm":"fair","processes":1,"inflight":"40","clients":32,"diagnostic_label":"r4-diagnostic"}' > input/cell.json; \
	test "$$("$(CURDIR)/target/r4" summarize input/cell.json --out report/custom.md)" = report/custom.md; \
	test "$$("$(CURDIR)/target/r4" summarize input --out directory)" = directory/SUMMARY.md; \
	grep -q 'DIAGNOSTIC ONLY' report/custom.md; cmp report/custom.md directory/SUMMARY.md; \
	"$(CURDIR)/target/r4" plan-slice-1c --out results --overlay module --stdb-bin bin --rates 10000,20000,30000,40000 > plan; \
	jq -e '.cell_count == 23' plan >/dev/null
