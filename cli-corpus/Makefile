HIRSEL ?= hirsel
TREE_EXT ?= hdata
MODE := $(if $(filter hdata,$(TREE_EXT)),public,v3)
DATA := target/$(MODE)

.PHONY: verify
.DELETE_ON_ERROR:
verify: target/$(MODE).stamp
	cd $(DATA) && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum >../$(MODE).manifest
	cd target && sha256sum -c ../$(MODE).sha256

target/$(MODE).stamp: main.hirsel hirsel.hdata hirsel.lock Makefile $(MODE).sha256
	mkdir -p $(DATA)
	$(HIRSEL) build . --release --dir $(DATA) --grant Args -o target/generate-$(MODE)
	target/generate-$(MODE) "$(TREE_EXT)"
	touch $@
