HIRSEL ?= hirsel
CPU ?= 25
SQLITE_LIBS ?= -lsqlite3
.PHONY: measure test check
measure:
	mkdir -p target
	$(HIRSEL) build . --release --locked -o target/hirsel
	$(CXX) $(CPPFLAGS) -O3 -std=c++17 peer.cpp $(SQLITE_LIBS) -o target/fts5
	target/hirsel generate
	@set -e; for i in 1 2 3; do \
	  for e in hirsel fts5; do \
	    taskset -c $(CPU) target/$$e >target/$$e.$$i; \
	    cut -d' ' -f1,2,4- target/$$e.$$i >target/$$e.check; \
	  done; cmp target/hirsel.check target/fts5.check; \
	done
	sha256sum target/articles.txt target/*.check
	@set -e; for e in hirsel fts5; do \
	  awk '$$1=="build" {print $$2*1e9/$$3}' target/$$e.[123] | sort -n | \
	    awk -v e=$$e 'NR==2 {printf "%s %.0f docs/s\n",e,$$1} END {exit NR!=3}'; \
	  for q in 0 1 2; do \
	    awk -v q=$$q '$$1=="query" && $$2%3==q {print $$3}' target/$$e.[123] | sort -n | \
	    awk -v e=$$e -v q=$$q 'NR==150 {p=$$1} NR==297 {printf "%s %s p50 %.3f ms p99 %.3f ms\n",e,q,p/1e6,$$1/1e6} END {exit NR!=300}'; \
	  done; \
	done

test:
	$(HIRSEL) test . --all --locked --grant Clock --grant Random

check: test
