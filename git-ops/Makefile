HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
ROUNDS ?= 3
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.ONESHELL:
.PHONY: measure test check
export LC_ALL := C

define timer
run() {
    local label=$$1 start=$$EPOCHREALTIME end
    shift
    "$$@"
    end=$$EPOCHREALTIME
    printf '%s\t%d us\n' "$$label" "$$(( $${end/./} - $${start/./} ))" >&2
}
endef

REV := 05620779bb6c27b3aa89823728ebc0ae04538d7a
CLIENT := target/upstream/target/hirsel-git/hirsel-git
export GIT_CONFIG_NOSYSTEM := 1
export GIT_CONFIG_GLOBAL := /dev/null
export GIT_OPTIONAL_LOCKS := 0

measure: target/fixture $(CLIENT)
	$(timer)
	test $(ROUNDS) -gt 0
	test "$$(git -C target/upstream rev-parse HEAD)" = $(REV)
	taskset -pc $(CPU) $$$$ >/dev/null
	repo=$$(mktemp -d target/repo.XXXXXXXX)
	trap 'rm -rf "$$repo"' EXIT
	git init -q --object-format=sha1 -b main "$$repo"
	target/fixture | git -C "$$repo" fast-import --quiet --done
	git -C "$$repo" reset -q --hard HEAD
	git -C "$$repo" repack -adq --threads=1
	test "$$(git -C "$$repo" rev-parse HEAD)" = 553fe08d5704bae80cea975abb58239b7ae3d57e
	compgen -G "$$repo/.git/objects/pack/*.pack" >/dev/null
	for ((i=0;i<256;i++)); do echo "changed $$i" >> "$$repo/src/group-$$((i%64))/unit-$$i.txt"; done
	echo untracked > "$$repo/other"
	git -C "$$repo" add src/group-0
	bench() {
	    local op=$$1
	    shift
	    for ((r=0;r<$(ROUNDS);r++)); do
	        run "git $$op" git -C "$$repo" "$$@" >target/$$op
	        run "hirsel $$op" $(CLIENT) -C "$$repo" "$$@" >target/hirsel
	        cmp target/$$op target/hirsel
	    done
	    wc -l target/$$op
	}
	bench status status --porcelain=v1
	bench diff diff HEAD
	bench log log --format='%H %s'
	bench packed rev-list --objects HEAD
	sha256sum -c outputs.sha256

target/fixture: main.hirsel hirsel.hdata hirsel.lock
	mkdir -p target
	$(HIRSEL) build . --locked --grant Stdout -o $@

$(CLIENT): Makefile
	mkdir -p target
	test -d target/upstream || git clone -q https://github.com/hirsel-lang/git.git target/upstream
	git -C target/upstream cat-file -e $(REV)^{commit} || git -C target/upstream fetch -q origin $(REV)
	git -C target/upstream checkout -q $(REV)
	cd target/upstream
	mkdir -p target/hirsel-git
	$(HIRSEL) build cli --locked --grant 'Exec=host' -o target/hirsel-git/hirsel-git
	cp README.md LICENSE NOTICE target/hirsel-git/
	chmod 555 target/hirsel-git/hirsel-git

target/test.policy: $(CLIENT)
	git_bin=$$(command -v git)
	printf 'exec_v1.Policy(profiles: [("git", Profile(image: "%s", argv0: "git", args: [[Rest]], env: [], dirs: [("root", "%s")])), ("hgit", Profile(image: "%s/%s", argv0: "hirsel-git", args: [[Rest]], env: [], dirs: [("root", "%s")]))])\n' "$$git_bin" "$$PWD" "$$PWD" "$(CLIENT)" "$$PWD" >$@

test: target/test.policy
	$(HIRSEL) test . --all --locked --grant Clock --grant Fs --grant Tasks --grant 'Exec=target/test.policy git,hgit'

check: test
