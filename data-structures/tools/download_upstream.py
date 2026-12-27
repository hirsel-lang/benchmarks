#!/usr/bin/env python3
"""Download the public gemini-neon data-structure benchmark files.

The benchmark pages link directly to the model solutions, but not to the
language harness files.  Harness filenames are therefore taken from the
generation logs/binding documents and probed explicitly; every probe is
recorded in upstream-manifest.json, including 404s.
"""
from __future__ import annotations

import concurrent.futures
import html
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://ben-chmarks.com"
PAGE_BASE = f"{BASE}/gemini-neon"
DS = ["btree", "dlist", "hashmap", "heap", "radix", "rbtree", "rtree", "skiplist", "unionfind"]
LANG_EXT = {"c": "c", "cpp": "cpp", "rust": "rs", "zig": "zig", "go": "go"}
LANGS = list(LANG_EXT)

def fetch(url: str, timeout=30) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "hirsel-bench-ds-step1/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("content-type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("content-type", "")
    except Exception as e:
        return 0, str(e).encode(), "transport-error"

def write_bytes(rel: str, data: bytes) -> None:
    path = ROOT / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)

def main() -> None:
    jobs: dict[str, str] = {}
    probes: set[str] = set()
    solution_links: dict[str, list[str]] = {}

    for ds in DS:
        page_url = f"{PAGE_BASE}/{ds}/index.html"
        status, body, ctype = fetch(page_url)
        if status != 200:
            raise SystemExit(f"failed to fetch {page_url}: HTTP {status}: {body[:200]!r}")
        text = body.decode("utf-8", "replace")
        links = sorted(set(html.unescape(x) for x in re.findall(r'href="([^"]+)"', text)))
        found = []
        for link in links:
            marker = f"benchmarks/{ds}/solutions/gemini-4-neon_high/"
            if marker not in link:
                continue
            rel = link[link.index(marker):]
            parts = rel.split("/")
            if len(parts) >= 6 and parts[4] in LANGS:
                found.append(rel)
                jobs[rel] = f"{BASE}/{rel}"
        solution_links[ds] = found

        prompt_rel = f"benchmarks/{ds}/PROMPT.md"
        jobs[prompt_rel] = f"{BASE}/{prompt_rel}"

        for lang, ext in LANG_EXT.items():
            for name in [f"driver.{ext}", "BINDING.md"]:
                rel = f"benchmarks/{ds}/lang/{lang}/{name}"
                jobs[rel] = f"{BASE}/{rel}"

            # Build/test harness candidates.  Most of these are expected to
            # be absent publicly; probing them pins down exactly what was
            # tried instead of guessing from directory names.
            candidates = ["run-tests", "run_tests", "test.sh", "tests.py", "SPEC.md", "Makefile"]
            if lang in {"c", "cpp"}:
                candidates += ["CMakeLists.txt"]
            if lang == "rust":
                candidates += ["Cargo.toml", "Cargo.lock", "build.rs"]
            if lang == "go":
                candidates += ["go.mod", "go.sum"]
            if lang == "zig":
                candidates += ["build.zig", "build.zig.zon"]
            for name in candidates:
                rel = f"benchmarks/{ds}/lang/{lang}/{name}"
                probes.add(rel)

        for name in ["SPEC.md", "run-tests", "run_tests", "test.sh", "tests.py", "Makefile", "README.md"]:
            probes.add(f"benchmarks/{ds}/{name}")

    # Probe candidates are only materialized if they exist, but every probe is
    # recorded in the manifest either way.
    for rel in sorted(probes):
        jobs.setdefault(rel, f"{BASE}/{rel}")

    manifest = {
        "downloaded_at_unix": int(time.time()),
        "base": BASE,
        "page_base": PAGE_BASE,
        "solution_links_by_benchmark": solution_links,
        "files": {},
    }

    def one(item: tuple[str, str]):
        rel, url = item
        status, body, ctype = fetch(url)
        return rel, url, status, body, ctype

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for rel, url, status, body, ctype in pool.map(one, sorted(jobs.items())):
            entry = {"url": url, "status": status, "content_type": ctype, "bytes": len(body)}
            if status == 200:
                write_bytes(rel, body)
                entry["downloaded"] = True
            else:
                entry["downloaded"] = False
                entry["error_preview"] = body[:160].decode("utf-8", "replace")
            manifest["files"][rel] = entry

    write_bytes("upstream-manifest.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    ok = sum(1 for x in manifest["files"].values() if x["downloaded"])
    missing = len(manifest["files"]) - ok
    print(f"downloaded {ok}; missing/unfetchable {missing}; total probed {len(manifest['files'])}")

if __name__ == "__main__":
    main()
