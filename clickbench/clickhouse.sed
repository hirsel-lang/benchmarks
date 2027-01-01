# Adapts ClickBench's DuckDB queries to ClickHouse, with the changes in
# reference/NOTICE.md, and prints every field in the peer's form.
3s/AVG(/SUM(/
4s/AVG(UserID)/SUM(toInt128(UserID)), COUNT(*)/
10s/AVG(/SUM(/
18s/ LIMIT/ ORDER BY 1, 2 LIMIT/
19s/extract(minute FROM EventTime)/toMinute(EventTime)/
24s/ LIMIT/, tuple(*) LIMIT/
25s/ LIMIT/, SearchPhrase LIMIT/
28,29s/AVG(STRLEN(/SUM(length(/
28,29s/STRLEN(/length(/g
28,29s/ORDER BY l DESC/ORDER BY intDiv(l * toUInt128('18446744073709551616'), c) DESC/
29s/\\/\\\\/g
29s/\/\.\*\$/\/[^\\n]*$/
31,33s/AVG(/SUM(/
43s/DATE_TRUNC('minute', EventTime)/toStartOfMinute(EventTime)/g
12s/ DESC/&, 1, 2/
15s/ DESC/&, 1, 2/
17s/ DESC/&, 1, 2/
19s/ DESC/&, 1, 2, 3/
31,33s/ DESC/&, 1, 2/
35s/ DESC/&, 1, 2/
40s/ DESC/&, 1, 2, 3, 4, 5/
41,42s/ DESC/&, 1, 2/
/ DESC, 1/!s/ DESC/&, 1/
s/^\(.*\);$/SELECT * APPLY(x -> multiIf(toTypeName(x) = 'String', hex(x), toTypeName(x) = 'Date', toString(reinterpretAsUInt16(x)), toTypeName(x) LIKE 'DateTime%', toString(reinterpretAsUInt32(x)), toString(x))) FROM (\1);/
