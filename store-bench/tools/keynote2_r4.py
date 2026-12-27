"""Keynote2 R4 diagnostic helpers: multi-process client splits, registration validation,
stage and slot aggregation for the live split supervisor.

All outputs produced by this module are explicitly labeled `r4-diagnostic` and kept
separate from official one-Node (5645/5684) and native Rust (5653) scores.
"""

import json
from pathlib import Path
import shutil

import keynote2_policy as policy_mod
import keynote2_run as k2
import keynote2_stdb as stdb

DIAGNOSTIC_LABEL = "r4-diagnostic"
DEFAULT_OP_SEED = 0x12345678
MIN_NODE_DATA_LIMIT_BYTES = policy_mod.MIN_NODE_DATA_LIMIT_BYTES
VALID_R4_CLIENT_PROCS = (1, 2, 4)


class RegistrationError(RuntimeError):
    """Raised when any spawned driver process fails activation, registration, or slice checks."""


def parse_memory_bytes(spec):
    return policy_mod.parse_memory_bytes(spec)


def split_client_memory(total_spec, processes):
    """Split a fixed total client memory cap evenly across `processes`.

    Returns `(per_proc_memory_bytes, per_proc_data_limit_bytes, total_memory_bytes)`.
    Cgroup MemoryMax enforces the exact per-process share (`sum == total_memory_bytes`),
    while RLIMIT_DATA honors Node v25's minimum virtual CodeRange floor (1 GiB).
    """
    if processes <= 0:
        raise ValueError(f"processes must be positive: {processes}")
    total = parse_memory_bytes(total_spec)
    if total % processes != 0:
        raise ValueError(f"memory budget {total} bytes does not divide evenly across {processes} processes")
    per_proc = total // processes
    data_limit = max(per_proc, MIN_NODE_DATA_LIMIT_BYTES)
    return per_proc, data_limit, total


def partition_workers(total_clients, processes):
    """Partition `total_clients` evenly into disjoint per-process client-id slices."""
    if processes <= 0 or total_clients <= 0 or total_clients % processes != 0:
        raise ValueError(f"total_clients={total_clients} must divide evenly into processes={processes}")
    per_proc = total_clients // processes
    slices = []
    for proc_idx in range(processes):
        offset = proc_idx * per_proc
        slices.append({
            "process_index": proc_idx,
            "process_count": processes,
            "worker_offset": offset,
            "worker_count": per_proc,
            "total_workers": total_clients,
            "client_ids": list(range(offset, offset + per_proc)),
        })
    return slices


def process_offered_count(total_measured, worker_offset, worker_count, total_workers):
    """Exact number of measured schedule indices owned by a process in round-robin partitioning."""
    if total_measured < 0 or total_workers <= 0:
        raise ValueError("invalid schedule counts")
    if worker_offset < 0 or worker_count <= 0 or worker_offset + worker_count > total_workers:
        raise ValueError("invalid worker slice")
    full_cycles, rem = divmod(total_measured, total_workers)
    extra = max(0, min(rem - worker_offset, worker_count))
    return full_cycles * worker_count + extra


def expected_queue_topology(arm):
    if arm in ("send-once", "backend"):
        return "per-slot"
    if arm in ("fair", "backend-fifo", "null"):
        return "default-fifo"
    if arm == "spacetimedb":
        return "reducer-stream"
    return "unknown"


