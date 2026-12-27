//! The trace format every YCSB driver replays (METHOD.md §12). One file per stage, fixed
//! 40-byte records, little-endian:
//!
//!   0  u8   op: 0 read, 1 update, 2 insert, 3 scan, 4 read-modify-write
//!   1  u8   key length (at most 24)
//!   2  u16  scan length (scan only)
//!   4  u32  reserved, zero
//!   8  u64  value seed (update, insert, read-modify-write)
//!   16 [u8; 24] key, zero-padded
//!
//! A value is 1000 bytes: 125 splitmix64 words from the value seed, written little-endian.
//! Its first word is what the read digests fold.

pub const RECORD: usize = 40;
pub const KEY_MAX: usize = 24;
pub const VALUE_BYTES: usize = 1000;

pub const READ: u8 = 0;
pub const UPDATE: u8 = 1;
pub const INSERT: u8 = 2;
pub const SCAN: u8 = 3;
pub const RMW: u8 = 4;

#[derive(Clone, Debug)]
pub struct Op {
    pub op: u8,
    pub key: Vec<u8>,
    pub scan_len: u16,
    pub value_seed: u64,
}

pub fn encode(op: &Op, out: &mut Vec<u8>) {
    assert!(op.key.len() <= KEY_MAX);
    out.push(op.op);
    out.push(op.key.len() as u8);
    out.extend_from_slice(&op.scan_len.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&op.value_seed.to_le_bytes());
    let mut key = [0u8; KEY_MAX];
    key[..op.key.len()].copy_from_slice(&op.key);
    out.extend_from_slice(&key);
}

pub fn decode(raw: &[u8]) -> Vec<Op> {
    assert_eq!(raw.len() % RECORD, 0, "trace length is not a whole number of records");
    raw.chunks_exact(RECORD)
        .map(|r| {
            let len = r[1] as usize;
            assert!(len <= KEY_MAX && r[0] <= RMW, "bad trace record");
            Op {
                op: r[0],
                key: r[16..16 + len].to_vec(),
                scan_len: u16::from_le_bytes([r[2], r[3]]),
                value_seed: u64::from_le_bytes(r[8..16].try_into().unwrap()),
            }
        })
        .collect()
}

pub fn read_trace(path: &std::path::Path) -> Vec<Op> {
    decode(&std::fs::read(path).unwrap_or_else(|e| panic!("{}: {e}", path.display())))
}

pub fn read_schedule(path: &std::path::Path) -> Vec<u64> {
    let raw = std::fs::read(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    raw.chunks_exact(8).map(|c| u64::from_le_bytes(c.try_into().unwrap())).collect()
}

fn splitmix(s: &mut u64) -> u64 {
    *s = s.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = *s;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

pub fn value(seed: u64) -> Vec<u8> {
    let mut s = seed;
    let mut v = Vec::with_capacity(VALUE_BYTES);
    for _ in 0..VALUE_BYTES / 8 {
        v.extend_from_slice(&splitmix(&mut s).to_le_bytes());
    }
    v
}

/// The first little-endian word of a value, what the read digests fold.
pub fn first_word(v: &[u8]) -> u64 {
    u64::from_le_bytes(v[..8].try_into().unwrap())
}

/// The read digest of one pass: every read and read-modify-write read, every scanned row.
#[derive(Default, Clone, Copy, Debug, PartialEq)]
pub struct Digest {
    pub reads: u64,
    pub found: u64,
    pub scans: u64,
    pub scan_rows: u64,
    pub sum: u64,
}

impl Digest {
    pub fn read(&mut self, v: Option<u64>) {
        self.reads += 1;
        if let Some(w) = v {
            self.found += 1;
            self.fold(w);
        }
    }
    pub fn row(&mut self, w: u64) {
        self.scan_rows += 1;
        self.fold(w);
    }
    /// Order-sensitive: a plain sum accepts a scan that returns the right rows reordered.
    fn fold(&mut self, w: u64) {
        self.sum = self.sum.wrapping_mul(0x9E37_79B9_7F4A_7C15).wrapping_add(w);
    }
    pub fn json(&self) -> serde_json::Value {
        serde_json::json!({"reads": self.reads, "found": self.found, "scans": self.scans,
                           "scan_rows": self.scan_rows, "sum": self.sum})
    }
}

/// FP1 (METHOD.md §4): sha256 over u32le(len k) k u32le(len v) v in ascending key order.
pub struct Fp1 {
    h: sha2::Sha256,
    pub count: u64,
}

impl Fp1 {
    pub fn new() -> Self {
        use sha2::Digest as _;
        Self { h: sha2::Sha256::new(), count: 0 }
    }
    pub fn add(&mut self, k: &[u8], v: &[u8]) {
        use sha2::Digest as _;
        self.h.update((k.len() as u32).to_le_bytes());
        self.h.update(k);
        self.h.update((v.len() as u32).to_le_bytes());
        self.h.update(v);
        self.count += 1;
    }
    pub fn finish(self) -> (u64, String) {
        use sha2::Digest as _;
        let d = self.h.finalize();
        (self.count, d.iter().map(|b| format!("{b:02x}")).collect())
    }
}
