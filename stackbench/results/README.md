# Live attempts, 27 December 2026

One ecommerce L1–L3 attempt per model, with zero repairs. Treat them as diagnostics that find Hirsel gaps, not as leaderboard results. Each model ran once, with a different client.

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
