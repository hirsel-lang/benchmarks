SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
.NOTPARALLEL:
.PHONY: prepare check measure measure-peers pair chat peers ui rune gpui
HIRSEL ?= hirsel
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
GPU ?= $(shell test "$$(uname)" = Linux && test -w /dev/dri/renderD128 && ldconfig -p | grep 'libvulkan.so.1' >/dev/null && echo 1 || echo 0)
ROUNDS ?= 3
WORKLOAD ?= rune.
PEERS ?= rune $(if $(filter 1,$(GPU)),gpui)
CHAT_FONTS ?= /usr/share/fonts/truetype
CHAT_APPROVE ?= sha256:8a11af2c7ac9e87371dd9b3e72a8595c87bc5d81420262e44c9f24402c2ecd96
UI := $(shell jq -er .ui.revision pins.json)
CASES := $(shell jq -er '.rune.cases | keys_unsorted[]' pins.json)
TABLES := $(shell jq -er '.gpui.cases[]' pins.json)
PIN = taskset -c "$(CPU)"

prepare: ui
	mkdir -p target/out
	$(HIRSEL) --version >target/compiler
	$(HIRSEL) build --release --locked target/ui/examples/bench -o target/bench
	if [[ $(GPU) = 1 ]]; then
		$(HIRSEL) build --release --locked target/ui/examples/bench_gpu -o target/bench_gpu \
			--approve "$$(jq -er .ui.gpu_approval pins.json)"
	fi
	$(HIRSEL) --version | cmp - target/compiler
	grep -q '^compiler .' target/compiler

ui rune gpui:
	@rev=$$(jq -er .$@.revision pins.json)
	repo=$$(jq -er .$@.source pins.json)
	d=target/$@
	if [[ ! -d $$d/.git ]]; then git init -q "$$d"; fi
	if ! git -C "$$d" rev-parse --verify HEAD >/dev/null 2>&1; then
		git -C "$$d" fetch -q --depth=1 "$$repo.git" "$$rev"
		git -C "$$d" checkout -q --detach FETCH_HEAD
	fi
	[[ $$(git -C "$$d" rev-parse HEAD) = "$$rev" && -z $$(git -C "$$d" status --porcelain) ]] || {
		echo "Expected a clean $$repo at $$rev in $$d" >&2
		exit 1
	}

check: prepare
	cd target
	$(PIN) ./bench check | tee check.txt

define origin
host="$$(hostname) $$(uname -sr) CPUs $(CPU)"
id=(rev=$(UI) toolchain="$$(awk '/^compiler / {print $$2}' compiler)" profile=release "host=$$host")
endef

measure: prepare
	cd target
	$(origin)
	dir=$$(mktemp -d out/measure.XXXXXXXX)
	echo "Results in target/$$dir"
	sha256sum bench $(if $(filter 1,$(GPU)),bench_gpu) >"$$dir/binaries.sha256"
	cp compiler "$$dir/"
	$(PIN) ./bench run "$(WORKLOAD)" rounds=$(ROUNDS) to="$${dir#out/}/cpu.jsonl" "$${id[@]}"
	if [[ $(GPU) = 1 ]]; then
		$(PIN) ./bench_gpu run all rounds=$(ROUNDS) to="$${dir#out/}/gpu.jsonl" "$${id[@]}"
	fi

chat: ui
	mkdir -p target/out
	args=()
	if [[ "$(CHAT_FONTS)" != /usr/share/fonts/truetype ]]; then args+=(--rebind-dir "fonts_root=$(CHAT_FONTS)"); fi
	$(HIRSEL) build --release --locked target/ui/examples/chat_bench -o target/chat_bench "$${args[@]}" --approve $(CHAT_APPROVE)
	for f in Sans-Regular Sans-Bold Sans-Italic Mono-Regular; do
		test -s "$(CHAT_FONTS)/liberation/Liberation$$f.ttf"
	done
	for r in $$(seq $(ROUNDS)); do
		for n in 1 1000 10000; do
			$(PIN) target/chat_bench mount "$$n"
		done
		for n in 1000 10000; do
			$(PIN) target/chat_bench frames "$$n"
		done
		$(PIN) target/chat_bench infinite 1000
	done | tee target/out/chat.txt

