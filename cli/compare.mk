HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
comma := ,
space := $(subst ,, )
PEER := b$(SUITE)
ARCHIVE := $(PEER)-$(PEER_VERSION)-linux-x64.tar.gz
POLICY := $(SUITE)/target/exec.policy $(subst $(space),$(comma),$(ENGINES))
.PHONY: measure prepare sync-native sync-fixtures peers
.DELETE_ON_ERROR:

define receipt
sha256sum $(addprefix target/bin/,$(ENGINES)) >"$$dir/inputs.sha256"; \
for engine in $(ENGINES); do printf '%s\t' "$$engine"; "target/bin/$$engine" --version; done >"$$dir/versions"; \
$(HIRSEL) --version >"$$dir/compiler"; git -C "$(SOURCE)" rev-parse HEAD >"$$dir/revision"
endef

measure: prepare
	cd .. && $(HIRSEL) build cli --release --grant 'Exec=$(POLICY)' --grant Args --grant Dir=$(SUITE) --grant Tasks --grant Clock --grant Stdout -o $(SUITE)/target/compare
	@set -e; dir=$$(mktemp -d target/run.XXXXXXXX); echo "Results in $$dir"; \
	  $(receipt); sha256sum cases.json fixtures.sha256 target/compare >>"$$dir/inputs.sha256"; \
	  case "$(CPU)" in ''|*[!0-9]*) echo "Select one logical CPU" >&2; exit 2;; esac; \
	  echo "$(CPU)" >"$$dir/cpu"; \
	  (cd .. && taskset -c "$(CPU)" $(SUITE)/target/compare '--hirsel-exec=$(POLICY)' $(SUITE) "$$dir" $(if $(FILTER),"$(FILTER)")) >"$$dir/results.tsv" || status=$$?; \
	  if [ -f "$$dir/summary.tsv" ]; then head -n 39 "$$dir/summary.tsv"; fi; exit $${status:-0}

prepare: peers sync-fixtures
	@set -e; { echo 'exec_v1.Policy(profiles: ['; \
	  for engine in $(ENGINES); do \
	    awk -v path="$$PWD" -v engine="$$engine" '{gsub("@ROOT@",path); gsub("@ENGINE@",engine); print}' ../cli/profile.in; \
	  done; echo '])'; } >target/exec.policy

sync-native:
	@set -e; if [ "$(SOURCE)" = "target/h$(SUITE)" ]; then \
	  if [ ! -d "$(SOURCE)/.git" ]; then git init -q "$(SOURCE)"; fi; \
	  cd "$(SOURCE)"; \
	  if [ "$$(git rev-parse HEAD 2>/dev/null)" != "$(REV)" ] || [ ! -f Makefile ] || ! git diff --quiet HEAD; then \
	    git cat-file -e "$(REV)^{commit}" 2>/dev/null || git fetch -q --depth=1 https://github.com/hirsel-lang/h$(SUITE).git "$(REV)"; \
	    git checkout -q --force --detach "$(REV)"; git clean -qfd; \
	  fi; \
	else test -f "$(SOURCE)/Makefile"; fi

target/$(ARCHIVE):
	mkdir -p target
	curl -fsSL "https://anoma.ly/release/$(PEER)/files/$(PEER_SHA)/$(ARCHIVE)" -o $@

peers: sync-native $(if $(PEER_BIN),,target/$(ARCHIVE))
	$(MAKE) -C "$(SOURCE)" HIRSEL="$(HIRSEL)" build $(UPSTREAM)
	mkdir -p target/bin
	install -m 555 "$(SOURCE)/$(NATIVE_BIN)" target/bin/h$(SUITE)
ifneq ($(PEER_BIN),)
	install -m 555 "$(PEER_BIN)" target/bin/$(PEER)
else
	echo "$(PEER_SHA)  target/$(ARCHIVE)" | sha256sum -c
	tar -xzf target/$(ARCHIVE) -C target/bin $(PEER)
	chmod 555 target/bin/$(PEER)
endif
