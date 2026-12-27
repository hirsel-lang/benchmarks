# Hirsel

Use native Hirsel for the server and Hirsel Store for the application data.
Choose the libraries, architecture, and project structure.

## Connection

| Setting | Value |
|---|---|
| `DATABASE_URL` | `<DATABASE_URL>` |
| Web application | `http://localhost:<APP_PORT>` |

The Hirsel Store service is already running. Use the exact `DATABASE_URL`. Do not
start another Store, connect to another instance, or create another database.
Serve the complete application on `<APP_PORT>`.
Read `DATABASE_URL` from the process environment at startup. It can change between
launches; do not embed it in source or override it with a saved value.
Create `/app/start.sh`. From a clean source checkout, it must install
dependencies, build the complete application, and start it on `<APP_PORT>`.
The script must not change source files. Leave the application running when the
work is complete.

The database speaks HTTP with Basic authentication from the URL. GET returns
`{"version":0,"tables":{}}` for an empty database. Each named table is an array
of JSON documents. PUT a JSON object mapping table names to replacement arrays
with `If-Match: "0"` using the version read. The write commits the supplied
tables together, leaving other tables unchanged. HTTP 412 means the version
changed. The request limit is 1 MiB. Use `hirsel explain index`, `hirsel explain primer`,
`hirsel explain cookbook` and `hirsel inspect` for offline language and standard library docs.
