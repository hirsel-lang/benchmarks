# Large bodies through a Place

A standalone Place with an in-memory Store serves two managed HTTP routes whose `body_max` is
4 MiB, four times the default. One client posts a 4 MiB body 100 times over one loopback
connection, after 10 requests that do not count, and checks every reply.

| Row | Reply |
| --- | --- |
| `upload-4m` | The body's length and last byte |
| `echo-4m` | The whole body, compared byte by byte |

A lower body limit anywhere on the path answers with another status and fails the row.
