//! YCSB CoreWorkload's key and operation choice, ported from brianfrankcooper/YCSB at the
//! pinned commit (datasets/MANIFEST.json): ZipfianGenerator, ScrambledZipfianGenerator,
//! SkewedLatestGenerator, UniformLongGenerator, DiscreteGenerator, AcknowledgedCounterGenerator
//! (single client: every insert is acknowledged at once), Utils.fnvhash64 and
//! CoreWorkload.buildKeyName / nextKeynum. Java long arithmetic is kept (wrapping multiply,
//! arithmetic shift, Math.abs, truncating % and (long) casts).
//!
//! Deviations, disclosed in METHOD.md §12:
//!   - one seeded splitmix64 stream per stage replaces ThreadLocalRandom;
//!   - a record is one 1000-byte value, so update and read-modify-write draw no field and
//!     replace the whole record; values come from a per-op value seed, not random bytes.

use crate::trace::{self, Op};

pub struct Rng(u64);

impl Rng {
    pub fn new(seed: u64) -> Self {
        Rng(seed)
    }
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
    /// ThreadLocalRandom.nextDouble: 53 random bits in [0, 1).
    pub fn next_double(&mut self) -> f64 {
        (self.next() >> 11) as f64 * (1.0 / (1u64 << 53) as f64)
    }
    pub fn next_long(&mut self) -> i64 {
        self.next() as i64
    }
}

pub fn fnvhash64(mut val: i64) -> i64 {
    let mut hashval: i64 = 0xCBF2_9CE4_8422_2325u64 as i64;
    for _ in 0..8 {
        let octet = val & 0x00ff;
        val >>= 8;
        hashval ^= octet;
        hashval = hashval.wrapping_mul(1_099_511_628_211);
    }
    hashval.wrapping_abs()
}

/// buildKeyName with zeropadding 1 and hashed insert order (CoreWorkload's defaults).
pub fn key_name(keynum: i64) -> Vec<u8> {
    format!("user{}", fnvhash64(keynum)).into_bytes()
}

const ZIPFIAN_CONSTANT: f64 = 0.99;
const SCRAMBLED_ZETAN: f64 = 26.469_028_201_783_02;
const SCRAMBLED_ITEM_COUNT: i64 = 10_000_000_000;

fn zetastatic(st: i64, n: i64, theta: f64, initial: f64) -> f64 {
    let mut sum = initial;
    for i in st..n {
        sum += 1.0 / ((i + 1) as f64).powf(theta);
    }
    sum
}

pub struct Zipfian {
    items: i64,
    base: i64,
    theta: f64,
    zeta2theta: f64,
    alpha: f64,
    zetan: f64,
    eta: f64,
    countforzeta: i64,
}

impl Zipfian {
    /// ZipfianGenerator(min, max, constant, zetan); the constructor draws one value.
    fn with_zetan(rng: &mut Rng, min: i64, max: i64, theta: f64, zetan: f64) -> Self {
        let items = max - min + 1;
        let zeta2theta = zetastatic(0, 2, theta, 0.0);
        let mut z = Zipfian {
            items,
            base: min,
            theta,
            zeta2theta,
            alpha: 1.0 / (1.0 - theta),
            zetan,
            eta: (1.0 - (2.0 / items as f64).powf(1.0 - theta)) / (1.0 - zeta2theta / zetan),
            countforzeta: items,
        };
        z.next_long(rng, items);
        z
    }

    fn new(rng: &mut Rng, min: i64, max: i64) -> Self {
        let zetan = zetastatic(0, max - min + 1, ZIPFIAN_CONSTANT, 0.0);
        Self::with_zetan(rng, min, max, ZIPFIAN_CONSTANT, zetan)
    }

    fn next_long(&mut self, rng: &mut Rng, itemcount: i64) -> i64 {
        // allowitemcountdecrease is false in CoreWorkload: only growth recomputes zeta.
        if itemcount > self.countforzeta {
            self.zetan = zetastatic(self.countforzeta, itemcount, self.theta, self.zetan);
            self.countforzeta = itemcount;
            self.eta = (1.0 - (2.0 / self.items as f64).powf(1.0 - self.theta))
                / (1.0 - self.zeta2theta / self.zetan);
        }
        let u = rng.next_double();
        let uz = u * self.zetan;
        if uz < 1.0 {
            return self.base;
        }
        if uz < 1.0 + 0.5f64.powf(self.theta) {
            return self.base + 1;
        }
        self.base + (itemcount as f64 * (self.eta * u - self.eta + 1.0).powf(self.alpha)) as i64
    }
}

pub enum KeyChooser {
    Scrambled { zipf: Zipfian, min: i64, itemcount: i64 },
    Latest { zipf: Zipfian },
}

impl KeyChooser {
    fn next(&mut self, rng: &mut Rng, last: i64) -> i64 {
        match self {
            KeyChooser::Scrambled { zipf, min, itemcount } => {
                let items = zipf.items;
                let ret = zipf.next_long(rng, items);
                *min + fnvhash64(ret) % *itemcount
            }
            KeyChooser::Latest { zipf } => last - zipf.next_long(rng, last),
        }
    }
}

