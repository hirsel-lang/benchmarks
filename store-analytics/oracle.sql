SET threads = 2;

CREATE TEMP TABLE sales AS
SELECT n AS seq,
       ['shop', 'web', 'app'][1 + n % 3] AS channel,
       n % 97 AS customer,
       500 + n * 43 % 12000 AS cents,
       CASE WHEN n % 7 = 0 THEN 10 + n % 200 END AS discount
FROM range(3811) r(n);

CREATE TEMP TABLE expected AS
SELECT phase, cursor, parts, batches, channel,
       count(*) AS sales, count(DISTINCT customer) AS buyers,
       sum(cents) AS gross_cents, count(discount) AS discounts,
       sum(discount) AS discount_cents
FROM (VALUES ('initial',  2573, 6, 26),
             ('compact',  2573, 4, 25),
             ('retained', 2573, 6, 26),
             ('prefix',   3082, 5, 30),
             ('resumed',  3811, 7, 37)) cuts(phase, cursor, parts, batches)
JOIN sales ON seq < cursor
GROUP BY ALL;

CREATE TEMP TABLE actual AS FROM read_csv('result.csv', header = true);
CREATE TEMP TABLE wrong_groups AS
(SELECT * FROM expected EXCEPT ALL SELECT * FROM actual)
UNION ALL
(SELECT * FROM actual EXCEPT ALL SELECT * FROM expected);

CREATE TEMP TABLE disk AS
WITH bounds AS (
    SELECT file_name AS filename,
           (max(decode(value)) FILTER (WHERE decode(key) = 'hirsel.first'))::BIGINT AS lo,
           (max(decode(value)) FILTER (WHERE decode(key) = 'hirsel.next'))::BIGINT AS hi
    FROM parquet_kv_metadata('sales-*/archive/*.parquet')
    GROUP BY file_name
)
SELECT filename, lo, hi, lo + file_row_number AS position,
       count(*) OVER (PARTITION BY filename) AS file_rows,
       seq, channel, customer, cents, discount
FROM read_parquet('sales-*/archive/*.parquet', filename = true, file_row_number = true)
LEFT JOIN bounds USING (filename);

CREATE TEMP TABLE payload AS SELECT seq, channel, customer, cents, discount FROM disk;
CREATE TEMP TABLE wrong_rows AS
(SELECT * FROM sales EXCEPT ALL SELECT * FROM payload)
UNION ALL
(SELECT * FROM payload EXCEPT ALL SELECT * FROM sales);

WITH proof AS (
    SELECT (SELECT count(*) FROM actual) AS answers,
           (SELECT count(*) FROM wrong_groups) AS group_errors,
           count(DISTINCT filename) AS files, count(*) AS rows_read,
           count(DISTINCT seq) AS unique_seqs, min(seq) AS first_seq, max(seq) AS last_seq,
           count(*) FILTER (WHERE (position = seq AND hi - lo = file_rows) IS NOT TRUE) AS range_errors,
           (SELECT count(*) FROM wrong_rows) AS payload_errors
    FROM disk
)
SELECT *, CASE WHEN answers = 15 AND group_errors = 0 AND files = 7 AND rows_read = 3811
                   AND unique_seqs = rows_read AND range_errors = 0 AND payload_errors = 0
               THEN 'PASS' ELSE error('archive or grouped answers differ') END AS result
FROM proof;
