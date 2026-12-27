"""Independent serial replay for the store-bench OLTP workloads."""

import hashlib
import struct

OP = struct.Struct("<4Q")
# id, serialization order, outcome, observed result, changed rows, aborted attempts
RECEIPT = struct.Struct("<6Q")
ROW = struct.Struct(">Q")
BALANCES = struct.Struct("<2Q")
BIAS = 1 << 50

TRANSFER = ("transfer",)
SMALLBANK = ("amalgamate", "balance", "deposit-checking", "send-payment",
             "transact-savings", "write-check")
TATP = ("get-subscriber-data", "get-new-destination", "get-access-data",
        "update-subscriber-data", "update-location", "insert-call-forwarding",
        "delete-call-forwarding")


def financial(rows, kind, a, b, amount):
    checking, savings = rows[a]
    if kind == "balance":
        return 1, checking + savings, {}, 0
    if kind == "transfer":
        if checking < amount:
            return 0, checking, {}, 0
        dest, other = rows[b]
        return 1, checking, {a: (checking - amount, savings), b: (dest + amount, other)}, 0
    if kind == "send-payment":
        if checking < 500:
            return 0, checking, {}, 0
        dest, other = rows[b]
        return 1, checking, {a: (checking - 500, savings), b: (dest + 500, other)}, 0
    if kind == "amalgamate":
        dest, other = rows[b]
        return 1, checking + savings, {a: (0, 0), b: (dest + checking + savings, other)}, 0
    if kind == "deposit-checking":
        return 1, checking, {a: (checking + 130, savings)}, 130
    if kind == "transact-savings":
        if savings < 2020:
            return 0, savings, {}, 0
        return 1, savings, {a: (checking, savings - 2020)}, -2020
    if kind == "write-check":
        charge = 500 if checking + savings >= 500 else 600
        return 1, checking + savings, {a: (checking - charge, savings)}, -charge
    raise ValueError(f"unknown transaction {kind}")


def fp1(rows):
    sha = hashlib.sha256()
    for key, value in sorted(rows.items()):
        sha.update(struct.pack("<I", len(key)))
        sha.update(key)
        sha.update(struct.pack("<I", len(value)))
        sha.update(value)
    return len(rows), sha.hexdigest()


def replay_financial(initial, operations, receipts, names):
    rows = dict(initial)
    expected_total = sum(sum(balance) for balance in rows.values())
    claimed = set()
    last_order = 0
    committed = rejected = durable = conflicts = 0
    if len(receipts) != len(operations):
        raise ValueError(f"expected {len(operations)} receipts, found {len(receipts)}")
    for ident, order, success, observed, writes, retries in sorted(receipts, key=lambda r: r[1]):
        if ident in claimed or not 0 <= ident < len(operations) or order <= last_order:
            raise ValueError(f"invalid receipt id/order {ident}/{order}")
        claimed.add(ident)
        last_order = order
        kind, a, b, amount = operations[ident]
        want, result, changes, delta = financial(rows, names[kind], a, b, amount)
        effective = {key: value for key, value in changes.items() if rows[key] != value}
        if (want, result + 2 * BIAS, len(effective)) != (success, observed, writes):
            raise ValueError(f"{names[kind]} #{ident} result or changed-row count differs from replay")
        rows.update(effective)
        expected_total += delta
        committed += success
        rejected += 1 - success
        durable += bool(effective)
        conflicts += retries
    total = sum(sum(balance) for balance in rows.values())
    if total != expected_total or (names == TRANSFER and any(c < 0 for c, _ in rows.values())):
        raise ValueError("balance conservation or non-negative transfer invariant violated")
    count, fingerprint = fp1({ROW.pack(key): BALANCES.pack(c + BIAS, s + BIAS)
                              for key, (c, s) in rows.items()})
    return dict(count=count, fp1=fingerprint, balance=total, committed=committed,
                rejected=rejected, durable=durable, retries=conflicts)


def tatp_digest(source, seed=1):
    result = seed
    for byte in source:
        result = (result * 131 + byte) % (1 << 64)
    return result