peers: $(PEERS)
	mkdir -p target/bin target/out/fonts
	for p in $(PEERS); do
		bin=$$(jq -er ".$$p.binary" pins.json)
		case $$p in
			rune) cp target/rune/crates/rune-text-fonts/assets/Inter-{Regular,Medium}.ttf target/out/fonts/ ;;
			gpui) cp target/gpui/assets/fonts/ibm-plex-sans/IBMPlexSans-{Regular,SemiBold}.ttf target/out/fonts/ ;;
		esac
		jq -r ".$$p.fonts | to_entries[] | .value + \"  target/out/fonts/\" + .key" pins.json | sha256sum -c
		if [[ -x target/bin/$$bin ]] && echo "$$(jq -er ".$$p.binary_sha256" pins.json)  target/bin/$$bin" | sha256sum -c --status; then
			continue
		fi
		command -v cargo >/dev/null || { echo "Install Cargo or supply the recorded $$bin in target/bin" >&2; exit 1; }
		(
			cd target/$$p
			export CARGO_TARGET_DIR="$$PWD/target"
			if [[ $$p = rune ]]; then
				cargo build --locked --profile perf -p perf-bench
				cp target/perf/perf-bench ../bin/
			else
				cargo bench --locked -p gpui_platform --features bench-support --bench dashboard_table \
					--no-run --message-format=json >../gpui-build.json
				exe=$$(jq -ser 'map(select(.target.name=="dashboard_table" and .executable!=null)) | select(length==1) | .[0].executable' ../gpui-build.json)
				cp "$$exe" ../bin/dashboard_table
			fi
		)
	done

measure-peers: prepare peers
	[[ $(ROUNDS) -ge 3 ]]
	cd target
	$(origin)
	dir=$$(mktemp -d out/paired.XXXXXXXX)
	echo "Results in target/$$dir"
	mkdir -p "$$dir"/{rune,gpui}
	cases=()
	for p in $(PEERS); do
		case $$p in
			rune) cases+=($(CASES)) ;;
			gpui) [[ $(GPU) = 1 && -f $${VK_DRIVER_FILES:-} && $${VK_DRIVER_FILES:-} != *:* ]] || { echo 'Select one Vulkan driver with VK_DRIVER_FILES and GPU=1' >&2; exit 1; }
				printf '%s\n' "$$VK_DRIVER_FILES" >"$$dir/driver"
				cases+=($(TABLES)) ;;
			*) exit 1 ;;
		esac
		sha256sum "bin/$$(jq -er ".$$p.binary" ../pins.json)" >>"$$dir/binaries.sha256"
	done
	test "$${#cases[@]}" -gt 0
	printf '%s\n' "$$host" >"$$dir/host"
	cp compiler "$$dir/"
	sha256sum bench $(if $(filter 1,$(GPU)),bench_gpu) >>"$$dir/binaries.sha256"
	for r in $$(seq $(ROUNDS)); do
		for c in "$${cases[@]}"; do
			order="peer ours"
			if ((r%2==0)); then order="ours peer"; fi
			for side in $$order; do
				echo "$$r $$c $$side $$(cut -d' ' -f1 /proc/loadavg)" >>"$$dir/order.txt"
				case $$c.$$side in
					*-*.peer)
						CRITERION_HOME="$$PWD/$$dir/criterion-$$r" $(PIN) bin/dashboard_table --bench "DashboardTable/frame/$$c$$" >"$$dir/gpui/$$c-$$r.log" 2>&1
						mkdir -p "$$dir/gpui/$$r/$$c/base"
						cp "$$dir/criterion-$$r/DashboardTable/frame/$$c/base/sample.json" "$$dir/gpui/$$r/$$c/base/" ;;
					*-*.ours) $(PIN) ./bench_gpu run gpui.submitted.$${c/refresh/repaint} font=fonts/IBMPlexSans-Regular.ttf strong=fonts/IBMPlexSans-SemiBold.ttf to="$${dir#out/}/ours.jsonl" "$${id[@]}" ;;
					*.peer) $(PIN) bin/perf-bench --filter "$$c" --runs 11 --out "$$dir/rune/$$c-$$r.json" ;;
					*.ours) $(PIN) ./bench run rune.$$c font=fonts/Inter-Regular.ttf strong=fonts/Inter-Medium.ttf to="$${dir#out/}/ours.jsonl" "$${id[@]}" ;;
				esac
			done
		done
	done
	printf '%s\n' "$${dir#out/}" >latest

