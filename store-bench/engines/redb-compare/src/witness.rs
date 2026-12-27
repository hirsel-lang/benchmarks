//! Records what every reader hands `benchmark()`, whose own checks accept a reordered scan
//! and swapped point reads: one ordered fold per reader over each value's first word.

use redb_bench::*;
use std::sync::Mutex;

pub struct Witness<D>(pub D);
pub struct Connection<C>(C);
pub struct Transaction<R>(R);
pub struct Reader<T> {
    inner: T,
    seen: Seen,
}
pub struct Iter<'a, I> {
    inner: I,
    seen: &'a mut Seen,
}

#[derive(Default)]
struct Seen {
    rows: u64,
    fold: u64,
}

static SEEN: Mutex<Vec<String>> = Mutex::new(Vec::new());

impl Seen {
    fn row(&mut self, value: &[u8]) {
        let word = u64::from_le_bytes(value[..8].try_into().unwrap());
        self.rows += 1;
        self.fold = self.fold.wrapping_mul(0x9e37_79b9_7f4a_7c15).wrapping_add(word);
    }
}

/// The folds by phase. Readers finish in phase order, and in any order inside one.
pub fn reads() -> serde_json::Value {
    let mut seen = std::mem::take(&mut *SEEN.lock().unwrap()).into_iter();
    let mut out = serde_json::Map::new();
    for (phase, readers) in [
        ("random reads".to_string(), 3),
        ("random range reads".to_string(), 3),
    ]
    .into_iter()
    .chain([4, 8, 16, 32].map(|n| (format!("random reads ({n} threads)"), n)))
    {
        out.insert(phase, seen.by_ref().take(readers).collect());
    }
    assert!(seen.next().is_none(), "a reader outside the read phases");
    out.into()
}

impl<D: BenchDatabase> BenchDatabase for Witness<D> {
    type C<'db>
        = Connection<D::C<'db>>
    where
        Self: 'db;
    fn db_type_name() -> &'static str {
        D::db_type_name()
    }
    fn connect(&self) -> Self::C<'_> {
        Connection(self.0.connect())
    }
    fn compact(&mut self) -> bool {
        self.0.compact()
    }
}

impl<C: BenchDatabaseConnection> BenchDatabaseConnection for Connection<C> {
    type W<'db>
        = C::W<'db>
    where
        Self: 'db;
    type R<'db>
        = Transaction<C::R<'db>>
    where
        Self: 'db;
    fn set_sync(&mut self, sync: bool) -> bool {
        self.0.set_sync(sync)
    }
    fn write_transaction(&self) -> Self::W<'_> {
        self.0.write_transaction()
    }
    fn read_transaction(&self) -> Self::R<'_> {
        Transaction(self.0.read_transaction())
    }
}

impl<R: BenchReadTransaction> BenchReadTransaction for Transaction<R> {
    type T<'txn>
        = Reader<R::T<'txn>>
    where
        Self: 'txn;
    fn get_reader(&self) -> Self::T<'_> {
        Reader {
            inner: self.0.get_reader(),
            seen: Seen::default(),
        }
    }
}

impl<T: BenchReader> BenchReader for Reader<T> {
    type Output<'out>
        = T::Output<'out>
    where
        Self: 'out;
    type Iterator<'out>
        = Iter<'out, T::Iterator<'out>>
    where
        Self: 'out;
    fn get<'a>(&'a mut self, key: &[u8]) -> Option<Self::Output<'a>> {
        let value = self.inner.get(key)?;
        self.seen.row(value.as_ref());
        Some(value)
    }
    fn range_from<'a>(&'a mut self, start: &'a [u8]) -> Self::Iterator<'a> {
        Iter {
            inner: self.inner.range_from(start),
            seen: &mut self.seen,
        }
    }
    fn len(&mut self) -> u64 {
        self.inner.len()
    }
}

impl<T> Drop for Reader<T> {
    fn drop(&mut self) {
        if self.seen.rows > 0 {
            let line = format!("{} rows, fold {:016x}", self.seen.rows, self.seen.fold);
            SEEN.lock().unwrap().push(line);
        }
    }
}

impl<I: BenchIterator> BenchIterator for Iter<'_, I> {
    type Output<'out>
        = I::Output<'out>
    where
        Self: 'out;
    fn next(&mut self) -> Option<(Self::Output<'_>, Self::Output<'_>)> {
        let (key, value) = self.inner.next()?;
        self.seen.row(value.as_ref());
        Some((key, value))
    }
}