def tatp(rows, kind, account, fields, arg):
    def key(tag):
        return ROW.pack((account << 8) | tag)

    ty, start, end = fields & 255, (fields >> 8) & 255, fields >> 16
    primary = key(0)
    facility = key(ty + 4)
    forwarding = key(9 + (ty - 1) * 3 + start // 8) if ty else None
    if kind == 0:
        return 1, tatp_digest(rows[primary][:53]), {}
    if kind == 1:
        result = 0
        if facility in rows and rows[facility][0] == 1:
            for slot in range(start // 8 + 1):
                record = rows.get(key(9 + (ty - 1) * 3 + slot))
                if record and record[0] > end:
                    result = tatp_digest(record[1:16], result + 1)
        return 1, result, {}
    if kind == 2:
        value = rows.get(key(ty))
        return 1, tatp_digest(value[:10]) if value else 0, {}
    if kind == 3:
        subscriber = rows[primary]
        changes = {primary: subscriber[:15] + bytes([arg & 255]) + subscriber[16:]}
        if facility in rows:
            value = rows[facility]
            changes[facility] = value[:2] + bytes([arg >> 8]) + value[3:]
        return 1, int(facility in rows), changes
    if int.from_bytes(rows[key(21)][:8], "little") != account:
        raise ValueError("invalid subscriber-number index")
    if kind == 4:
        sub = rows[primary]
        return 1, 1, {primary: sub[:49] + struct.pack("<I", arg) + sub[53:]}
    if kind == 5:
        if facility not in rows or forwarding in rows:
            return 0, 0, {}
        value = bytes([end]) + f"{arg:015d}".encode() + bytes(48)
        return 1, 1, {forwarding: value}
    if kind == 6:
        return (1, 1, {forwarding: None}) if forwarding in rows else (1, 0, {})
    raise ValueError(f"unknown TATP operation {kind}")


def read_tatp(load_file, ops_file, accounts, count):
    raw = load_file.read_bytes()
    if len(raw) % 72:
        raise ValueError("invalid TATP load record width")
    entries = [(raw[i:i + 8], raw[i + 8:i + 72]) for i in range(0, len(raw), 72)]
    rows = dict(entries)
    if len(entries) != len(rows):
        raise ValueError("duplicate TATP load key")
    sizes = check_tatp_schema(rows, accounts)
    operations = list(OP.iter_unpack(ops_file.read_bytes()))
    if len(operations) != count:
        raise ValueError("TATP trace has a wrong operation count")
    return rows, operations, sizes


def check_tatp_schema(rows, accounts):
    sizes = dict(subscriber=0, access_info=0, special_facility=0, call_forwarding=0, index=0)
    for key, data in rows.items():
        account, tag = divmod(ROW.unpack(key)[0], 256)
        if not 1 <= account <= accounts or len(data) != 64:
            raise ValueError("invalid TATP row")
        if tag in (0, 21):
            sizes["subscriber" if tag == 0 else "index"] += 1
            if tag == 0 and data[:15] != f"{account:015d}".encode():
                raise ValueError("invalid subscriber number")
            if tag == 21 and int.from_bytes(data[:8], "little") != account:
                raise ValueError("invalid subscriber number index")
        elif 1 <= tag <= 8:
            sizes["access_info" if tag <= 4 else "special_facility"] += 1
            if ROW.pack(account << 8) not in rows:
                raise ValueError("TATP facility or access row has no subscriber")
        elif 9 <= tag <= 20:
            sizes["call_forwarding"] += 1
            parent = ROW.pack((account << 8) + 5 + (tag - 9) // 3)
            if parent not in rows:
                raise ValueError("TATP forwarding row has no facility")
        else:
            raise ValueError("invalid TATP table tag")
    if (sizes["subscriber"] != accounts or sizes["index"] != accounts
            or not accounts <= sizes["access_info"] <= 4 * accounts
            or not accounts <= sizes["special_facility"] <= 4 * accounts
            or not sizes["call_forwarding"]):
        raise ValueError(f"missing TATP population: {sizes}")
    return sizes


def replay_tatp(initial, operations, receipts, accounts):
    rows = dict(initial)
    if len(receipts) != len(operations):
        raise ValueError("TATP receipt count differs from trace")
    seen = set()
    last = committed = durable = restarts = 0
    for ident, order, success, observed, writes, retries in sorted(receipts, key=lambda r: r[1]):
        if ident in seen or not 0 <= ident < len(operations) or order <= last:
            raise ValueError("invalid TATP receipt id or order")
        seen.add(ident)
        last = order
        kind, a, fields, arg = operations[ident]
        expected, result, changes = tatp(rows, kind, a, fields, arg)
        effective = {key: value for key, value in changes.items() if rows.get(key) != value}
        if (success, observed, writes) != (expected, result, len(effective)):
            raise ValueError(f"TATP {TATP[kind]} #{ident}: outcome, result or mutation count differs")
        for key, value in effective.items():
            if value is None:
                del rows[key]
            else:
                rows[key] = value
        committed += success
        durable += bool(writes)
        restarts += retries
    sizes = check_tatp_schema(rows, accounts)
    count, digest = fp1(rows)
    return dict(count=count, fp1=digest, tables=sizes, committed=committed,
                rejected=len(operations) - committed, durable=durable, retries=restarts)
