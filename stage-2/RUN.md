INTERFACE: http
HEALTH: /health

Build and start the service from this directory:

```sh
docker build -t exposure-stage-2 .
docker run --rm -p 8080:8080 -e PORT=8080 -v exposure-data:/data exposure-stage-2
```

The process listens on `0.0.0.0:$PORT` and stores its SQLite database in `/data`.
`GET /health` returns `{"status":"ok"}` when the HTTP server is ready. The runtime
uses only the Python standard library and makes no outbound network requests.

Ordinary request bodies are capped at 1 MiB. `POST /_test/reset` and
`POST /_test/import` have a separate 64 MiB allowance for resets and transfer
snapshots at the documented fleet and 180-day data volume. A larger declared or
read body is rejected with `422 validation_failed` before unbounded allocation.

## Deterministic planning benchmark

From the repository root, run `bin/run bench -- bin/bench 2`. The benchmark plays identical
seeded multi-day ecosystem workloads against the HTTP service and the starting policy, carries
out every daily plan, and writes negated total quarter loss to `OUT/score.json` (higher is
better). The independent starting-policy replay ranks exposures by same-day weight, tries the
oldest eligible closing release first, counts shared ecosystem slots, excludes frozen
deployments and yanked releases, skips an exposure that cannot fit and continues, and emits
the release's original version text.
