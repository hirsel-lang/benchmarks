HIRSEL ?= $(shell if [ -x "$$HOME/.cache/hirsel/compiler-kit/hirsel" ]; then echo "$$HOME/.cache/hirsel/compiler-kit/hirsel"; else echo hirsel; fi)
TARGET_CPU ?= x86-64-v3
RUST_TARGET_CPU ?= x86-64-v3
ROUNDS ?= 11
SEED ?= 12345
PIN_CPU ?=

PIN_FLAG := $(if $(PIN_CPU),--pin-cpu $(PIN_CPU),)

.PHONY: test build build-baseline verify measure

test:
	"$(HIRSEL)" test . --all --locked --local

build:
	"$(HIRSEL)" build . --release --target-cpu "$(TARGET_CPU)" --locked --offline --local -o target/hirsel

build-baseline:
	"$(HIRSEL)" build . --release --target-cpu baseline --locked --offline --local -o target/hirsel-baseline

verify:
	python3 run.py --hirsel "$(HIRSEL)" --target-cpu "$(TARGET_CPU)" --rust-target-cpu "$(RUST_TARGET_CPU)" --verify-only

measure:
	python3 run.py --hirsel "$(HIRSEL)" --target-cpu "$(TARGET_CPU)" --rust-target-cpu "$(RUST_TARGET_CPU)" --rounds "$(ROUNDS)" --seed "$(SEED)" $(PIN_FLAG)
