# Linux x86-64. Run from this directory or use make -C bench/core-std.
OUT := ../../target/live
HIRSEL ?= hirsel
BUILD_CPUS ?= 0,1
CARGO ?= cargo
RING ?= $(firstword $(wildcard $(HOME)/.cargo/registry/src/*/ring-0.17.14))
BUILD = cd ../.. && HIRSEL_MAX_JOBS=2 taskset -c $(BUILD_CPUS) $(if $(findstring /,$(HIRSEL)),$(abspath $(HIRSEL)),$(HIRSEL)) build --release
CCFLAGS = -O3 -std=gnu11 -Wall -Wextra -Werror
.PHONY: all live check
all: $(OUT)/direct $(OUT)/stream $(OUT)/pair $(OUT)/ring-rsa

$(OUT):
	mkdir -p -m 700 $@

$(OUT)/direct: $(wildcard hirsel/*.hirsel) hirsel/hirsel.hdata hirsel/hirsel.lock | $(OUT)
	$(BUILD) --approve sha256:4c86d487bed076d57effe287a5b801b20433dcff8def8329b7bc8365e33428ca bench/core-std/hirsel -o $(abspath $@)

# The client grant pins the exact root, so a new chain also rebuilds the client.
ifeq ($(shell test -s $(OUT)/leaf.key && openssl x509 -in $(OUT)/leaf.pem -checkend 3600 -noout >/dev/null 2>&1 && echo valid),)
.PHONY: renew
$(OUT)/ca.pem: renew
endif
$(OUT)/ca.pem: | $(OUT)
	cd $(OUT) && umask 077 && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 7 -subj /CN=LoopbackCA -keyout ca.key -out ca.pem -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign
	cd $(OUT) && umask 077 && openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj /CN=localhost -out leaf.csr -keyout leaf.key
	cd $(OUT) && printf 'subjectAltName=DNS:localhost\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n' >leaf.ext && openssl x509 -req -in leaf.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 6 -extfile leaf.ext -out leaf.pem

$(OUT)/stream: ../objstore/client.hirsel ../objstore/stream.hirsel ../objstore/hirsel.hdata ../objstore/hirsel.lock $(OUT)/ca.pem
	$(BUILD) bench/objstore --grant Stdin --grant Stdout --grant Clock --grant ReadOnlyDir=. \
	  --grant "Net=Connect 127.0.0.1/32 1024-65535;Tls localhost 1024-65535 Roots=sha256:$$(sha256sum $(abspath $(OUT))/ca.pem | cut -d' ' -f1)" -o $(abspath $@)

$(OUT)/pair: reference.c measure.h ../objstore/peer.h ring.h | $(OUT)
	test -f "$(RING)/pregenerated/aes-gcm-avx2-x86_64-elf.S"
	mkdir -p $(OUT)/ring_core_generated
	touch $(OUT)/ring_core_generated/prefix_symbols_asm.h
	$(CC) $(CCFLAGS) -I$(OUT) -I$(RING)/include reference.c \
	  $(RING)/pregenerated/aes-gcm-avx2-x86_64-elf.S $(RING)/pregenerated/aesni-x86_64-elf.S \
	  -lssl -lcrypto -l:libzstd.so.1 -o $@

$(OUT)/ring-rsa: ring-rsa/src/main.rs ring-rsa/Cargo.toml ring-rsa/Cargo.lock | $(OUT)
	+taskset -c $(BUILD_CPUS) $(CARGO) build --release --locked --offline --manifest-path ring-rsa/Cargo.toml --target-dir ../../target/ring-rsa
	cp ../../target/ring-rsa/release/ring-rsa $@

live: all
	cd $(OUT) && ./pair $(FLAGS)
check: all
	cd $(OUT) && ./pair --samples 1 --smoke --aes-tls
