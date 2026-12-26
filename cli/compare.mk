HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
comma := ,
space := $(subst ,, )
TREE_EXT ?= hdata
MODE := $(if $(filter hdata,$(TREE_EXT)),public,v3)
HTOOLS ?= ../cli-suite/target/htools
HTOOLS_REV := 995317bedc0278fcc0b9eb281a7f1428466816b6
SOURCE ?= $(HTOOLS)
REV ?= $(HTOOLS_REV)
REPO := $(if $(NATIVE_BIN),h$(SUITE),htools)
PEER ?= b$(SUITE)
FTL := $(if $(FTL_BIN),$(if $(wildcard $(FTL_BIN)/ftl$(SUITE)),ftl$(SUITE)))
CANDIDATES := h$(SUITE) $(PEER) $(RIVALS) $(FTL)
ENGINES ?= $(strip $(foreach e,$(CANDIDATES),$(if $(wildcard target/bin/$(e)),$(e))))
ARCHIVE := $(PEER)-$(PEER_VERSION)-linux-x64.tar.gz
POLICY = $(SUITE)/target/exec.policy $(subst $(space),$(comma),$(strip $(ENGINES)))
.PHONY: measure prepare sync-native sync-fixtures peers corpus
.DELETE_ON_ERROR:

define receipt
sha256sum $(addprefix target/bin/,$(ENGINES)) >"$$dir/inputs.sha256"; \
for engine in $(ENGINES); do printf '%s\t' "$$engine"; "target/bin/$$engine" --version </dev/null 2>&1 | head -1; done >"$$dir/versions"; \
$(HIRSEL) --version >"$$dir/compiler"; git -C "$(SOURCE)" rev-parse HEAD >"$$dir/revision"
endef

measure: prepare
	cd .. && $(HIRSEL) build cli --release --grant 'Exec=$(POLICY)' --grant Args --grant Dir=$(SUITE) --grant Tasks --grant Clock --grant Stdout -o $(SUITE)/target/compare
	@set -e; dir=$$(mktemp -d target/run.XXXXXXXX); echo "Results in $$dir"; \
	  $(receipt); sha256sum cases.json $(if $(filter @suite,$(FILTER)),,$(wildcard fixtures.sha256)) ../cli-corpus/$(MODE).sha256 target/compare target/exec.policy >>"$$dir/inputs.sha256"; \
	  case "$(CPU)" in ''|*[!0-9]*) echo "Select one logical CPU" >&2; exit 2;; esac; \
	  echo "$(CPU)" >"$$dir/cpu"; \
	  (cd .. && taskset -c "$(CPU)" $(SUITE)/target/compare '--hirsel-exec=$(POLICY)' $(SUITE) "$$dir" "$(FILTER)" $(MODE) $(ENGINES)) >"$$dir/results.tsv" || status=$$?; \
	  if [ -f "$$dir/summary.tsv" ]; then head -n 39 "$$dir/summary.tsv"; \
	    if [ -n "$(SUMMARY)" ]; then cp "$$dir/summary.tsv" "$(SUMMARY)"; fi; fi; exit $${status:-0}

prepare: peers $(if $(filter @suite,$(FILTER)),,sync-fixtures) corpus
	@test -n "$(ENGINES)" || { echo "No engines installed for $(SUITE)" >&2; exit 1; }
	@set -e; { echo 'exec_v1.Policy(profiles: ['; \
	  for engine in $(ENGINES); do \
	    awk -v path="$$PWD" -v engine="$$engine" '{gsub("@ROOT@",path); gsub("@ENGINE@",engine); print}' ../cli/profile.in; \
	  done; echo '])'; } >target/exec.policy

corpus:
	$(MAKE) -C ../cli-corpus verify
	mkdir -p target
	rm -rf target/corpus
	mkdir target/corpus
ifneq ($(strip $(FIXTURES)),)
	cp -al $(addprefix ../cli-corpus/target/$(MODE)/,$(FIXTURES)) target/corpus/
endif

sync-native:
	@set -e; if [ "$(SOURCE)" = "target/h$(SUITE)" ] || [ "$(SOURCE)" = "../cli-suite/target/htools" ]; then \
	  if [ ! -d "$(SOURCE)/.git" ]; then git init -q "$(SOURCE)"; fi; \
	  cd "$(SOURCE)"; \
	  if [ "$$(git rev-parse HEAD 2>/dev/null)" != "$(REV)" ] || ! git diff --quiet HEAD; then \
	    git cat-file -e "$(REV)^{commit}" 2>/dev/null || git fetch -q --depth=1 https://github.com/hirsel-lang/$(REPO).git "$(REV)"; \
	    git checkout -q --force --detach "$(REV)"; git clean -qfd; \
	  fi; \
	else test -f "$(SOURCE)/hirsel.hdata"; fi

target/$(ARCHIVE):
	mkdir -p target
	curl -fsSL "https://anoma.ly/release/$(PEER)/files/$(PEER_SHA)/$(ARCHIVE)" -o $@

peers: sync-native $(if $(PEER_BIN),,$(if $(PEER_SHA),target/$(ARCHIVE)))
	mkdir -p target/bin
ifneq ($(NATIVE_BIN),)
	$(MAKE) -C "$(SOURCE)" HIRSEL="$(HIRSEL)" build $(UPSTREAM)
	install -m 555 "$(SOURCE)/$(NATIVE_BIN)" target/bin/h$(SUITE)
else
	@set -e; rm -f $(addprefix target/bin/,$(CANDIDATES)); \
	  if [ -n "$(HIRSEL_BIN)" ]; then install -m 555 "$(HIRSEL_BIN)" target/bin/h$(SUITE); \
	  else (cd "$(SOURCE)" && $(HIRSEL) build "tools/h$(SUITE)" --release $(if $(APPROVE),--approve $(APPROVE)) -o "$(abspath target/bin/h$(SUITE))"); chmod 555 target/bin/h$(SUITE); fi; \
	  for engine in $(RIVALS); do \
	    path=$$(command -v "$$engine" || true); \
	    case "$$engine" in wc|sort|du|sha256sum) path=$$(command -v "gnu$$engine" || echo "$$path");; esac; \
	    if [ -z "$$path" ]; then case "$$engine" in fd) path=$$(command -v fdfind || true);; bat) path=$$(command -v batcat || true);; esac; fi; \
	    if [ -n "$$path" ]; then install -m 555 "$$path" "target/bin/$$engine"; else echo "$$engine unavailable"; fi; \
	  done
endif
ifneq ($(PEER_BIN),)
	install -m 555 "$(PEER_BIN)" target/bin/$(PEER)
else ifneq ($(PEER_SHA),)
	echo "$(PEER_SHA)  target/$(ARCHIVE)" | sha256sum -c
	tar -xzf target/$(ARCHIVE) -C target/bin $(PEER)
	chmod 555 target/bin/$(PEER)
else
	@if command -v $(PEER) >/dev/null; then install -m 555 "$$(command -v $(PEER))" target/bin/$(PEER); else echo "$(PEER) unavailable"; fi
endif
ifneq ($(FTL),)
	install -m 555 "$(FTL_BIN)/$(FTL)" target/bin/$(FTL)
endif
