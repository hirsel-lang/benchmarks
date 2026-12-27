use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OpenFlags, params};
use serde_json::json;
use std::collections::HashSet;
use std::fs::{self, File};
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};
use tantivy::collector::TopDocs;
use tantivy::query::{BooleanQuery, Occur, TermQuery};
use tantivy::schema::{FAST, Field, IndexRecordOption, Schema, TextFieldIndexing, TextOptions};
use tantivy::tokenizer::TextAnalyzer;
use tantivy::{Index, IndexReader, ReloadPolicy, Searcher, Term, doc};

const TOP: usize = 10;
const TANTIVY_WRITER_BYTES: usize = 256 << 20;
const SQLITE_QUERY: &str =
    "SELECT rowid FROM docs WHERE docs MATCH ?1 AND rank MATCH 'bm25()' ORDER BY rank LIMIT 10";

#[derive(Clone, Copy)]
enum Engine {
    Tantivy,
    Sqlite,
}

enum Built {
    Tantivy {
        reader: IndexReader,
        tokenizer: &'static str,
        body: Field,
    },
    Sqlite {
        path: PathBuf,
        identical: bool,
    },
}

enum Query {
    Tantivy {
        searcher: Searcher,
        analyzer: TextAnalyzer,
        body: Field,
    },
    Sqlite {
        db: Connection,
        identical: bool,
    },
}

fn strings(data: &[u8]) -> Result<Vec<&str>> {
    let mut rest = data;
    let mut strings = Vec::new();
    while !rest.is_empty() {
        let (size, tail) = rest.split_at_checked(8).context("truncated string size")?;
        let size = usize::try_from(u64::from_le_bytes(size.try_into()?))?;
        let (string, tail) = tail.split_at_checked(size).context("truncated string")?;
        strings.push(std::str::from_utf8(string)?);
        rest = tail;
    }
    Ok(strings)
}

fn documents(
    input: &Path,
    shards: usize,
    mut push: impl FnMut(u64, &str) -> Result<()>,
) -> Result<u64> {
    let mut id = 0;
    for i in 0..shards {
        let raw = fs::read(input.join(format!("docs-{i}.bin")))?;
        for body in strings(&raw)? {
            id += 1;
            push(id, body)?;
        }
    }
    Ok(id)
}

impl Built {
    fn open(&self) -> Result<Query> {
        match self {
            Self::Tantivy {
                reader,
                tokenizer,
                body,
            } => {
                let searcher = reader.searcher();
                let analyzer = searcher
                    .index()
                    .tokenizers()
                    .get(tokenizer)
                    .context("tokenizer")?;
                Ok(Query::Tantivy {
                    searcher,
                    analyzer,
                    body: *body,
                })
            }
            Self::Sqlite { path, identical } => {
                let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
                db.execute_batch("PRAGMA cache_size=-262144; PRAGMA temp_store=MEMORY;")?;
                if !identical {
                    db.execute_batch(
                        "CREATE VIRTUAL TABLE temp.query_text USING fts5(body, tokenize='unicode61');
                         CREATE VIRTUAL TABLE temp.query_terms USING fts5vocab(query_text, instance);",
                    )?;
                }
                Ok(Query::Sqlite {
                    db,
                    identical: *identical,
                })
            }
        }
    }
}