def validate_registrations(
    arm,
    receipts,
    audits_per_proc,
    *,
    expected_clients,
    expected_processes,
    expected_op_seed=DEFAULT_OP_SEED,
    transfer_unrecovered=None,
    expected_refill_mode=None,
):
    """Verify activation, registration, client-id slices, op streams, and negotiated transport
    in every spawned driver process. Fails fast on any missing or duplicated registration.
    """
    if len(receipts) != expected_processes:
        raise RegistrationError(f"expected {expected_processes} process receipts, got {len(receipts)}")
    if len(audits_per_proc) != expected_processes:
        raise RegistrationError(f"expected {expected_processes} transport audit sets, got {len(audits_per_proc)}")

    expected_per_proc = expected_clients // expected_processes
    seen_client_ids = set()
    seen_offsets = set()
    seen_digests = set()
    seen_identities = set()
    per_process = []

    for proc_idx, (receipt, proc_audits) in enumerate(zip(receipts, audits_per_proc, strict=True)):
        reg = (receipt.get("result") or {}).get("registration")
        if not isinstance(reg, dict):
            raise RegistrationError(f"driver-{proc_idx}: missing registration record")
        if reg.get("process_index") != proc_idx or reg.get("process_count") != expected_processes:
            raise RegistrationError(
                f"driver-{proc_idx}: process metadata mismatch: "
                f"index={reg.get('process_index')} count={reg.get('process_count')}"
            )
        offset = reg.get("worker_offset")
        wcount = reg.get("worker_count")
        total = reg.get("total_workers")
        if offset != proc_idx * expected_per_proc or wcount != expected_per_proc or total != expected_clients:
            raise RegistrationError(
                f"driver-{proc_idx}: unexpected worker slice offset={offset} count={wcount} total={total}"
            )
        if offset in seen_offsets:
            raise RegistrationError(f"driver-{proc_idx}: duplicate worker_offset {offset}")
        seen_offsets.add(offset)

        if reg.get("op_seed") != expected_op_seed:
            raise RegistrationError(
                f"driver-{proc_idx}: op_seed {reg.get('op_seed')} != expected {expected_op_seed}"
            )
        if expected_refill_mode is not None and reg.get("refill_mode") != expected_refill_mode:
            raise RegistrationError(
                f"driver-{proc_idx}: refill_mode {reg.get('refill_mode')!r} != {expected_refill_mode!r}"
            )
        digest = reg.get("stream_digest")
        if not isinstance(digest, str) or len(digest) < 16:
            raise RegistrationError(f"driver-{proc_idx}: missing stream_digest")
        if digest in seen_digests:
            raise RegistrationError(f"driver-{proc_idx}: duplicate op stream digest across processes")
        seen_digests.add(digest)

        client_ids = reg.get("client_ids")
        want_ids = list(range(offset, offset + wcount))
        if client_ids != want_ids:
            raise RegistrationError(f"driver-{proc_idx}: client_ids {client_ids} != {want_ids}")
        overlap = seen_client_ids.intersection(client_ids)
        if overlap:
            raise RegistrationError(f"driver-{proc_idx}: duplicate client_ids {sorted(overlap)}")
        seen_client_ids.update(client_ids)

        workers = reg.get("workers")
        if not isinstance(workers, list) or len(workers) != expected_per_proc:
            raise RegistrationError(
                f"driver-{proc_idx}: expected {expected_per_proc} worker registrations, got "
                f"{len(workers) if isinstance(workers, list) else type(workers).__name__}"
            )

        envelopes = []
        for idx, worker in enumerate(workers):
            cid = worker.get("client_id")
            if cid != offset + idx:
                raise RegistrationError(f"driver-{proc_idx} worker {idx}: client_id {cid} != {offset + idx}")
            if worker.get("activated") is not True or worker.get("registered") is not True:
                raise RegistrationError(f"driver-{proc_idx} client {cid}: not activated/registered: {worker}")
            if arm == "spacetimedb":
                identity = worker.get("identity")
                if not identity:
                    raise RegistrationError(f"driver-{proc_idx} client {cid}: missing SpacetimeDB identity")
                if identity in seen_identities:
                    raise RegistrationError(f"driver-{proc_idx} client {cid}: duplicate SpacetimeDB identity {identity}")
                seen_identities.add(identity)
                if worker.get("confirmed_reads") is not True:
                    raise RegistrationError(f"driver-{proc_idx} client {cid}: confirmed_reads not enabled")
                envelopes.append(worker.get("envelope"))
            else:
                if worker.get("state") != "Ready":
                    raise RegistrationError(f"driver-{proc_idx} client {cid}: state {worker.get('state')!r} != 'Ready'")
                inst = worker.get("installation_id")
                caller = worker.get("caller_id")
                if not inst or not caller:
                    raise RegistrationError(f"driver-{proc_idx} client {cid}: missing installation_id or caller_id")
                if inst in seen_identities:
                    raise RegistrationError(f"driver-{proc_idx} client {cid}: duplicate installation_id {inst}")
                seen_identities.add(inst)
                want_recovery = "unrecovered" if transfer_unrecovered else "recovered"
                if arm in ("fair", "send-once") and worker.get("recovery") != want_recovery:
                    raise RegistrationError(
                        f"driver-{proc_idx} client {cid}: recovery {worker.get('recovery')!r} != {want_recovery!r}"
                    )
                env_info = worker.get("envelope")
                if not isinstance(env_info, dict) or not env_info.get("frame_max"):
                    raise RegistrationError(f"driver-{proc_idx} client {cid}: missing negotiated envelope")
                envelopes.append(env_info)

        # Verify actual WebSocket transport in THIS process
        if arm == "spacetimedb":
            proc_transport = stdb.admit_transport(proc_audits)
            conn_count = sum(t["connections"] for t in proc_transport)
            if conn_count < expected_per_proc:
                raise RegistrationError(
                    f"driver-{proc_idx}: observed {conn_count} SpacetimeDB connections, need >= {expected_per_proc}"
                )
        else:
            opens = [
                o for audit in proc_audits for o in audit.get("opens", [])
                if o.get("path", "").endswith("/hirsel")
            ]
            if not opens:
                raise RegistrationError(f"driver-{proc_idx}: no Hirsel WebSocket handshake observed")
            conn_count = sum(o.get("count", 1) for o in opens)
            if conn_count < expected_per_proc:
                raise RegistrationError(
                    f"driver-{proc_idx}: observed {conn_count} Hirsel connections, need >= {expected_per_proc}"
                )
            summary = {}
            for o in opens:
                key = json.dumps({
                    "path": o.get("path"),
                    "protocol": o.get("protocol", ""),
                    "extensions": o.get("extensions", ""),
                    "query": o.get("query", {}),
                }, sort_keys=True)
                summary[key] = summary.get(key, 0) + o.get("count", 1)
            proc_transport = [dict(json.loads(k), connections=n) for k, n in summary.items()]

        unique_envelopes = []
        seen_env = set()
        for e in envelopes:
            k = json.dumps(e, sort_keys=True)
            if k not in seen_env:
                seen_env.add(k)
                unique_envelopes.append(e)

        per_process.append({
            "process_index": proc_idx,
            "pid": reg.get("pid"),
            "worker_offset": offset,
            "worker_count": wcount,
            "client_ids": client_ids,
            "op_seed": expected_op_seed,
            "op_stream_mode": reg.get("op_stream_mode"),
            "stream_digest": digest,
            "refill_mode": reg.get("refill_mode"),
            "queue_topology": expected_queue_topology(arm),
            "activated_workers": len(workers),
            "registered_workers": len(workers),
            "ws_connections": conn_count,
            "transport": proc_transport,
            "envelopes": unique_envelopes,
        })

    if seen_client_ids != set(range(expected_clients)):
        raise RegistrationError(
            f"client_ids union mismatch: expected 0..{expected_clients - 1}, got {sorted(seen_client_ids)}"
        )

    return {
        "verified": True,
        "arm": arm,
        "processes": expected_processes,
        "total_clients": expected_clients,
        "queue_topology": expected_queue_topology(arm),
        "op_seed": expected_op_seed,
        "per_process": per_process,
    }