RUN ?= $(shell head -1 target/latest)
pair:
	@cd target
	run="$(RUN)"
	[[ $$run =~ ^[[:alnum:]][[:alnum:]_.-]*$$ ]]
	dir="out/$$run"
	host=$$(head -1 "$$dir/host")
	n=$$(awk 'END {print $$1}' "$$dir/order.txt")
	[[ $$n -ge 3 && -n $$host ]]
	test -s "$$dir/binaries.sha256"
	jq -se --arg rev "$(UI)" --arg host "$$host" 'length>0 and all(.origin.revision==$$rev and .origin.host==$$host and .origin.profile=="release" and .faults==[])' "$$dir/ours.jsonl" >/dev/null
	: >"$$dir/peers.jsonl"
	: >"$$dir/pair.txt"
	cases=()
	if grep -q ' bin/perf-bench$$' "$$dir/binaries.sha256"; then cases+=($(CASES)); fi
	if grep -q ' bin/dashboard_table$$' "$$dir/binaries.sha256"; then cases+=($(TABLES)); fi
	[[ $$(wc -l <"$$dir/ours.jsonl") -eq $$((n * $${#cases[@]})) ]]
	[[ $$(wc -l <"$$dir/order.txt") -eq $$((2 * n * $${#cases[@]})) ]]
	for c in "$${cases[@]}"; do
		files=()
		if [[ $$c = *-* ]]; then
			p=gpui
			test -s "$$dir/driver"
			work=gpui.submitted.$${c/refresh/repaint}
			for r in $$(seq "$$n"); do
				grep -Fxq "GPUI bench report (all observed iterations): DashboardTable/frame/$$c" "$$dir/gpui/$$c-$$r.log"
				grep -A1 'GPU frame time:' "$$dir/gpui/$$c-$$r.log" | grep -Eq 'samples: [1-9]'
				files+=("$$run/gpui/$$r/$$c/base/sample.json")
			done
		else
			p=rune
			work=rune.$$c
			for r in $$(seq "$$n"); do files+=("$$run/rune/$$c-$$r.json"); done
		fi
		bin=$$(jq -er ".$$p.binary" ../pins.json)
		sha=$$(awk -v path="bin/$$bin" '$$2==path {print $$1}' "$$dir/binaries.sha256")
		renderer=$$(jq -ser --arg w "$$work" --argjson n "$$n" '
			map(select(.workload==$$w)) | select(length==$$n) | map(.renderer) | unique | select(length==1) | .[0]' "$$dir/ours.jsonl")
		jq -c --arg p "$$p" --arg c "$$c" --arg work "$$work" --arg host "$$host" --arg sha "$$sha" --arg renderer "$$renderer" '
			.[$$p] | ($$p=="gpui") as $$gpu |
			(if $$gpu then [1280,800,0,0] else .cases[$$c] end) as $$s |
			{schema:"hirsel.ui.peer/2",peer:$$p,license,source,revision,benchmark:$$c,binary_sha256:$$sha,
			workload:$$work,host:$$host,renderer:(if $$gpu then $$renderer else "none" end),
			boundary:(if $$gpu then "cpu: input to frame submitted offscreen, not waiting for the gpu" else "cpu: input to draw list" end),
			clock:"elapsed time of a sample divided by its operations",
			inputs:{width:$$s[0],height:$$s[1],scale:2,fonts:[.fonts[]],warmup:$$s[2],samples:(if $$gpu then 10 else 11 end),ops:$$s[3],growing:$$gpu},
			differences:(if $$c|endswith("-30") then ["GPU waits included only by GPUI at 30 rows"] else [] end),rounds:[]}' ../pins.json >"$$dir/descriptor.json"
		./bench import "$$run/descriptor.json" "$${files[@]}" to="$$run/peers.jsonl"
	done
	rm "$$dir/descriptor.json"
	status=0
	rm -f "$$dir/table.md"
	./bench pair "$$run/ours.jsonl" "$$run/peers.jsonl" >"$$dir/pair.txt" 2>"$$dir/pair.err" || status=$$?
	head -n 100 "$$dir/pair.txt"
	if ((status)); then
		if [[ $$(head -1 "$$dir/pair.err") != 'error: Refused' ]]; then
			head -n 10 "$$dir/pair.err" >&2
			exit "$$status"
		fi
		[[ $$(grep -c 'NO RATIO:' "$$dir/pair.txt") = 3 && $$(grep -c 'NO RATIO: GPU waits included only by GPUI at 30 rows$$' "$$dir/pair.txt") = 3 ]] || exit "$$status"
	fi
	[[ $$(grep -c ' and ' "$$dir/pair.txt") = $${#cases[@]} ]]
	awk 'BEGIN {print "| Workload | Peer | Hirsel (ns) | Peer (ns) | Hirsel / peer |"; print "|---|---|---:|---:|---:|"}
		$$2=="and" {name=$$1; peer=$$3 " " $$4}
		$$1=="ours" && $$2=="median" {h=$$3}
		$$1!="ours" && $$2=="median" {p=$$3}
		$$2=="takes" {printf "| %s | %s | %s | %s | %.3f |\n",name,peer,h,p,h/p}
		$$1=="NO" {printf "| %s | %s | — | — | GPU waits |\n",name,peer}' "$$dir/pair.txt" | tee "$$dir/table.md"
