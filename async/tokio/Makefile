RUSTC ?= $(shell command -v rustc 2>/dev/null || echo "$$HOME/.cargo/bin/rustc")

TOKIO_VER := 1.53.2
TOKIO_SHA256 := e95f91fcc7a621e8b030f6aa23c71fe9838ae2fb4d8118b75602a328f5144044
TOKIO_URL := https://static.crates.io/crates/tokio/tokio-$(TOKIO_VER).crate

PPL_VER := 0.2.19
PPL_SHA256 := f120c8d5021b34abd2f2ffd7ee96687cbcd6c54a3e68d86b6169f4a5cd480ffe
PPL_URL := https://static.crates.io/crates/pin-project-lite/pin-project-lite-$(PPL_VER).crate

TOKIO_CRATE := target/crates/tokio-$(TOKIO_VER).crate
PPL_CRATE := target/crates/pin-project-lite-$(PPL_VER).crate

TOKIO_SRC := target/vendor/tokio-$(TOKIO_VER)/src/lib.rs
PPL_SRC := target/vendor/pin-project-lite-$(PPL_VER)/src/lib.rs

PPL_RLIB := target/deps/libpin_project_lite.rlib
TOKIO_RLIB := target/deps/libtokio.rlib
BIN := target/async_stress_tokio

TOKIO_CFGS := \
	--cfg 'feature="rt"' \
	--cfg 'feature="rt-multi-thread"' \
	--cfg 'feature="sync"' \
	--cfg 'feature="time"' \
	--cfg 'feature="test-util"'

.PHONY: all build clean
.DELETE_ON_ERROR:

all: build

build: $(BIN)

$(TOKIO_CRATE):
	@mkdir -p target/crates
	@cached=$$(ls "$$HOME"/.cargo/registry/cache/index.crates.io-*/tokio-$(TOKIO_VER).crate 2>/dev/null | head -n 1); \
	if [ -n "$$cached" ] && printf '%s  %s\n' "$(TOKIO_SHA256)" "$$cached" | sha256sum -c --status; then \
		cp "$$cached" "$@"; \
	else \
		curl -fsSL "$(TOKIO_URL)" -o "$@"; \
	fi
	@printf '%s  %s\n' "$(TOKIO_SHA256)" "$@" | sha256sum -c --status

$(PPL_CRATE):
	@mkdir -p target/crates
	@cached=$$(ls "$$HOME"/.cargo/registry/cache/index.crates.io-*/pin-project-lite-$(PPL_VER).crate 2>/dev/null | head -n 1); \
	if [ -n "$$cached" ] && printf '%s  %s\n' "$(PPL_SHA256)" "$$cached" | sha256sum -c --status; then \
		cp "$$cached" "$@"; \
	else \
		curl -fsSL "$(PPL_URL)" -o "$@"; \
	fi
	@printf '%s  %s\n' "$(PPL_SHA256)" "$@" | sha256sum -c --status

$(TOKIO_SRC): $(TOKIO_CRATE)
	@mkdir -p target/vendor
	@rm -rf target/vendor/tokio-$(TOKIO_VER)
	@tar -xzf "$(TOKIO_CRATE)" -C target/vendor
	@touch "$@"

$(PPL_SRC): $(PPL_CRATE)
	@mkdir -p target/vendor
	@rm -rf target/vendor/pin-project-lite-$(PPL_VER)
	@tar -xzf "$(PPL_CRATE)" -C target/vendor
	@touch "$@"

$(PPL_RLIB): $(PPL_SRC)
	@mkdir -p target/deps
	"$(RUSTC)" --edition=2018 --crate-name pin_project_lite --crate-type lib \
		-C opt-level=3 \
		"$(PPL_SRC)" -o "$@"

$(TOKIO_RLIB): $(TOKIO_SRC) $(PPL_RLIB)
	@mkdir -p target/deps
	"$(RUSTC)" --edition=2021 --crate-name tokio --crate-type lib \
		-C opt-level=3 \
		$(TOKIO_CFGS) \
		--extern pin_project_lite="$(PPL_RLIB)" \
		-L dependency=target/deps \
		"$(TOKIO_SRC)" -o "$@"

$(BIN): src/main.rs $(TOKIO_RLIB)
	"$(RUSTC)" --edition=2021 --crate-name async_stress_tokio --crate-type bin \
		-C opt-level=3 -C lto=thin -C codegen-units=1 \
		--extern tokio="$(TOKIO_RLIB)" \
		-L dependency=target/deps \
		src/main.rs -o "$@"

clean:
	rm -rf target