def aggregate_r4_metrics(
    receipts,
    *,
    seconds,
    total_clients,
    max_depth,
    rate=None,
    offered=None,
    latency_paths=None,
):
    """Aggregate slot occupancy, backlog, drain debt/outcomes, late arrivals, WebSocket
    frame/byte overlay stats, and scheduled-arrival metrics across 1/2/4 processes.
    """
    snapshots = [r["result"] for r in receipts]
    total_slots = total_clients * max_depth

    slot_means = []
    slot_max_sum = 0
    for s in snapshots:
        occ = s.get("slot_occupancy")
        if isinstance(occ, dict):
            slot_means.append(float(occ.get("mean_occupied", 0.0)))
            slot_max_sum += int(occ.get("max_occupied", 0))
    mean_occupied = sum(slot_means) if slot_means else None
    slot_occupancy = {
        "total_slots": total_slots,
        "mean_occupied": mean_occupied,
        "utilization": (mean_occupied / total_slots) if (mean_occupied is not None and total_slots > 0) else None,
        "max_occupied_sum": slot_max_sum if slot_means else None,
        "per_process": [s.get("slot_occupancy") for s in snapshots],
    }

    drain_items = [s.get("drain") for s in snapshots if isinstance(s.get("drain"), dict)]
    drain = None
    if drain_items:
        drain = {
            "debt_start": sum(int(d.get("debt_start", 0)) for d in drain_items),
            "acked_in_drain": sum(int(d.get("acked_in_drain", 0)) for d in drain_items),
            "failed_in_drain": sum(int(d.get("failed_in_drain", 0)) for d in drain_items),
            "debt_remaining": sum(int(d.get("debt_remaining", 0)) for d in drain_items),
            "max_duration_ms": max(float(d.get("duration_ms", 0.0)) for d in drain_items),
            "per_process": drain_items,
        }

    ws_items = [s.get("ws_stats") for s in snapshots if isinstance(s.get("ws_stats"), dict)]
    ws_stats = None
    if ws_items:
        fs = sum(int(w.get("frames_sent", 0)) for w in ws_items)
        bs = sum(int(w.get("bytes_sent", 0)) for w in ws_items)
        fr = sum(int(w.get("frames_recv", 0)) for w in ws_items)
        br = sum(int(w.get("bytes_recv", 0)) for w in ws_items)
        ws_stats = {
            "frames_sent": fs,
            "bytes_sent": bs,
            "frames_recv": fr,
            "bytes_recv": br,
            "mean_send_frame_bytes": (bs / fs) if fs else None,
            "mean_recv_frame_bytes": (br / fr) if fr else None,
            "per_process": ws_items,
        }

    out = {
        "slot_occupancy": slot_occupancy,
        "drain": drain,
        "ws_stats": ws_stats,
    }

    if rate is not None and offered is not None and latency_paths is not None:
        in_window = sum(int(s.get("samples", 0)) for s in snapshots)
        completed_total = sum(int(s.get("completed_total", 0)) for s in snapshots)
        admitted = sum(int(s.get("admitted", 0)) for s in snapshots)
        failed = sum(int(s.get("failed", 0)) for s in snapshots)
        warmup_failed = sum(
            sum(int(v) for v in (s.get("warmup_failures") or {}).values())
            for s in snapshots
        )
        merged_result = {
            "samples": in_window,
            "completed_total": completed_total,
            "admitted": admitted,
            "failed": failed,
        }
        fixed = k2.fixed_arrival_metrics(latency_paths, offered, merged_result)
        backlog_items = [s.get("backlog") for s in snapshots if isinstance(s.get("backlog"), dict)]
        max_backlog = sum(int(b.get("max_waiting", 0)) for b in backlog_items) if backlog_items else None
        end_backlog = sum(int(b.get("end_waiting", 0)) for b in backlog_items) if backlog_items else fixed["unsent"]
        first_half = [float(b["first_half_mean"]) for b in backlog_items if b.get("first_half_mean") is not None]
        second_half = [float(b["second_half_mean"]) for b in backlog_items if b.get("second_half_mean") is not None]
        offered_rate_tps = offered / seconds if seconds > 0 else 0.0
        achieved_rate_tps = fixed["acked"] / seconds if seconds > 0 else 0.0
        rate_rel_err = abs(achieved_rate_tps - offered_rate_tps) / offered_rate_tps if offered_rate_tps > 0 else 1.0
        within_1pct = rate_rel_err <= 0.01
        drain_debt_rem = drain["debt_remaining"] if drain else 0
        drain_failed = drain["failed_in_drain"] if drain else 0
        rising_backlog = (
            bool(first_half and second_half and sum(second_half) > max(10.0, 2.0 * sum(first_half)))
            or (end_backlog is not None and end_backlog > 0)
        )
        sustainable = (
            within_1pct
            and fixed["unsent"] == 0
            and failed == 0
            and warmup_failed == 0
            and drain_debt_rem == 0
            and drain_failed == 0
            and not fixed["saturated"]
            and not rising_backlog
        )
        fixed.update({
            "target_rate": rate,
            "offered_rate_tps": offered_rate_tps,
            "achieved_rate_tps": achieved_rate_tps,
            "rate_rel_error": rate_rel_err,
            "within_1pct_offered": within_1pct,
            "in_window_acked": in_window,
            "failed": failed,
            "warmup_failed": warmup_failed,
            "dropped_arrivals": fixed["unsent"],
            "max_backlog": max_backlog,
            "end_backlog": end_backlog,
            "rising_backlog": rising_backlog,
            "sustainable": sustainable,
        })
        out["scheduled"] = fixed

    return out


