# Hirsel benchmarks

Benchmarks written in [Hirsel](https://github.com/hirsel-lang/hirsel). Each suite has its own
directory with pinned dependencies and the commands to reproduce it.

| Suite | Measures |
|---|---|
| [CLI comparison](cli-suite/) | 18 tools on one CPU, with SHA-256 verification and a combined Markdown report |
| [grep](grep/) | 28 search timings and two pattern checks for hgrep, bgrep and ripgrep |
| [http](http/) | Plaintext and JSON over HTTP/1.1 beside Go and H2O, with TechEmpower's tests |
| [jq](jq/) | 38 JSON filters and upstream CLI conformance for hjq, jq, kjq and bjq, plus optional jaq timings |
| [language-index](language-index/) | 96 small programs beside C, from the Agentic Language Index |
| [radix-retriever](radix-retriever/) | One-million-pixel LSD radix restore of `dog.gray`, ported from Kujo |
| [twelve-dollar-server](twelve-dollar-server/) | A JSON API over SQLite on one virtual CPU, from the $12 server challenge |
| [UI](ui/) | Draw lists alongside Rune, offscreen Vulkan submissions alongside GPUI, and chat interactions |

Run `make -C cli-suite measure` to compare Hirsel, the available b-series
tools and the fastest verified original per case. The [suite guide](cli-suite/)
lists dependencies and explains how to select a CPU or use local builds.

[wc](wc/) · [sort](sort/) · [fd](fd/) · [sd](sd/) · [du](du/) · [awk](awk/) · [csv](csv/) · [loc](loc/) · [bat](bat/) · [hash](hash/) · [grep](grep/) · [sed](sed/) · [fzf](fzf/) · [jq](jq/) · [diff](diff/) · [toml](toml/) · [md](md/) · [ps](ps/)

Licensed under [MIT](LICENSE).
