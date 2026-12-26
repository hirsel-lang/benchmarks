# Hirsel benchmarks

Benchmarks written in [Hirsel](https://github.com/hirsel-lang/hirsel). Each suite has its own
directory with pinned dependencies and the commands to reproduce it.

| Suite | Measures |
|---|---|
| [grep](grep/) | 24 search timings and two pattern checks for hgrep, bgrep and ripgrep |
| [http](http/) | Plaintext and JSON over HTTP/1.1 beside Go and H2O, with TechEmpower's tests |
| [jq](jq/) | 38 JSON filters and upstream CLI conformance for hjq, jq, kjq and bjq |
| [language-index](language-index/) | 96 small programs beside C, from the Agentic Language Index |
| [radix-retriever](radix-retriever/) | One-million-pixel LSD radix restore of `dog.gray`, ported from Kujo |
| [twelve-dollar-server](twelve-dollar-server/) | A JSON API over SQLite on one virtual CPU, from the $12 server challenge |

Licensed under [MIT](LICENSE).
