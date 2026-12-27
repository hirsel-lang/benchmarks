//! The YCSB oracle (METHOD.md §12, FR13): a BTreeMap replays the same trace files every driver
//! replays and reports, after every stage, the count and FP1 of the state the stage must leave,
//! and for every pass the read digest its reads must return. It shares nothing with the
//! drivers but the trace files and the value function.

use crate::trace::{self, Digest, Fp1, Op};
use std::collections::BTreeMap;

#[derive(Default)]
pub struct Model {
    rows: BTreeMap<Vec<u8>, u64>,
}

impl Model {
    pub fn clear(&mut self) {
        self.rows.clear();
    }

    fn word(seed: u64) -> u64 {
        trace::first_word(&trace::value(seed))
    }

    pub fn apply(&mut self, op: &Op, d: &mut Digest) {
        match op.op {
            trace::READ => d.read(self.rows.get(&op.key).map(|s| Self::word(*s))),
            trace::UPDATE => {
                // YCSB's update of an existing record; the trace only names loaded keys.
                assert!(self.rows.contains_key(&op.key), "update of a missing key");
                self.rows.insert(op.key.clone(), op.value_seed);
            }
            trace::INSERT => {
                self.rows.insert(op.key.clone(), op.value_seed);
            }
            trace::SCAN => {
                d.scans += 1;
                for (_, s) in self.rows.range(op.key.clone()..).take(op.scan_len as usize) {
                    d.row(Self::word(*s));
                }
            }
            trace::RMW => {
                d.read(self.rows.get(&op.key).map(|s| Self::word(*s)));
                self.rows.insert(op.key.clone(), op.value_seed);
            }
            _ => unreachable!(),
        }
    }

    pub fn fp1(&self) -> (u64, String) {
        let mut f = Fp1::new();
        for (k, s) in &self.rows {
            f.add(k, &trace::value(*s));
        }
        f.finish()
    }
}