fn build(
    engine: Engine,
    identical: bool,
    input: &Path,
    shards: usize,
    dir: &Path,
) -> Result<(Built, u64)> {
    match engine {
        Engine::Tantivy => {
            let tokenizer = if identical { "whitespace" } else { "default" };
            let mut schema = Schema::builder();
            let body = schema.add_text_field(
                "body",
                TextOptions::default().set_indexing_options(
                    TextFieldIndexing::default()
                        .set_tokenizer(tokenizer)
                        .set_index_option(IndexRecordOption::WithFreqs),
                ),
            );
            let key = schema.add_u64_field("key", FAST);
            let index = Index::create_in_dir(dir, schema.build())?;
            let mut writer = index.writer_with_num_threads(1, TANTIVY_WRITER_BYTES)?;
            let count = documents(input, shards, |id, text| {
                writer.add_document(doc!(body => text, key => id))?;
                Ok(())
            })?;
            writer.commit()?;
            writer.wait_merging_threads()?;
            let reader = index
                .reader_builder()
                .reload_policy(ReloadPolicy::Manual)
                .try_into()?;
            println!(
                "{}",
                json!({"kind": "settings", "tokenizer": tokenizer, "writer_threads": 1,
                       "writer_bytes": TANTIVY_WRITER_BYTES, "index_record": "WithFreqs"})
            );
            Ok((
                Built::Tantivy {
                    reader,
                    tokenizer,
                    body,
                },
                count,
            ))
        }
        Engine::Sqlite => {
            let path = dir.join("fts.sqlite");
            let mut db = Connection::open(&path)?;
            db.execute_batch(
                "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA cache_size=-262144;
                 CREATE VIRTUAL TABLE docs USING fts5(body, tokenize='unicode61');",
            )?;
            let journal: String = db.query_row("PRAGMA journal_mode", [], |r| r.get(0))?;
            let synchronous: i64 = db.query_row("PRAGMA synchronous", [], |r| r.get(0))?;
            ensure!(
                journal == "wal" && synchronous == 2,
                "SQLite durability setting mismatch"
            );
            let cache_size: i64 = db.query_row("PRAGMA cache_size", [], |r| r.get(0))?;
            let tx = db.transaction()?;
            let count = {
                let mut insert = tx.prepare("INSERT INTO docs(rowid, body) VALUES (?1, ?2)")?;
                documents(input, shards, |id, body| {
                    insert.execute(params![i64::try_from(id)?, body])?;
                    Ok(())
                })?
            };
            tx.commit()?;
            db.execute("INSERT INTO docs(docs) VALUES ('optimize')", [])?;
            db.execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")?;
            db.close().map_err(|(_, error)| error)?;
            println!(
                "{}",
                json!({"kind": "settings", "journal_mode": journal, "synchronous": synchronous,
                       "cache_size": cache_size, "tokenizer": "unicode61",
                       "sqlite_version": rusqlite::version()})
            );
            Ok((Built::Sqlite { path, identical }, count))
        }
    }
}

impl Query {
    fn search(&mut self, text: &str) -> Result<Vec<u64>> {
        match self {
            Self::Tantivy {
                searcher,
                analyzer,
                body,
            } => {
                let mut stream = analyzer.token_stream(text);
                let mut seen = HashSet::new();
                let mut terms = Vec::new();
                while let Some(token) = stream.next() {
                    if seen.insert(token.text.clone()) {
                        let term = Term::from_field_text(*body, &token.text);
                        terms.push((
                            Occur::Should,
                            Box::new(TermQuery::new(term, IndexRecordOption::WithFreqs))
                                as Box<dyn tantivy::query::Query>,
                        ));
                    }
                }
                if terms.is_empty() {
                    return Ok(Vec::new());
                }
                let query = BooleanQuery::new(terms);
                searcher
                    .search(&query, &TopDocs::with_limit(TOP).order_by_score())?
                    .into_iter()
                    .map(|(_, address)| {
                        let ids = searcher
                            .segment_reader(address.segment_ord)
                            .fast_fields()
                            .u64("key")?;
                        ids.first(address.doc_id).context("missing key")
                    })
                    .collect()
            }
            Self::Sqlite { db, identical } => {
                let mut terms = Vec::new();
                let mut seen = HashSet::new();
                if *identical {
                    terms.extend(
                        text.split_ascii_whitespace()
                            .filter(|term| seen.insert(*term))
                            .map(str::to_owned),
                    );
                } else {
                    db.execute("DELETE FROM temp.query_text", [])?;
                    db.execute("INSERT INTO temp.query_text(body) VALUES (?1)", [text])?;
                    let mut stmt =
                        db.prepare_cached("SELECT term FROM temp.query_terms ORDER BY \"offset\"")?;
                    let rows = stmt.query_map([], |row| row.get::<_, String>(0))?;
                    let mut native_seen = HashSet::new();
                    for term in rows {
                        let term = term?;
                        if native_seen.insert(term.clone()) {
                            terms.push(term);
                        }
                    }
                }
                if terms.is_empty() {
                    return Ok(Vec::new());
                }
                let expression = terms
                    .iter()
                    .map(|t| format!("\"{}\"", t.replace('"', "\"\"")))
                    .collect::<Vec<_>>()
                    .join(" OR ");
                let mut stmt = db.prepare_cached(SQLITE_QUERY)?;
                Ok(stmt
                    .query_map([expression], |row| row.get::<_, i64>(0))?
                    .map(|row| Ok(u64::try_from(row?)?))
                    .collect::<Result<_>>()?)
            }
        }
    }
}

fn wait_until(at: Instant) {
    while let Some(left) = at.checked_duration_since(Instant::now()) {
        if left > Duration::from_micros(200) {
            thread::sleep(left - Duration::from_micros(100));
        } else {
            std::hint::spin_loop();
        }
    }
}

