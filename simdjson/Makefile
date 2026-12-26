HIRSEL ?= hirsel
CPU ?= 25
SIMDJSON_LIBS ?= -lsimdjson
RUN := taskset -c $(CPU)

.PHONY: measure test check
measure:
	mkdir -p target
	$(HIRSEL) build . --release --locked -o target/hirsel
	$(CXX) $(CPPFLAGS) -O3 -std=c++17 peer.cpp $(SIMDJSON_LIBS) -o target/simdjson
ifeq ($(DATA),)
	target/hirsel generate
else
	cp "$(DATA)"/canada.json "$(DATA)"/twitter.json "$(DATA)"/citm_catalog.json target/
endif
	@set -e; for i in 1 2 3; do \
	  for e in hirsel simdjson; do \
	    $(RUN) target/$$e > target/$$e.$$i; cut -d' ' -f1-3 target/$$e.$$i >target/$$e.check; \
	  done; cmp target/hirsel.check target/simdjson.check; \
	  if test -z "$(DATA)"; then for f in canada twitter citm_catalog; do \
	    cmp target/$$f.hirsel.json target/$$f.peer.json; \
	  done; fi; \
	done
	@cat target/hirsel.check
	@echo 'engine input stage ms MB/s GB/s'
	@for e in hirsel simdjson; do awk -v engine=$$e -f report.awk target/$$e.[123]; done

test:
	$(HIRSEL) test . --all --locked

check: test
