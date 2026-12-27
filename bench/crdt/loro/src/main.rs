//! loro-replay TRACE edit|merge: the same recorded session through Loro. `edit` types it into one
//! document with one commit per transaction; `merge` imports each transaction's update into a
//! second document.
use loro::{ExportMode, LoroDoc};
use std::time::Instant;

struct Patch {
    pos: usize,
    del: usize,
    ins: String,
}

fn unhex(s: &str) -> String {
    if s == "-" {
        return String::new();
    }
    let bytes = (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap());
    String::from_utf8(bytes.collect()).unwrap()
}

fn edit(doc: &LoroDoc, txn: &[Patch]) {
    let text = doc.get_text("text");
    for p in txn {
        if p.del > 0 {
            text.delete(p.pos, p.del).unwrap();
        }
        if !p.ins.is_empty() {
            text.insert(p.pos, &p.ins).unwrap();
        }
    }
    doc.commit();
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let source = std::fs::read_to_string(&args[1]).unwrap();
    let mut txns: Vec<Vec<Patch>> = vec![];
    let mut end = String::new();
    for line in source.lines() {
        let f: Vec<&str> = line.split(' ').collect();
        match f[0] {
            "t" => txns.push(vec![]),
            "p" => txns.last_mut().unwrap().push(Patch {
                pos: f[1].parse().unwrap(),
                del: f[2].parse().unwrap(),
                ins: unhex(f[3]),
            }),
            _ => end = unhex(f[1]),
        }
    }
    let edits: usize = txns.iter().map(Vec::len).sum();
    let doc = LoroDoc::new();
    doc.set_peer_id(1).unwrap();
    let (last, ns) = if args[2] == "merge" {
        let mut updates = Vec::with_capacity(txns.len());
        for txn in &txns {
            let before = doc.oplog_vv();
            edit(&doc, txn);
            updates.push(doc.export(ExportMode::updates(&before)).unwrap());
        }
        let other = LoroDoc::new();
        let from = Instant::now();
        for update in &updates {
            other.import(update).unwrap();
        }
        (other, from.elapsed().as_nanos())
    } else {
        let from = Instant::now();
        for txn in &txns {
            edit(&doc, txn);
        }
        let ns = from.elapsed().as_nanos();
        (doc, ns)
    };
    let text = last.get_text("text");
    let encoded = last.export(ExportMode::Snapshot).unwrap().len();
    println!(
        "{{\"replay_ns\":{ns},\"edits\":{edits},\"scalars\":{},\"encoded_bytes\":{encoded},\"equal\":{}}}",
        text.len_unicode(),
        text.to_string() == end
    );
}