fn nanos(duration: Duration) -> u64 {
    duration
        .as_nanos()
        .try_into()
        .expect("elapsed time fits u64")
}

fn pass(
    built: &Built,
    queries: &[&str],
    schedule: &[u64],
    count: usize,
    threads: usize,
    out: &Path,
) -> Result<()> {
    let open = !schedule.is_empty();
    thread::scope(|scope| -> Result<()> {
        let mut workers = Vec::new();
        for worker in 0..threads {
            let mut query = built.open()?;
            query.search(queries[worker % queries.len()])?;
            let (send, receive) = mpsc::channel();
            let handle = scope.spawn(move || -> Result<u64> {
                let zero: Instant = receive.recv()?;
                wait_until(zero);
                let mut records = Vec::with_capacity(count.div_ceil(threads));
                let mut hits = 0usize;
                for i in (worker..count).step_by(threads) {
                    let intended = if open {
                        schedule[i]
                    } else {
                        nanos(zero.elapsed())
                    };
                    if open {
                        wait_until(zero + Duration::from_nanos(intended));
                    }
                    let start = nanos(zero.elapsed());
                    hits += std::hint::black_box(query.search(queries[i % queries.len()])?).len();
                    let end = nanos(zero.elapsed());
                    records.push([intended, start, end, 0]);
                }
                let end = records.last().context("no operations for worker")?[2];
                std::hint::black_box(hits);
                let kind = if open { "open" } else { "closed" };
                let mut file = BufWriter::new(File::create(
                    out.join(format!("{kind}-{threads}-{worker}.lat")),
                )?);
                for record in records {
                    for value in record {
                        file.write_all(&value.to_le_bytes())?;
                    }
                }
                file.flush()?;
                Ok(end)
            });
            workers.push((send, handle));
        }
        let zero = Instant::now() + Duration::from_millis(20);
        for (send, _) in &workers {
            send.send(zero)?;
        }
        let mut end = 0;
        for (_, handle) in workers {
            end = end.max(
                handle
                    .join()
                    .map_err(|_| anyhow::anyhow!("query worker panicked"))??,
            );
        }
        println!(
            "{}",
            json!({"kind": if open { "open" } else { "closed" },
                             "threads": threads, "ns": end, "ops": count})
        );
        Ok(())
    })
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [engine, mode, input, out, shards, closed] = args.as_slice() else {
        anyhow::bail!("usage: store-bench-bm25 ENGINE MODE INPUT OUTPUT SHARDS CLOSED_OPS");
    };
    let engine = match engine.as_str() {
        "tantivy" => Engine::Tantivy,
        "sqlite-fts5" => Engine::Sqlite,
        _ => anyhow::bail!("unknown engine"),
    };
    let identical = match mode.as_str() {
        "identical" => true,
        "native" => false,
        _ => anyhow::bail!("unknown mode"),
    };
    let input = Path::new(input);
    let out = Path::new(out);
    let dir = out.join("index");
    fs::create_dir(&dir)?;
    let queries = fs::read(input.join("queries.bin"))?;
    let queries = strings(&queries)?;
    ensure!(!queries.is_empty(), "no queries");
    let schedule = fs::read(input.join("open.sched"))?;
    let (schedule, trailing) = schedule.as_chunks::<8>();
    ensure!(trailing.is_empty(), "truncated schedule");
    let schedule: Vec<u64> = schedule.iter().copied().map(u64::from_le_bytes).collect();
    let closed: usize = closed.parse()?;
    ensure!(
        closed >= 8 && schedule.len() >= 8,
        "at least 8 operations per pass"
    );
    let now = Instant::now();
    let (built, count) = build(engine, identical, input, shards.parse()?, &dir)?;
    let build_ns = nanos(now.elapsed());
    let index_bytes = fs::read_dir(&dir)?.try_fold(0, |size, entry| {
        Ok::<_, std::io::Error>(size + entry?.metadata()?.len())
    })?;
    println!(
        "{}",
        json!({"kind": "build", "ns": build_ns, "docs": count, "index_bytes": index_bytes})
    );
    let mut query = built.open()?;
    let mut rankings = BufWriter::new(File::create(out.join("rankings.jsonl"))?);
    for text in &queries {
        serde_json::to_writer(&mut rankings, &query.search(text)?)?;
        rankings.write_all(b"\n")?;
    }
    rankings.flush()?;
    for threads in [1, 8] {
        pass(&built, &queries, &[], closed, threads, out)?;
        pass(&built, &queries, &schedule, schedule.len(), threads, out)?;
    }
    Ok(())
}
