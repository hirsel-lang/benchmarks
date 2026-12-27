//! TATP logical rows encoded by the pinned Turso adapter.
use crate::{
    financial::Operation,
    peers::{Error, ReadTransaction, Transaction},
};

pub const ROW_LENGTH: usize = 72;

pub fn is_read_only(op: Operation) -> bool {
    op.kind <= 2
}

fn key(id: u64, tag: u64) -> [u8; 8] {
    ((id << 8) | tag).to_be_bytes()
}

fn digest(seed: u64, value: &[u8]) -> u64 {
    value.iter().fold(seed, |acc, &byte| {
        acc.wrapping_mul(131).wrapping_add(u64::from(byte))
    })
}

pub fn apply_read(tx: &mut dyn ReadTransaction, op: Operation) -> Result<(bool, u64, u64), Error> {
    let id = op.a;
    let ty = op.b & 255;
    let start = (op.b >> 8) & 255;
    let end = op.b >> 16;
    let mut found = 0;
    match op.kind {
        0 => {
            let row = tx.get(&key(id, 0))?.expect("missing subscriber");
            found = digest(1, &row[..53]);
        }
        1 => {
            if tx.get(&key(id, ty + 4))?.is_some_and(|row| row[0] == 1) {
                for slot in 0..3 {
                    if slot * 8 <= start {
                        let cf = tx.get(&key(id, 9 + (ty - 1) * 3 + slot))?;
                        if let Some(row) = cf.filter(|row| end < u64::from(row[0])) {
                            found = digest(found + 1, &row[1..16]);
                        }
                    }
                }
            }
        }
        2 => {
            if let Some(row) = tx.get(&key(id, ty))? {
                found = digest(1, &row[..10]);
            }
        }
        _ => unreachable!("apply_read called for mutating TATP op {}", op.kind),
    }
    Ok((true, found, 0))
}

pub fn apply(tx: &mut dyn Transaction, op: Operation) -> Result<(bool, u64, u64), Error> {
    if is_read_only(op) {
        return apply_read(tx, op);
    }
    let mut id = op.a;
    let ty = op.b & 255;
    let start = (op.b >> 8) & 255;
    let end = op.b >> 16;
    let mut found = 0;
    let mut writes = 0;
    let mut committed = true;
    if op.kind >= 4 {
        let index = tx.get(&key(id, 21))?.expect("missing number index");
        id = u64::from_le_bytes(index[..8].try_into().unwrap());
    }
    match op.kind {
        3 => {
            let primary = key(id, 0);
            let mut sub = tx.get(&primary)?.expect("missing subscriber");
            let bit = op.amount as u8;
            if sub[15] != bit {
                sub[15] = bit;
                tx.put(&primary, &sub)?;
                writes += 1;
            }
            let facility = key(id, ty + 4);
            if let Some(mut row) = tx.get(&facility)? {
                found = 1;
                let data_a = (op.amount >> 8) as u8;
                if row[2] != data_a {
                    row[2] = data_a;
                    tx.put(&facility, &row)?;
                    writes += 1;
                }
            }
        }
        4 => {
            let primary = key(id, 0);
            let mut row = tx.get(&primary)?.expect("missing subscriber");
            let loc = (op.amount as u32).to_le_bytes();
            found = 1;
            if row[49..53] != loc {
                row[49..53].copy_from_slice(&loc);
                tx.put(&primary, &row)?;
                writes = 1;
            }
        }
        5 => {
            let cf = key(id, 9 + (ty - 1) * 3 + start / 8);
            // Read all four types, as the reference INSERT transaction does.
            let mut exists = false;
            for n in 1..=4 {
                let present = tx.get(&key(id, n + 4))?.is_some();
                exists |= n == ty && present;
            }
            if exists && tx.get(&cf)?.is_none() {
                let mut v = [0; 64];
                v[0] = end as u8;
                v[1..16].copy_from_slice(format!("{:015}", op.amount).as_bytes());
                tx.put(&cf, &v)?;
                found = 1;
                writes = 1;
            } else {
                committed = false;
            }
        }
        6 => {
            let cf = key(id, 9 + (ty - 1) * 3 + start / 8);
            if tx.get(&cf)?.is_some() {
                tx.delete(&cf)?;
                found = 1;
                writes = 1;
            }
        }
        _ => unreachable!(),
    }
    Ok((committed, found, writes))
}
