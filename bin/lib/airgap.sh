#!/usr/bin/env bash
set -euo pipefail

DF_BASE_IMAGES_FILE="${DF_BASE_IMAGES_FILE:-/opt/darkfactory/base-images.txt}"
DF_EXECD_PATH="${DF_EXECD_PATH:-/opt/darkfactory/df-execd}"
DF_PROBE_IMAGE="${DF_PROBE_IMAGE:-python:3.12-alpine}"

df_sweep_run() {
  local run_id="$1"
  local cids nets
  cids=$(docker ps -aq --filter "label=darkfactory.run=${run_id}" 2>/dev/null || true)
  if [ -n "$cids" ]; then
    docker rm -f $cids >/dev/null 2>&1 || true
  fi
  nets=$(docker network ls -q --filter "label=darkfactory.run=${run_id}" 2>/dev/null || true)
  if [ -n "$nets" ]; then
    docker network rm $nets >/dev/null 2>&1 || true
  fi
}

df_check_dockerfile_allowlist() {
  local dockerfile="$1"
  local allowfile="${2:-$DF_BASE_IMAGES_FILE}"
  python3 - "$dockerfile" "$allowfile" <<'PY'
import re, sys

df_path, allow_path = sys.argv[1], sys.argv[2]
allow = {l.strip() for l in open(allow_path, encoding="utf-8") if l.strip() and not l.strip().startswith("#")}
aliases = set()
from_rx = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+[Aa][Ss]\s+(\S+))?", re.IGNORECASE)
count = 0
errs = []

for lineno, line in enumerate(open(df_path, encoding="utf-8"), 1):
    m = from_rx.match(line)
    if not m:
        continue
    count += 1
    img, alias = m.group(1), m.group(2)
    if img not in allow and img not in aliases:
        errs.append(f"Dockerfile:{lineno}: base image {img!r} is not in {allow_path}")
    if alias:
        aliases.add(alias)

if count == 0:
    errs.append("Dockerfile has no FROM instruction")
if errs:
    print("\n".join(errs), file=sys.stderr)
    sys.exit(1)
PY
}

df_dockerfile_has_target() {
  local dockerfile="$1"
  local target="$2"
  grep -iEq "^[[:space:]]*FROM[[:space:]].*[[:space:]]AS[[:space:]]+${target}([[:space:]]|$)" "$dockerfile"
}

df_offline_build() {
  local ctx="$1"
  local tag="$2"
  local target="${3:-}"
  local extra=()
  if [ -n "$target" ]; then
    extra+=(--target "$target")
  fi
  if [[ "${DF_ALLOW_BUILD_NET:-0}" == "1" ]]; then
    docker build --no-cache --pull=false "${extra[@]}" -t "$tag" "$ctx"
  else
    docker build --no-cache --network none --pull=false "${extra[@]}" -t "$tag" "$ctx"
  fi
}

df_offline_build_cached() {
  local ctx="$1"
  local tag="$2"
  local target="${3:-}"
  local extra=()
  if [ -n "$target" ]; then
    extra+=(--target "$target")
  fi
  if [[ "${DF_ALLOW_BUILD_NET:-0}" == "1" ]]; then
    docker build --pull=false "${extra[@]}" -t "$tag" "$ctx"
  else
    docker build --network none --pull=false "${extra[@]}" -t "$tag" "$ctx"
  fi
}

df_resolve_user_args() {
  local image="$1"
  local u
  u=$(docker image inspect --format '{{.Config.User}}' "$image" 2>/dev/null || true)
  u=$(echo "$u" | tr -d '[:space:]')
  if [ -z "$u" ] || [ "$u" = "root" ] || [ "$u" = "0" ] || [ "$u" = "0:0" ]; then
    echo "65532:65532"
  else
    echo "$u"
  fi
}

df_extract_cli_target_json() {
  local image="$1"
  docker image inspect "$image" | python3 -c '
import json, sys
data = json.load(sys.stdin)[0]["Config"]
ep = data.get("Entrypoint") or []
cmd = data.get("Cmd") or []
argv = list(ep) + list(cmd)
if not argv:
    sys.exit(1)
print(json.dumps(argv))
'
}

