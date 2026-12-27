//! Financial transactions on one packed row per account. All monetary values are cents for
//! SmallBank. Transfer uses Keynote-2 units.

pub const BIAS: u64 = 1 << 50;
pub type Value = [u8; 16];

#[derive(Clone, Copy)]
pub struct Operation {
    pub kind: u64,
    pub a: u64,
    pub b: u64,
    pub amount: u64,
}

impl Operation {
    pub fn decode(bytes: &[u8]) -> Self {
        let mut fields = bytes
            .chunks_exact(8)
            .map(|b| u64::from_le_bytes(b.try_into().unwrap()));
        Self {
            kind: fields.next().unwrap(),
            a: fields.next().unwrap(),
            b: fields.next().unwrap(),
            amount: fields.next().unwrap(),
        }
    }

    pub fn keys(self, smallbank: bool) -> Vec<u64> {
        if !smallbank || self.kind == 0 || self.kind == 3 {
            vec![self.a.min(self.b), self.a.max(self.b)]
        } else {
            vec![self.a]
        }
    }
}

pub struct ResultRow {
    pub committed: bool,
    pub observed: u64,
    pub writes: Vec<(u64, Value)>,
}

pub fn is_read_only(op: Operation, smallbank: bool) -> bool {
    smallbank && op.kind == 1
}

pub fn decode(value: &Value) -> (i64, i64) {
    let word = |b: &[u8]| u64::from_le_bytes(b.try_into().unwrap()) as i64 - BIAS as i64;
    (word(&value[..8]), word(&value[8..]))
}

fn encode(checking: i64, savings: i64) -> Value {
    let biased = |value| u64::try_from(value + BIAS as i64).unwrap().to_le_bytes();
    let mut row = [0; 16];
    row[..8].copy_from_slice(&biased(checking));
    row[8..].copy_from_slice(&biased(savings));
    row
}

pub fn apply(op: Operation, smallbank: bool, rows: &[(u64, Value)]) -> ResultRow {
    let get = |key| rows.iter().find(|(k, _)| *k == key).unwrap().1;
    let (checking, savings) = decode(&get(op.a));
    let mut out = ResultRow {
        committed: true,
        observed: 0,
        writes: Vec::with_capacity(2),
    };
    let mut put = |key, c, s| {
        let value = encode(c, s);
        if value != get(key) {
            out.writes.push((key, value));
        }
    };
    let observed;
    if !smallbank || op.kind == 3 {
        let amount = if smallbank { 500 } else { op.amount as i64 };
        observed = checking;
        if checking < amount {
            out.committed = false;
        } else {
            let (dest, other) = decode(&get(op.b));
            put(op.a, checking - amount, savings);
            put(op.b, dest + amount, other);
        }
    } else {
        observed = match op.kind {
            0 => {
                let (dest, other) = decode(&get(op.b));
                put(op.a, 0, 0);
                put(op.b, dest + checking + savings, other);
                checking + savings
            }
            1 => checking + savings,
            2 => {
                put(op.a, checking + 130, savings);
                checking
            }
            4 => {
                if savings < 2020 {
                    out.committed = false;
                } else {
                    put(op.a, checking, savings - 2020);
                }
                savings
            }
            5 => {
                let total = checking + savings;
                put(
                    op.a,
                    checking - if total >= 500 { 500 } else { 600 },
                    savings,
                );
                total
            }
            _ => unreachable!(),
        };
    }
    out.observed = u64::try_from(observed + 2 * BIAS as i64).unwrap();
    out
}
