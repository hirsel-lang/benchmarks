# Live attempts, 27 December 2026

One ecommerce L1–L3 attempt per model, with zero repairs. Treat them as diagnostics that find Hirsel gaps, not as leaderboard results. Each model ran once, with a different client.

## Kit `20b40deb69d1`: after the backlog fixes

The same attempt on a kit with the ten [backlog](#hirsel-improvement-backlog) fixes. Same upstream commit, condition, clients and zero repairs, and no follow-up.

**The fixes did not raise the score.** Helium gained one check and Claude lost one, which one attempt per model cannot tell from chance. Both now fail the same seven checks, all live refresh. Coding time fell by 12% for Helium and 24% for Claude.

| | Helium `7c3c48821f7d` | Helium `20b40deb69d1` | Claude `7c3c48821f7d` | Claude `20b40deb69d1` |
|---|---|---|---|---|
| **Points** | 75/177 (42.4%) | **77/177 (43.5%)** | 79/177 (44.6%) | **77/177 (43.5%)** |
| **Features** | 11/27 | **11/27** | 12/27 | **11/27** |
| **Checks passed** | 50/113 | **51/113** | 52/113 | **51/113** |
| Failed, blocked, unmeasured | 8, 55, 0 | 7, 55, 0 | 6, 55, 0 | 7, 55, 0 |
| L1, L2, L3 checks run | 10/10, 44/51, 37/38 | 10/10, 45/51, 37/38 | 10/10, 45/51, 38/38 | 10/10, 45/51, 37/38 |
| Coding time | 1,541 s | 1,351 s (481 + 545 + 325) | 3,181 s | 2,414 s (902 + 1,077 + 435) |
| Grading time | 631 s | 696 s | 640 s | 491 s |
| Model turns | 162 | 121 | 195 | 214 |
| Output tokens | 238,212 | 245,891 | 303,994 | 284,158 |
| Cache-read tokens | 26.2 M | 21.7 M | 21.3 M | 18.5 M |

Details are in [helium-20b40deb69d1.json](helium-20b40deb69d1.json) and [claude-20b40deb69d1.json](claude-20b40deb69d1.json).

| Check | What it needs | Helium | Claude |
|---|---|---|---|
| `3b` | Stock drops on open pages after a purchase | fails, as before | fails, as before |
| `4c` | A cart change reaches the shopper's other page | fails, as before | fails, as before |
| `2c` | The ranking reorders on open pages | fails, as before | fails, as before |
| `901a`, `901d` | Stock written directly to the database reaches open pages, also after a reconnect | fail, as before | fail, as before |
| `7c` | A warehouse restock reaches open pages | fails, as before | fails, as before |
| `613a` | Support status and replies appear live | fails, as before | **fails, passed before** |
| `101a` | An untrusted origin cannot buy | **passes, failed before** | passes, as before |

**Why live refresh still fails.** The recipe is now easy to find: `explain index` names it, and both models printed it from the cookbook in L1. Neither used it, because no level prompt asks for live refresh. Helium's app never refreshes an open page. Claude's refreshes only when its tab becomes visible again. The earlier follow-up shows that both can build it when asked.

**Why `101a` passes for Helium.** This app sends a bearer token from `localStorage` instead of a cookie, so another origin has no credential to borrow. It has no `Origin` check, so the recipe did not cause the change.

### What the fixes changed for the models

- **Offline docs work.** Both used `docs search` and `docs show` in L1. Neither met the old "requires an installed Hirsel prefix" error.
- **Less searching.** Helium's L1 `inspect` calls fell from 67 to 39. Claude read standard library source through `inspect --source` and the path in the index during L1.
- **Errors carry the repair.** OWN-14 and OWN-8 print a `clone(...)` or destructuring form, and OWN-7 shows the `mut` to insert. LANG-17 lists the missing arms, LANG-20 gives the `FrozenBytes` edit, and the reserved word `bytes` is named, now under LANG-2.
- **Fewer dead ends.** The refused build prints the full `--approve` command, and both models used it. Bare `hirsel test` runs.

### Friction that remains

1. **`hirsel fix` drops a whole round for one bad edit.** Helium's L1 run had 23 LANG-17 repairs ready. One change introduced OWN-7, so none were written and Helium edited the arms by hand.
2. **LANG-9 does not name the fields.** Claude got "expected 9 fields, found 4" and, seven times in one check, "expected a unique payload label" for `Json(200, body: ...)`. Neither says which label is missing or wrong.
3. **LANG-5 is still generic elsewhere.** A record field default such as `variants: List[String] = []` gives only "unexpected token".
4. **`docs show` rejects a guessed anchor without listing the real ones.** `docs search live update` without quotes ends at "unexpected argument".
5. **`inspect` refuses `--interface` with `--source`.** Claude tried both together in L1.

### Limits of this run

- Kit `hirsel 0.0.0-dev (20b40deb69)`, binary SHA-256 `3644fc9f29513bea811fb0e1607369f173ecaa92f259121fb095186867f3edd8`.
- Grading used four shards instead of six. Helium's L1 was coded on one host and everything after it ran on another. Claude shared the first host with other work. Compare times loosely.
- Helium's attempt was resumed before L2 and again before L3. Each resume restored the agent's home but started an empty Store, so those sessions did not see earlier data.
- The Playwright image's Node 24.18.1 crashes in `undici` when an app closes a readiness response that the grader never reads. That left some of Helium's first grades empty. The runner now grades with its own Node (22.24 here), and those suites were graded again. Claude's L1 was graded before the change.
- `check-observer.mjs` and `check-fault-boundary.mjs` fail on a clean checkout: the reference app's `JWT_SECRET` defaults to an empty string, so every sign-up returns 500. Both passed with a temporary secret in the image. Live attempts do not use that app. `check-qualification.mjs` was not run.

## Kit `7c3c48821f7d`: baseline

Upstream `5c35bf8d` (its last `tools/stack-bench` change is `712b61dc55`), kit `7c3c48821f7d`, condition `neutral-no-sdk`. All model-free gates passed first on these versions.

| | Gemini Helium | Claude Opus 5.6 |
|---|---|---|
| Model ID | `gemini-helium-high`, served as `gemini-4-helium` | `claude-opus-5-6` |
| Client | OpenCode 2.6.7 | Claude Code 2.1.329, effort `high` |
| **Features** | **11/27** | **12/27** |
| **Checks** | **50/113** (8 failed, 55 blocked) | **52/113** (6 failed, 55 blocked) |
| **Points** | **75/177** | **79/177** |
| L1, L2, L3 checks run | 10/10, 44/51, 37/38 | 10/10, 45/51, 38/38 |
| Coding time | 1,541 s (555 + 616 + 369) | 3,181 s (1,247 + 1,287 + 647) |
| Grading time | 631 s | 640 s |
| Model turns | 162 | 195 |
| Follow-up: failed L2 suites | 7/8 checks, 402 s | 7/7 checks, 1,168 s |

A level includes earlier checks again, so level counts do not add up to the total. A blocked check never ran because it depends on a failed feature. Details are in [helium.json](helium.json) and [claude.json](claude.json).

## What failed

**Live refresh: 7 of Helium's 8 failures and all 6 of Claude's.** Pages already open did not show changes made in another browser or directly in the database. None of the three level prompts asks for this. The failures stop purchasing, the cart and warehouse administration, and that blocks 55 checks for each model.

**Purchase from an untrusted origin (`101a`): Helium only.** Helium relied on a `SameSite=Lax` cookie and never checked `Origin`. Claude wrote its own origin check. The prompts do not ask for this either.

**Follow-up.** Each model got its L2 app back with [live refresh stated as a requirement](../follow-up-live.md) and no hint about Hirsel modules. Only its failed suites were graded again. Both passed every live check. Helium polled every 750 ms and still failed `101a`, which the follow-up did not mention. Claude searched the primer and cookbook for a recipe, found none, read the standard library source and built a WebSocket. Hirsel can do this, but its offline guides do not lead anyone to it.

## Hirsel improvement backlog

Ranked by likely effect on a fresh agent. Paths are in the Hirsel repository. "Both" means both models hit it.

1. **No live-update or origin-check recipe.** Both. `hirsel explain index`, `primer` and `cookbook` never mention WebSocket or event streams, although `std.sse`, `std.websocket`, `std.http.origin_matches` and `std.http_origin` exist. Add one cookbook recipe that pushes Store changes to open pages, including writes from another process, and one that refuses cross-origin writes. `docs/COOKBOOK.md`, `docs/PRIMER.md`.
2. **`hirsel docs search` and `docs show` do not work in the self-host kit.** Both. They answer "offline docs sidecar requires an installed Hirsel prefix" (`compiler/hirsel-cli-args/startup_cmds.hirsel:453`), while `explain index` lists `guide/…` and `spec/…` IDs. Links such as `spec/hdata.md#program` end at "unknown rule" (`compiler/hirsel-core-diag/explain.hirsel:278`). Ship the sidecar in the kit, or serve these IDs from `explain`.
3. **Standard library source and examples are hidden.** Both. The source ships at `/opt/hirsel/toolchain/lsp/std@1/src`, but nothing says so. Claude searched the compiler's binary capture in L1 and found the source by searching the disk only in the follow-up. Helium made 67 `inspect` calls in L1. The full std interface is 695 KB. Name the path in `explain index`, and add a source or example view to `inspect`.
4. **LANG-5 does not name reserved words.** Claude, in L2 and L3. `let bytes = n` gives "expected a name", then "construct outside the source subset" at each use (`compiler/hirsel-source/syntax_fault.hirsel:64,82`). Say that `bytes` is reserved. The formatter already prints what it found. `Result<(), E>` gets the same generic message with no hint to write `[...]`.
5. **Ownership and exhaustiveness errors offer no fix.** Both hit OWN-14 "only a whole owning slot can move" (`compiler/hirsel-compiler/check_update.hirsel:58`). OWN-8 "cannot move out of a view" recurred in Helium's L1, L2 and L3. LANG-17 refused `_` arms 15 times in Helium's L1. Print the clone or destructuring form for the first two and the missing arms, ready to paste, for LANG-17, including when the enum is in another module.
6. **Some fixes point the wrong way.** `string.replace` suggests `std.file`, whose `replace` writes a file to disk. Claude named a parameter `env: Env`, which hides the module `env`, and PROG-2 then suggests `env.get(env, env, …)` (`compiler/hirsel-compiler/check_suggest.hirsel:844`). `arc.get` (13 times, Helium) suggests `args`, `env` or `map` and does not say that an Arc reads directly. Rank candidates by argument types and detect shadowing.
7. **Grant errors do not show a valid form.** Both. `Net(Resolve)` gives "expected Net rule" (`compiler/hirsel-compiler/check_package_policy.hirsel:590,658`, `check_package_fields.hirsel:1847`) and `Net(Resolve(names: "*"))` gives "expected string" (`check_package_fields.hirsel:394`). Only `Net(Resolve("*"))` works, although Listen and Connect need labels. The position is always `hirsel.hdata:1`. On the command line, a bare `Resolve` gives "invalid or unsupported Net grant" (`tools/self-hosting/prepared_driver.hirsel:2677`). Print the accepted form and the real position.
8. **Command-line dead ends.**
   - Bare `hirsel test` is refused (`compiler/hirsel-cli-args/parse.hirsel:215`). Helium hit it in two sessions. Default to `--all`.
   - `hirsel inspect std.http.query_param` answers "no package directory" (`tools/self-hosting/prepared_inspect.hirsel:665`). Suggest `inspect --std --module http --filter query_param`.
   - `hirsel new /absolute/path` is refused (`compiler/hirsel-cli-args/new_package.hirsel:246`).
9. **LANG-20 on `const X: Bytes = b"…"`** names FrozenBytes but gives no fix. Claude. Suggest the changed declaration.
10. **Store approval changes with every toolchain.** Harness setup. Each kit update needs a new `--approve` digest, and `--frozen` reports the digest mismatch and the stale lock in separate runs. Report both at once.

**Helium-specific:** it missed the origin check twice, and it repeated wildcard arms and nonexistent functions more often than Claude. Claude hit the same kinds of diagnostic less often.

**Not Hirsel:** the image has no Python, its `/tmp` does not allow running programs, and Claude's file reader cannot open files there.

## Limits

- One attempt per model cannot separate a two-check difference from chance.
- The gateway refused Helium through Claude Code, so Helium used OpenCode.
- Helium's L1 time comes from its transcript because OpenCode did not exit by itself. The runner now stops it.
- Claude's attempt began on a runner that waited for `/api/items` before grading. The current runner waits for `/`, as upstream does. Claude's app serves both.
- One Claude check was inconclusive on its first grading and passed when its suite was graded again.
- Grading ran on copies of each app, and the coding container had ordinary internet access.
