// Installed next to the pinned, unchanged perf/tatp/workload.rs by the Store Makefile.
use crate::workload::{Param, Population, Table, Txn};
use std::{
    fs::File,
    io::{BufWriter, Write},
    path::Path,
};

fn number(param: &Param) -> u64 {
    match param {
        Param::Int(i) => *i as u64,
        Param::Text(s) => s.parse().unwrap(),
    }
}

fn text(p: &Param) -> &[u8] {
    match p {
        Param::Text(s) => s.as_bytes(),
        _ => unreachable!(),
    }
}

fn row(writer: &mut impl Write, id: u64, tag: u64, value: &[u8; 64]) {
    writer.write_all(&((id << 8) | tag).to_be_bytes()).unwrap();
    writer.write_all(value).unwrap();
}

pub fn populate(path: &Path, size: u64, seed: u64) -> [u64; 4] {
    let mut writer = BufWriter::new(File::create(path).unwrap());
    let mut counts = [0; 4];
    let mut population = Population::new(size, seed);
    while let Some(block) = population.next_block() {
        for (table, fields) in block {
            let mut v = [0; 64];
            let id = number(&fields[0]);
            let tag = match table {
                Table::Subscriber => {
                    counts[0] += 1;
                    v[..15].copy_from_slice(text(&fields[1]));
                    for (out, field) in v[15..45].iter_mut().zip(&fields[2..32]) {
                        *out = number(field) as u8;
                    }
                    v[45..49].copy_from_slice(&(number(&fields[32]) as u32).to_le_bytes());
                    v[49..53].copy_from_slice(&(number(&fields[33]) as u32).to_le_bytes());
                    let mut index = [0; 64];
                    index[..8].copy_from_slice(&id.to_le_bytes());
                    row(&mut writer, id, 21, &index);
                    0
                }
                Table::AccessInfo => {
                    counts[1] += 1;
                    v[0] = number(&fields[2]) as u8;
                    v[1] = number(&fields[3]) as u8;
                    v[2..5].copy_from_slice(text(&fields[4]));
                    v[5..10].copy_from_slice(text(&fields[5]));
                    number(&fields[1])
                }
                Table::SpecialFacility => {
                    counts[2] += 1;
                    for (out, field) in v[..3].iter_mut().zip(&fields[2..5]) {
                        *out = number(field) as u8;
                    }
                    v[3..8].copy_from_slice(text(&fields[5]));
                    number(&fields[1]) + 4
                }
                Table::CallForwarding => {
                    counts[3] += 1;
                    v[0] = number(&fields[3]) as u8;
                    v[1..16].copy_from_slice(text(&fields[4]));
                    9 + (number(&fields[1]) - 1) * 3 + number(&fields[2]) / 8
                }
            };
            row(&mut writer, id, tag, &v);
        }
    }
    writer.flush().unwrap();
    counts
}

pub fn encode(txn: Txn) -> [u64; 4] {
    let fields = |ty, start, end| (ty | (start << 8) | (end << 16)) as u64;
    let id = |s: String| s.parse::<u64>().unwrap();
    match txn {
        Txn::GetSubscriberData { s_id } => [0, s_id as u64, 0, 0],
        Txn::GetNewDestination {
            s_id,
            sf_type,
            start_time,
            end_time,
        } => [1, s_id as u64, fields(sf_type, start_time, end_time), 0],
        Txn::GetAccessData { s_id, ai_type } => [2, s_id as u64, ai_type as u64, 0],
        Txn::UpdateSubscriberData {
            s_id,
            bit_1,
            sf_type,
            data_a,
        } => [3, s_id as u64, sf_type as u64, fields(bit_1, data_a, 0)],
        Txn::UpdateLocation {
            sub_nbr,
            vlr_location,
        } => [4, id(sub_nbr), 0, vlr_location as u64],
        Txn::InsertCallForwarding {
            sub_nbr,
            sf_type,
            start_time,
            end_time,
            numberx,
        } => [
            5,
            id(sub_nbr),
            fields(sf_type, start_time, end_time),
            id(numberx),
        ],
        Txn::DeleteCallForwarding {
            sub_nbr,
            sf_type,
            start_time,
        } => [6, id(sub_nbr), fields(sf_type, start_time, 0), 0],
    }
}