def stage_transport_overlay(overlay_path, sdk_dir, stage_dir):
    """Resolve an opt-in 4725d overlay path without mutating `sdk_dir`.

    Accepts:
      - a directory already containing `transport-counters.js`, `transport-overlay.js`, and
        `protocol/codec.js` (e.g. an emitted `HIRSEL_SDK/client` directory),
      - a directory (or file inside it) with `transport-counters.js` & `transport-overlay.js`
        whose relative imports (`./browser.js`, `./protocol/...`) live in `sdk_dir/client`, or
      - a standalone JS/MJS module exporting `TransportCounters` and `TransportOverlay`.
    """
    src = Path(overlay_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"transport overlay path does not exist: {src}")
    if src.is_file():
        parent = src.parent
        sibling_counters = parent / "transport-counters.js"
        sibling_overlay = parent / "transport-overlay.js"
        if not (sibling_counters.exists() and sibling_overlay.exists()):
            return src
        if (parent / "protocol" / "codec.js").exists() and (parent / "browser.js").exists():
            return src
        src_dir = parent
    else:
        counters_js = src / "transport-counters.js"
        overlay_js = src / "transport-overlay.js"
        if not counters_js.exists() or not overlay_js.exists():
            raise FileNotFoundError(
                f"transport overlay directory must contain transport-counters.js and transport-overlay.js: {src}"
            )
        if (src / "protocol" / "codec.js").exists() and (src / "browser.js").exists():
            return src
        src_dir = src

    sdk_client = Path(sdk_dir) / "client"
    if not sdk_client.is_dir():
        return src
    stage = Path(stage_dir)
    stage.mkdir(parents=True, exist_ok=True)
    for item in sdk_client.iterdir():
        dst = stage / item.name
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        dst.symlink_to(item.resolve())
    for name in ("transport-counters.js", "transport-overlay.js"):
        dst = stage / name
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        shutil.copy2((src_dir / name).resolve(), dst)
    return stage


