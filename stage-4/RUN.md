INTERFACE: http
HEALTH: /health

Build and start the service from this directory:

```sh
docker build -t exposure-stage-3 .
docker run --rm -p 8080:8080 -e PORT=8080 -v exposure-data:/data exposure-stage-3
```

The process listens on `0.0.0.0:$PORT` and stores its SQLite database in `/data`.
`GET /health` returns `{"status":"ok"}` when the HTTP server is ready. The runtime
uses only the Python standard library and makes no outbound network requests.

Ordinary request bodies are capped at 1 MiB. `POST /_test/reset` and
`POST /_test/import` have a separate 64 MiB allowance for resets and transfer
snapshots at the documented fleet and 180-day data volume. A larger declared or
read body is rejected with `422 validation_failed` before unbounded allocation.

## Deterministic planning benchmark

From the repository root, run `bin/run bench -- bin/bench 3`. The benchmark plays identical
seeded multi-day dependency workloads (standard, shared-window and staggered-window profiles)
against the HTTP service and the starting policy, carries out every daily plan, and writes
negated total quarter loss to `OUT/score.json` (higher is better). The independent
starting-policy replay ranks exposures by same-day weight, tries the oldest dependency-eligible
closing release first, restarts after each addition, and falls back to the first exposure with
a compatible coordinated closing set, choosing a set with the fewest upgrades. It counts shared
ecosystem slots and excludes frozen deployments and yanked releases. The service compares the
combined post-plan and through-next-window loss of coordinated sets and alternative closing
targets across the shared budget, using a bounded beam to avoid greedy slot crowding. Spare
slots may move packages that are not currently exposed to a nearby latest release outside all
known advisory ranges when every dependency rule allows it, prioritizing critical packages with
active release and advisory histories.