#[derive(Clone, Copy)]
pub struct Mix {
    pub read: f64,
    pub update: f64,
    pub insert: f64,
    pub scan: f64,
    pub rmw: f64,
    pub latest: bool,
    pub max_scan: i64,
}

/// workloads/workload{a..f} at the pinned commit.
pub fn mix(w: char) -> Mix {
    let m = Mix { read: 0.0, update: 0.0, insert: 0.0, scan: 0.0, rmw: 0.0, latest: false, max_scan: 1000 };
    match w {
        'a' => Mix { read: 0.5, update: 0.5, ..m },
        'b' => Mix { read: 0.95, update: 0.05, ..m },
        'c' => Mix { read: 1.0, ..m },
        'd' => Mix { read: 0.95, insert: 0.05, latest: true, ..m },
        'e' => Mix { scan: 0.95, insert: 0.05, max_scan: 100, ..m },
        'f' => Mix { read: 0.5, rmw: 0.5, ..m },
        _ => panic!("unknown workload {w}"),
    }
}

/// The load stage: keynums 0 .. recordcount in order (CounterGenerator), hashed keys.
pub fn load(recordcount: i64, seed: u64) -> Vec<Op> {
    let mut rng = Rng::new(seed);
    (0..recordcount)
        .map(|k| Op { op: trace::INSERT, key: key_name(k), scan_len: 0, value_seed: rng.next_long() as u64 })
        .collect()
}

/// One transaction stage of `ops` operations against a store loaded with `recordcount`.
pub fn transactions(w: char, recordcount: i64, ops: i64, seed: u64) -> Vec<Op> {
    let m = mix(w);
    let mut rng = Rng::new(seed);
    // DiscreteGenerator: READ, UPDATE, INSERT, SCAN, READMODIFYWRITE, weights > 0 only.
    let choices: Vec<(f64, u8)> = [(m.read, trace::READ), (m.update, trace::UPDATE),
        (m.insert, trace::INSERT), (m.scan, trace::SCAN), (m.rmw, trace::RMW)]
        .into_iter()
        .filter(|(p, _)| *p > 0.0)
        .collect();
    // AcknowledgedCounterGenerator(recordcount): lastValue starts at recordcount - 1.
    let mut next_insert = recordcount;
    let mut limit = recordcount - 1;
    let insertstart = 0i64;
    let mut chooser = if m.latest {
        let mut zipf = Zipfian::new(&mut rng, 0, limit - 1);
        // SkewedLatestGenerator's constructor draws one value.
        let _ = limit - zipf.next_long(&mut rng, limit);
        KeyChooser::Latest { zipf }
    } else {
        let expectednewkeys = (ops as f64 * m.insert * 2.0) as i32 as i64;
        let (min, max) = (insertstart, insertstart + recordcount + expectednewkeys);
        let zipf = Zipfian::with_zetan(&mut rng, 0, SCRAMBLED_ITEM_COUNT, ZIPFIAN_CONSTANT, SCRAMBLED_ZETAN);
        KeyChooser::Scrambled { zipf, min, itemcount: max - min + 1 }
    };
    let sum: f64 = choices.iter().map(|c| c.0).sum();
    let mut out = Vec::with_capacity(ops as usize);
    for _ in 0..ops {
        let mut val = rng.next_double();
        let mut op = None;
        for (w, o) in &choices {
            let pw = w / sum;
            if val < pw {
                op = Some(*o);
                break;
            }
            val -= pw;
        }
        let op = op.expect("DiscreteGenerator: oops. should not get here.");
        let o = match op {
            trace::INSERT => {
                let k = next_insert;
                next_insert += 1;
                limit = k;
                Op { op, key: key_name(k), scan_len: 0, value_seed: rng.next_long() as u64 }
            }
            trace::SCAN => {
                let k = next_keynum(&mut chooser, &mut rng, limit);
                // UniformLongGenerator(1, maxscanlength): abs(nextLong) % interval + lb.
                let len = rng.next_long().wrapping_abs() % m.max_scan + 1;
                Op { op, key: key_name(k), scan_len: len as u16, value_seed: 0 }
            }
            trace::READ => Op { op, key: key_name(next_keynum(&mut chooser, &mut rng, limit)), scan_len: 0, value_seed: 0 },
            _ => {
                let k = next_keynum(&mut chooser, &mut rng, limit);
                Op { op, key: key_name(k), scan_len: 0, value_seed: rng.next_long() as u64 }
            }
        };
        out.push(o);
    }
    out
}

/// nextKeynum: redraw while the key is past the last acknowledged insert. `.intValue()`
/// truncates to int, as CoreWorkload does.
fn next_keynum(chooser: &mut KeyChooser, rng: &mut Rng, limit: i64) -> i64 {
    loop {
        let k = chooser.next(rng, limit) as i32 as i64;
        if k <= limit {
            return k;
        }
    }
}
