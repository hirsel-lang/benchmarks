"""Inventory a healthy, closed Directory image before cache eviction."""
import re
import struct
from collections import defaultdict

# STORE-FORMAT.md sections 2.1, 2.3 and AP14.
FRAME_HEADER = struct.Struct("<HHIQ")
HEADER_SIZE = FRAME_HEADER.size + 56
MANIFEST_PREFIX_SIZE = 220
CHECKPOINT_ENVELOPE = 0x58444943
CHECKPOINT_INDEX = struct.Struct("<IQQI32s")
MAIN_BRANCH = struct.Struct("<IIH")
PACK_FAMILIES = ("page_pack", "blob_pack", "inventory_pack", "tiered_page_pack", "tiered_blob_pack")


def header(data, role):
    kind, flags, size, _ = FRAME_HEADER.unpack_from(data)
    if (kind, flags, size, data[16:24], data[28]) != (1, 1, 56, b"HIRSTORE", role):
        raise ValueError(f"unrecognized Store HEADER for role {role}")


def manifest_fields(raw):
    header(raw, 1)
    offset = HEADER_SIZE
    while offset < len(raw):
        kind, _, size, _ = FRAME_HEADER.unpack_from(raw, offset)
        start = offset + FRAME_HEADER.size
        offset = start + size
        if offset > len(raw):
            raise ValueError("truncated MANIFEST frame")
        if kind == 0x31:
            payload = raw[start:offset]
            generation, = struct.unpack_from("<Q", payload)
            first_live, prev_first = struct.unpack_from("<QQ", payload, 48)
            # Indexed AP14 manifests insert the authenticated checkpoint reference before the branches.
            branch_offset = MANIFEST_PREFIX_SIZE
            fields = {}
            tag, = struct.unpack_from("<I", payload, branch_offset)
            if tag == CHECKPOINT_ENVELOPE:
                _, index_pack, _, _, _ = CHECKPOINT_INDEX.unpack_from(payload, branch_offset)
                fields["checkpoint_index_pack"] = index_pack
                branch_offset += CHECKPOINT_INDEX.size
            branches, branch_id, name_len = MAIN_BRANCH.unpack_from(payload, branch_offset)
            name_offset = branch_offset + MAIN_BRANCH.size
            if not branches or branch_id or payload[name_offset:name_offset + name_len] != b"main":
                raise ValueError("MANIFEST has no main branch")
            version, = struct.unpack_from("<Q", payload, name_offset + name_len + 4 + 8)
            return dict(fields, generation=generation, first_live=first_live, prev_first=prev_first,
                        checkpoint_version=version, store_format=struct.unpack_from("<I", raw, 24)[0])
    raise ValueError("MANIFEST frame missing")


def inventory(root):
    primary = (root / "MANIFEST.a").read_bytes()
    if primary != (root / "MANIFEST.b").read_bytes():
        raise ValueError("benchmark image has unequal MANIFEST slots")
    families = defaultdict(lambda: {"count": 0, "bytes": 0})
    for path in root.iterdir():
        if not path.is_file():
            continue
        name = path.name
        if name in ("MANIFEST.a", "MANIFEST.b"):
            family = "manifest"
        elif name == "LOCK":
            family = "lock"
        elif re.fullmatch(r"j-[1-9][0-9]*", name):
            family = "journal"
        elif re.fullmatch(r"j-[1-9][0-9]*\.end", name):
            family = "journal_end"
        elif re.fullmatch(r"p-[1-9][0-9]*", name):
            with path.open("rb") as stream:
                raw = stream.read(HEADER_SIZE)
            header(raw, 3)
            family = PACK_FAMILIES[raw[30]]
        else:
            family = "temporary" if name.endswith(".tmp") else "other"
        families[family]["count"] += 1
        families[family]["bytes"] += path.stat().st_size
    return dict(manifest_fields(primary), file_families=dict(sorted(families.items())))