def _sum_counts(dicts):
    out = {}
    for d in dicts:
        if not isinstance(d, dict):
            continue
        for k, v in d.items():
            out[k] = out.get(k, 0) + int(v)
    return out


def _opt_min(vals):
    present = [v for v in vals if v is not None]
    return min(present) if present else None


def _opt_max(vals):
    present = [v for v in vals if v is not None]
    return max(present) if present else None


def _merge_latency_stats(items):
    count = sum(int(s.get("count", 0)) for s in items)
    sum_us = sum(float(s.get("sum_us", 0.0)) for s in items)
    unknown = sum(int(s.get("unknown", 0)) for s in items)
    return {
        "count": count,
        "sum_us": sum_us,
        "min_us": _opt_min([s.get("min_us") for s in items]),
        "max_us": _opt_max([s.get("max_us") for s in items]),
        "mean_us": (sum_us / count) if count > 0 else None,
        "histogram": _sum_counts([s.get("histogram") for s in items]),
        "unknown": unknown,
    }


def aggregate_transport_counters(snapshots):
    """Aggregate one or more 4725d `TransportCounters.snapshot()` dicts across processes."""
    if not snapshots:
        raise ValueError("aggregate_transport_counters requires at least one snapshot")
    if len(snapshots) == 1:
        return snapshots[0]
    first = snapshots[0]

    def merge_widths(items):
        return {
            "frames": sum(int(w["frames"]) for w in items),
            "total": sum(int(w["total"]) for w in items),
            "min": _opt_min([w.get("min") for w in items]),
            "max": _opt_max([w.get("max") for w in items]),
            "histogram": _sum_counts([w.get("histogram") for w in items]),
        }

    def merge_range(items):
        lasts = [r.get("last") for r in items if r.get("last") is not None]
        return {
            "min": _opt_min([r.get("min") for r in items]),
            "max": _opt_max([r.get("max") for r in items]),
            "last": lasts[-1] if lasts else None,
        }

    id_items = [s["outbound"]["call"]["identity"] for s in snapshots]
    id_keys = (
        "decoded_frames", "undecoded_frames", "queue_items", "key_bytes",
        "repeat_in_frame", "repeat_from_previous_frame", "repeat_key_bytes",
    )
    identity = {}
    for key in id_keys:
        vals = [d.get(key) for d in id_items if d.get(key) is not None]
        identity[key] = sum(int(v) for v in vals) if vals else None
    identity["client_identity_hashes"] = None
    identity["client_key_normalizations"] = None

    out_calls = [s["outbound"]["call"] for s in snapshots]
    in_batches = [s["inbound"]["batch"] for s in snapshots]
    grants = [s["inbound"]["grants"] for s in snapshots]

    return {
        "format": first["format"],
        "mode": first["mode"],
        "depth": first["depth"],
        "client_count": sum(int(s["client_count"]) for s in snapshots),
        "window_ms": max(float(s["window_ms"]) for s in snapshots),
        "sockets": {
            "opened": sum(int(s["sockets"]["opened"]) for s in snapshots),
            "closed": sum(int(s["sockets"]["closed"]) for s in snapshots),
        },
        "outbound": {
            "frames": sum(int(s["outbound"]["frames"]) for s in snapshots),
            "bytes": sum(int(s["outbound"]["bytes"]) for s in snapshots),
            "ws_bytes": sum(int(s["outbound"]["ws_bytes"]) for s in snapshots),
            "by_tag": _sum_counts([s["outbound"]["by_tag"] for s in snapshots]),
            "call": {
                **merge_widths(out_calls),
                "bytes": sum(int(c["bytes"]) for c in out_calls),
                "by_lead_kind": _sum_counts([c["by_lead_kind"] for c in out_calls]),
                "identity": identity,
            },
            "window": {
                "frames": sum(int(s["outbound"]["window"]["frames"]) for s in snapshots),
                "bytes": sum(int(s["outbound"]["window"]["bytes"]) for s in snapshots),
            },
            "flush_paths": None,
        },
        "inbound": {
            "frames": sum(int(s["inbound"]["frames"]) for s in snapshots),
            "bytes": sum(int(s["inbound"]["bytes"]) for s in snapshots),
            "ws_bytes": sum(int(s["inbound"]["ws_bytes"]) for s in snapshots),
            "by_tag": _sum_counts([s["inbound"]["by_tag"] for s in snapshots]),
            "batch": {
                **merge_widths(in_batches),
                "bytes": sum(int(b["bytes"]) for b in in_batches),
                "queue_rows": sum(int(b["queue_rows"]) for b in in_batches),
                "done_rows": sum(int(b["done_rows"]) for b in in_batches),
                "local_done_rows": sum(int(b["local_done_rows"]) for b in in_batches),
                "rows_by_result": _sum_counts([b["rows_by_result"] for b in in_batches]),
                "round_present": sum(int(b.get("round_present", 0)) for b in in_batches),
            },
            "reset": {
                "frames": sum(int(s["inbound"]["reset"]["frames"]) for s in snapshots),
                "rows": sum(int(s["inbound"]["reset"]["rows"]) for s in snapshots),
            },
            "window": {
                "frames": sum(int(s["inbound"]["window"]["frames"]) for s in snapshots),
                "bytes": sum(int(s["inbound"]["window"]["bytes"]) for s in snapshots),
                "refused": sum(int(s["inbound"]["window"]["refused"]) for s in snapshots),
            },
            "grants": {
                "welcome": sum(int(g["welcome"]) for g in grants),
                "credit_frames": sum(int(g["credit_frames"]) for g in grants),
                "batch_credit": sum(int(g["batch_credit"]) for g in grants),
                "calls": merge_range([g["calls"] for g in grants]),
                "bytes": merge_range([g["bytes"] for g in grants]),
            },
            "queue_ready": _sum_counts([s["inbound"]["queue_ready"] for s in snapshots]),
        },
        "lost_or_unknown": {
            "total": sum(int(s["lost_or_unknown"]["total"]) for s in snapshots),
            "inbound": _sum_counts([s["lost_or_unknown"]["inbound"] for s in snapshots]),
            "outbound": _sum_counts([s["lost_or_unknown"]["outbound"] for s in snapshots]),
        },
        "per_process": snapshots,
    }


