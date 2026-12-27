# Runs inside the postgres image (make postgres): a tar of the server, its data files and the
# libraries they load, except the C and C++ runtimes, which the measured host provides.
bin=/usr/lib/postgresql/18/bin
ldd $bin/postgres $bin/initdb $bin/psql $bin/pg_isready |
    awk '$2 == "=>" && $3 ~ "^/" { print $3 }' | sort -u |
    grep -Ev '/(libc|libm|libdl|librt|libpthread|libresolv|libgcc_s|libstdc\+\+)\.so' > /tmp/libs
tar chf - -C / usr/lib/postgresql/18 usr/share/postgresql/18 $(sed 's|^/||' /tmp/libs)
