# Compile time per source token

Use the portable runner's `per-token/core` row to compare one Hirsel build with Rust’s dev and release profiles. Pin the runner to one idle physical core. The setup and every compiler invocation honor that affinity. The harness chooses the first CPU in its allowed mask.

## What is timed

Each sample compiles and links one program. The timer excludes source export, token counting, cleanup and running the linked program. The runner also records the image size and peak process memory. Results use three samples per engine. The compiler’s own deadlines still apply within the runner’s 900-second sample limit.

* Hirsel builds the compiler with one job, the frozen workspace lock, offline resolution, a new sample-local cache and no resident compiler. The build must report positive native compilation, zero reused functions and no artifact hit. The resulting executable must reject an unknown mode with the expected message and exit code.
* Rust 1.99.0 builds `hirsel-core-ir` and a small executable calling its revision function. Setup builds dependencies once per profile. Each sample cleans the target crate, verifies its library and executable are gone, then rebuilds offline with incremental compilation disabled and 16 codegen units on the same core. The linked probe must print `true` and exit successfully.

The two compilers receive different programs. Time per token describes throughput on those specific inputs. It does not predict the relative time to build a single application in the two languages.

## Pinned inputs

| Input | Revision | Production files | Tokens |
| --- | --- | ---: | ---: |
| Hirsel compiler, source library and Unicode text | [63b538f72118](https://github.com/hirsel-lang/hirsel/tree/63b538f72118f6e95ef9a234fd1417fae9a6851e/compiler) | 585 | 5,683,173 |
| Rust core IR crate | [e615e5e1c3fc](https://github.com/hirsel-lang/hirsel/tree/e615e5e1c3fc019acd6ed7c3533638ffb51ea22b/crates/hirsel-core-ir) | 212 | 584,326 |

The Hirsel counter uses the pinned source lexer and excludes comments, documentation and EOF. It verifies both the file and token totals at setup. Rust uses the precomputed count of the crate's dependency-file sources with Pygments 2.17.2. The probe and previously built dependencies are outside that count. Both Rust profiles list the same 212 source files. A separate recount that joins contiguous string fragments, numeric suffixes and all lifetime names gave 584,242 tokens. The benchmark retains the established denominator for continuity. The difference changes the time per Rust token by about 0.014%.

Epoch 3 measures the single native Hirsel build and keeps both Rust profiles. Epoch 2 replaced the earlier 347-file Hirsel corpus at `73ec8ff05f30`. Its compiler and lexer no longer compile under the current language rules. The Rust pin is unchanged. Keep results from different epochs separate.
