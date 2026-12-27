# traces.py TRACES OUT: turns the pinned recordings into one line per edit, so neither engine
# parses JSON: `p POSITION DELETED HEX` starting a transaction with `t`, then `end HEX`.
import gzip, json, pathlib, sys

root, out = map(pathlib.Path, sys.argv[1:])
for name in ("automerge-paper", "seph-blog1", "rustcode"):
    trace = json.loads(gzip.decompress((root / f"{name}.json.gz").read_bytes()))
    assert trace.get("startContent", "") == ""
    lines = []
    for txn in trace["txns"]:
        lines.append("t")
        lines += [f"p {at} {gone} {text.encode().hex() or '-'}" for at, gone, text in txn["patches"]]
    lines.append(f"end {trace['endContent'].encode().hex()}")
    (out / f"{name}.txt").write_text("\n".join(lines) + "\n")