def aggregate_transport_overlays(proc_entries):
    """Aggregate per-process 4725d `TransportOverlay.snapshot()` lists across all clients."""
    overlays = []
    for entry in proc_entries:
        if isinstance(entry, dict) and "client_overlays" in entry:
            overlays.extend(entry["client_overlays"])
        elif isinstance(entry, list):
            overlays.extend(entry)
        else:
            overlays.append(entry)
    if not overlays:
        raise ValueError("aggregate_transport_overlays requires at least one client overlay snapshot")

    first = overlays[0]
    weighted_occ = [
        (float(o["slots"]["effective_occupancy"]["mean"]), int(o["depth"]))
        for o in overlays
        if o["slots"]["effective_occupancy"].get("mean") is not None
    ]
    occ_mean = (
        sum(m * d for m, d in weighted_occ) / sum(d for _, d in weighted_occ)
        if weighted_occ
        else None
    )

    phase_names = ("staged", "in_flight", "replied", "unattributed")
    phases = {}
    for pname in phase_names:
        p_items = [o["slots"]["phases"][pname] for o in overlays if pname in (o["slots"].get("phases") or {})]
        means = [float(p["mean"]) for p in p_items if p.get("mean") is not None]
        phases[pname] = {
            "now": sum(int(p["now"]) for p in p_items),
            "mean": sum(means) if means else None,
            "max": sum(int(p["max"]) for p in p_items),
        }

    seg_names = ("idle_gap_us", "dispatch_delay_us", "in_flight_wire_us", "post_recv_resolve_us")
    segments = {name: _merge_latency_stats([o["segments"][name] for o in overlays]) for name in seg_names}

    hw_branches = ("after_small_call", "other")
    head_wait_us = {
        b: _merge_latency_stats([o["flush"]["head_wait_us"][b] for o in overlays])
        for b in hw_branches
    }

    return {
        "format": first["format"],
        "depth": int(first["depth"]),
        "client_count": len(overlays),
        "window_ms": max(float(o["window_ms"]) for o in overlays),
        "slots": {
            "submits": sum(int(o["slots"]["submits"]) for o in overlays),
            "completes": sum(int(o["slots"]["completes"]) for o in overlays),
            "active_now": sum(int(o["slots"]["active_now"]) for o in overlays),
            "effective_occupancy": {
                "mean": occ_mean,
                "max": max(float(o["slots"]["effective_occupancy"]["max"]) for o in overlays),
            },
            "phases": phases,
        },
        "segments": segments,
        "unattributed": {
            k: sum(int(o["unattributed"][k]) for o in overlays)
            for k in ("call_frames", "call_items", "reply_frames", "reply_rows", "foreign_socket_frames")
        },
        "flush": {
            "call_frames": sum(int(o["flush"]["call_frames"]) for o in overlays),
            "by_reason": _sum_counts([o["flush"]["by_reason"] for o in overlays]),
            "internal_credit_branch": first["flush"].get("internal_credit_branch", "unknown"),
            "head_wait_us": head_wait_us,
            "coalesce_width": first["flush"].get("coalesce_width", 8),
            "timer_depth_gate": first["flush"].get("timer_depth_gate", "unknown"),
        },
        "unobserved": dict(first.get("unobserved") or {
            "client_queue_to_encode_us": None,
            "server_turnaround_us": None,
        }),
        "misuse": {
            k: sum(int(o["misuse"][k]) for o in overlays)
            for k in ("slot_out_of_range", "double_submit", "complete_without_submit")
        },
        "per_client": overlays,
    }