df_phase_a_probe() {
  local image="$1"
  local iface="$2"
  local health="$3"
  local run_id="$4"
  local timeout_s="${5:-25}"
  local run_user
  run_user=$(df_resolve_user_args "$image")

  if [ "$iface" = "cli" ]; then
    local target_json
    target_json=$(df_extract_cli_target_json "$image") || {
      echo "PHASE_A_FAIL: CLI image has no Entrypoint/Cmd" >&2
      return 1
    }
    local health_args=()
    read -r -a health_args <<< "$health"
    local rc=0
    docker run --rm \
      --label "darkfactory.run=${run_id}" \
      --network none \
      --cpus 2 \
      --memory 2g \
      --user "$run_user" \
      -v "${DF_EXECD_PATH}:/df-execd:ro" \
      --entrypoint /df-execd \
      -e "DF_CLI_TARGET=${target_json}" \
      "$image" --health "${health_args[@]}" || rc=$?
    if [ "$rc" -ne 0 ]; then
      echo "PHASE_A_FAIL: cli health exited ${rc}" >&2
      return 1
    fi
    echo "PHASE_A_OK: cli (${health})"
    return 0
  fi

  if [ "$iface" != "http" ]; then
    echo "PHASE_A_FAIL: unsupported INTERFACE=${iface}" >&2
    return 1
  fi

  local cname="df-pa-${run_id}"
  docker rm -f "$cname" >/dev/null 2>&1 || true
  docker run -d \
    --name "$cname" \
    --label "darkfactory.run=${run_id}" \
    --network none \
    --cpus 2 \
    --memory 2g \
    --user "$run_user" \
    -e PORT=8080 \
    "$image" >/dev/null

  local rc=0
  docker run --rm \
    --label "darkfactory.run=${run_id}" \
    --network "container:${cname}" \
    -e "PROBE_HEALTH=${health}" \
    -e "PROBE_TIMEOUT=${timeout_s}" \
    "$DF_PROBE_IMAGE" python3 - <<'PY' || rc=$?
import http.client, os, socket, sys, time

health = os.environ["PROBE_HEALTH"].strip()
deadline = time.time() + float(os.environ.get("PROBE_TIMEOUT", "25"))
last_err = "timeout"

while time.time() < deadline:
    try:
        if health == "tcp":
            s = socket.create_connection(("127.0.0.1", 8080), timeout=1.0)
            s.close()
            print("PHASE_A_OK: tcp 127.0.0.1:8080")
            sys.exit(0)
        path = health if health.startswith("/") else "/" + health
        conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=2.0)
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        conn.close()
        if 200 <= resp.status < 400:
            print(f"PHASE_A_OK: http {path} -> {resp.status}")
            sys.exit(0)
        last_err = f"http status {resp.status}"
    except Exception as exc:
        last_err = str(exc)
    time.sleep(0.25)

print(f"PHASE_A_FAIL: {last_err}", file=sys.stderr)
sys.exit(1)
PY

  if [ "$rc" -ne 0 ]; then
    echo "--- candidate logs ---" >&2
    docker logs "$cname" 2>&1 | tail -n 40 >&2 || true
    docker rm -f "$cname" >/dev/null 2>&1 || true
    return 1
  fi

  docker rm -f "$cname" >/dev/null 2>&1 || true
  return 0
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  cmd="${1:-}"
  shift || true
  case "$cmd" in
    allowlist) df_check_dockerfile_allowlist "$@" ;;
    has-target) df_dockerfile_has_target "$@" ;;
    build) df_offline_build "$@" ;;
    build-cached) df_offline_build_cached "$@" ;;
    phase-a) df_phase_a_probe "$@" ;;
    sweep) df_sweep_run "$@" ;;
    *) echo "usage: airgap.sh <allowlist|has-target|build|build-cached|phase-a|sweep> ..." >&2; exit 2 ;;
  esac
fi
