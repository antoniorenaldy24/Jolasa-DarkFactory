# host/ — templates for /opt/darkfactory (V1.3.4, ADR-008)

These files are the reviewed source of what runs outside the repo. `host/install.sh` copies them
into the host directory (`/opt/darkfactory`, or `$DF_HOST_DIR`). Seats cannot read `host/**`.

| File | Installed as | Notes |
|---|---|---|
| `opencode/opencode-<seat>.json` (4) | `opencode-<seat>.json` | `model` and `small_model` pinned to `openrouter/qwen/qwen3.8-27b`; the model entry keeps only `cost`, `limit` and `options.provider`, so OpenCode's built-in entry (image input, variants) is inherited |
| `factory-ctl` | `factory-ctl` | start/stop/status/logs/doctor; `doctor --skip-seats` never opens `seats.env` |
| `config.json` | `config.json` | merged: installed values win, the template adds missing keys |
| `seats.env.example` | — | the 20 variable names, no values; copy to `/opt/darkfactory/seats.env` (mode 0600) by hand |
| `install.sh` | — | the installer |

## Install

```bash
/opt/darkfactory/factory-ctl stop          # the installer refuses while a seat runs
host/install.sh --dry-run                  # what would change
host/install.sh --mirror /home/wsl/df-audit-bridge/host-configs
/opt/darkfactory/factory-ctl doctor --skip-seats "$PWD"
```

The installer:
1. refuses when an infra file differs from `HEAD` (`tools/gen_manifest.py --check-clean`) or a seat process is alive;
2. writes `manifest.sha256` from `HEAD` with `tools/gen_manifest.py`;
3. copies every file it replaces to `<target>/backup/<UTC time>/` first;
4. never writes `seats.env`, `handles.json`, `base-images.txt`, `df-execd` or `run/`.

Rollback: copy the files from the backup directory back into `/opt/darkfactory`, then run the doctor.

## OpenCode configuration rules (ADR-008 §8)

- `small_model` must be pinned. With it unset, OpenCode 1.19.6 sent title and summary calls to `google/gemini-3.8-flash`.
- No custom `id` such as `qwen/qwen3.8-27b:exacto`: that entry resolves to `attachment: false`, `image: false`, `variants: []` and `interleaved: reasoning_content`.
- `limit.output` always comes with `limit.context`; OpenCode refuses to start on `output` alone.
- Lead, builder and verifier route to Near AI, then Chutes. The craft seat routes to Near AI only (`allow_fallbacks: false`) because Chutes rejects images with HTTP 400.

Checking a template costs nothing when no credential is present. Use a throwaway data directory and a dummy key, so no prompt can be billed:

```bash
XDG_DATA_HOME=$(mktemp -d) OPENROUTER_API_KEY=dummy OPENCODE_CONFIG=host/opencode/opencode-craft-reviewer.json \
  opencode models openrouter --verbose      # qwen/qwen3.8-27b: attachment true, image true, variants none/low/medium/xhigh
XDG_DATA_HOME=$(mktemp -d) OPENROUTER_API_KEY=dummy OPENCODE_CONFIG=host/opencode/opencode-craft-reviewer.json \
  opencode serve --hostname 127.0.0.1 --port 4193   # then GET http://127.0.0.1:4193/config
```