def transport_overlay_summary(counters, overlay):
    """Compact cell.json summary preserving key 4725d discriminator & counter fields."""
    call = counters["outbound"]["call"]
    batch = counters["inbound"]["batch"]
    grants = counters["inbound"]["grants"]
    hw = overlay["flush"]["head_wait_us"]
    return {
        "counters_format": counters["format"],
        "overlay_format": overlay["format"],
        "call_frames": call["frames"],
        "call_width_mean": (call["total"] / call["frames"]) if call["frames"] else None,
        "call_width_min": call["min"],
        "call_width_max": call["max"],
        "call_width_histogram": call["histogram"],
        "batch_frames": batch["frames"],
        "batch_width_mean": (batch["total"] / batch["frames"]) if batch["frames"] else None,
        "batch_width_histogram": batch["histogram"],
        "round_present": batch.get("round_present", 0),
        "credit_refills": {
            "welcome": grants["welcome"],
            "credit_frames": grants["credit_frames"],
            "batch_credit": grants["batch_credit"],
            "post_credit_refill_flushes": overlay["flush"]["by_reason"].get("post_credit_refill", 0),
        },
        "head_wait_us": {
            "after_small_call": hw["after_small_call"],
            "other": hw["other"],
        },
        "slots_phases": overlay["slots"]["phases"],
        "identity": call.get("identity"),
    }
