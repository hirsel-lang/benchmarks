HIRSEL ?= hirsel
CPU ?= 25
DUCKDB_LIBS ?= -lduckdb

.PHONY: measure test check
measure:
	mkdir -p target
	$(HIRSEL) build . --release --locked -o target/hirsel
	$(CXX) $(CPPFLAGS) -O3 -std=c++17 peer.cpp $(DUCKDB_LIBS) -o target/duckdb
ifeq ($(HITS),)
	target/hirsel generate
else
	cp --reflink=auto "$(HITS)" target/hits.parquet
endif
	@set -e; for i in 1 2 3; do \
	  for e in hirsel duckdb; do \
	    taskset -c $(CPU) target/$$e >target/$$e.$$i; \
	    cut -d' ' -f1,2 target/$$e.$$i >target/$$e.time.$$i; \
	    cut -d' ' -f1,3- target/$$e.$$i >target/$$e.check; \
	  done; cmp target/hirsel.check target/duckdb.check; \
	done
	sha256sum target/hits.parquet target/*.check
	@echo 'engine query median_ms'
	@for e in hirsel duckdb; do \
	  paste target/$$e.time.[123] | awk -v e=$$e '{a=$$2;b=$$4;c=$$6; \
	    m=a>b?(c>a?a:(c>b?c:b)):(c>b?b:(c>a?c:a));printf "%s %s %.3f\n",e,$$1,m/1e6}'; \
	done

test:
	$(HIRSEL) test . --all --locked --grant Dir=.

check: test
