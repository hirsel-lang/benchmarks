"""Count successful journal durability I/O in one database cgroup on ext4."""

import re
from pathlib import Path

import iostat

SYNC = 0
COUNTER = "ext4-completed-durability-v1"
MAP_ROW = re.compile(r"@completed\[([01]), (.*), ([^,]*)\]: (\d+)")


def script(cgroup):
    scope = f'cgroup == cgroupid("{cgroup}")'
    return r"""
BEGIN { printf("READY\n"); }

// IOCB_DSYNC and IOCB_SYNC carry both the file flags and per-write RWF_* flags.
kfunc:io_write,kfunc:io_write_fixed /SCOPE/ {
    @ring_request[tid] = (uint64)args->req;
}
kretfunc:io_write,kretfunc:io_write_fixed /@ring_request[tid]/ {
    $_ = delete(@ring_request[tid]);
}
kfunc:ext4_file_write_iter /SCOPE && @ring_request[tid] && (args->iocb->ki_flags & 6)/ {
    $file = args->iocb->ki_filp->f_path.dentry;
    $req = @ring_request[tid];
    @ring_parent[$req] = str($file->d_parent->d_name.name);
    @ring_name[$req] = str($file->d_name.name);
    @ring_durable[$req] = 1;
}
tracepoint:io_uring:io_uring_complete /@ring_durable[(uint64)args->req]/ {
    $req = (uint64)args->req;
    if (args->res > 0) {
        @completed[1, @ring_parent[$req], @ring_name[$req]] = count();
    }
    $_ = delete(@ring_durable[$req]);
    $_ = delete(@ring_parent[$req]);
    $_ = delete(@ring_name[$req]);
}
kretfunc:ext4_file_write_iter /SCOPE && !@ring_request[tid] && (args->iocb->ki_flags & 6) && retval > 0/ {
    $file = args->iocb->ki_filp->f_path.dentry;
    @completed[1, str($file->d_parent->d_name.name), str($file->d_name.name)] = count();
}

// Count only an explicit successful fsync/fdatasync, never a sync performed
// inside a synchronous write. Both syscall and io_uring fsync use this exit.
tracepoint:syscalls:sys_enter_fsync,tracepoint:syscalls:sys_enter_fdatasync,kprobe:io_fsync /SCOPE/ {
    @explicit_sync[tid] = 1;
}
tracepoint:syscalls:sys_exit_fsync,tracepoint:syscalls:sys_exit_fdatasync,kretprobe:io_fsync /@explicit_sync[tid]/ {
    $_ = delete(@explicit_sync[tid]);
}
kretfunc:ext4_sync_file /@explicit_sync[tid] && retval == 0/ {
    $file = args->file->f_path.dentry;
    @completed[0, str($file->d_parent->d_name.name), str($file->d_name.name)] = count();
}
END {
    print(@completed);
    clear(@completed);
    clear(@ring_request);
    clear(@ring_durable);
    clear(@ring_parent);
    clear(@ring_name);
    clear(@explicit_sync);
    printf("DONE\n");
}
""".replace("SCOPE", scope)


def start(cgroup, trace):
    return iostat.Tracer(cgroup, trace, program=script)


def files(trace):
    trace = Path(trace)
    log = trace.with_suffix(".log")
    if log.read_text().strip():
        raise RuntimeError(f"durability tracer reported errors; see {log}")
    lines = trace.read_text().splitlines()
    if "DONE" not in lines:
        raise RuntimeError(f"incomplete durability trace in {trace}")
    counts = []
    for line in lines:
        if line.startswith("@completed"):
            match = MAP_ROW.fullmatch(line)
            if not match:
                raise RuntimeError(f"invalid durability row in {trace}: {line!r}")
            op, parent, name, count = match.groups()
            counts.append({"operation": "sync" if int(op) == SYNC else "write",
                           "parent": parent, "file": name, "count": int(count)})
    return counts


def is_journal(engine, parent, name):
    if engine.startswith("hirsel"):
        return re.fullmatch(r"j-\d+", name) is not None
    if engine.endswith("-pg"):
        return parent == "pg_wal" and re.fullmatch(r"[0-9A-F]{24}", name) is not None
    if engine.startswith("node-sqlite") or engine == "convex":
        return name.endswith(("-wal", "-journal"))
    if engine == "spacetimedb":
        return name.endswith(".stdb.log")
    raise ValueError(f"no journal files defined for {engine}")


def count_by_file_class(engine, rows):
    counts = {name: {"write": 0, "sync": 0} for name in ("segment", "end", "other")}
    for row in rows:
        parent, name = row["parent"], row["file"]
        if is_journal(engine, parent, name):
            bucket = "segment"
        elif engine.startswith("hirsel") and re.fullmatch(r"j-\d+\.end", name):
            bucket = "end"
        else:
            bucket = "other"
        counts[bucket][row["operation"]] += row["count"]
    return counts


def summarize(engine, trace):
    rows = files(trace)
    counts = count_by_file_class(engine, rows)
    segment = counts["segment"]
    return {
        "durability_counter": COUNTER,
        "durability_counts": counts,
        "journal_completions": segment["sync"] + segment["write"],
        "journal_syncs": segment["sync"],
        "journal_writes": segment["write"],
        "durability_by_file": rows,
    }
