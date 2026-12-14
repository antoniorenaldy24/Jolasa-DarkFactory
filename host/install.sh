#!/usr/bin/env bash
# V1.3.4: install the repo's host templates into the host directory (default /opt/darkfactory).
#
# usage: host/install.sh [--profile NAME] [--target DIR] [--mirror DIR] [--force] [--dry-run]
#   --profile  profile under host/opencode/profiles/ (default: host/opencode/ACTIVE)
#   --target   install root (default: $DF_HOST_DIR or /opt/darkfactory)
#   --mirror   afterwards copy the installed non-secret files to DIR (e.g. an audit copy)
#   --force    install even while a seat process is alive (default: refuse)
#   --dry-run  report what would change; write nothing
#
# Writes only: factory-ctl, profile.json, opencode-<seat>.json x4, config.json (merged: installed
# values win, the template adds missing keys) and manifest.sha256 (tools/gen_manifest.py --rev HEAD,
# after --check-clean). Every replaced file is first copied to <target>/backup/<UTC time>/.
# Never touches seats.env, handles.json, base-images.txt, df-execd or run/.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/.." && pwd)"
PY="${DF_PYTHON:-python3}"
TARGET="${DF_HOST_DIR:-/opt/darkfactory}"
PROFILE=""
MIRROR=""
FORCE=0
DRY=0
SYNC_CONFIG=0
SEATS=(lead-architect core-builder gate-verifier craft-reviewer)
PROTECTED=(seats.env handles.json base-images.txt df-execd run)

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile) PROFILE="$2"; shift ;;
    --target) TARGET="$2"; shift ;;
    --mirror) MIRROR="$2"; shift ;;
    --force) FORCE=1 ;;
    --dry-run) DRY=1 ;;
    --sync-config) SYNC_CONFIG=1 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "install.sh: unknown argument $1" >&2; exit 2 ;;
  esac
  shift
done

if [[ -z "$PROFILE" ]]; then
  [[ -f "${HERE}/opencode/ACTIVE" ]] || { echo "INSTALL_FAIL: host/opencode/ACTIVE missing (pass --profile NAME)" >&2; exit 1; }
  PROFILE="$(tr -d '[:space:]' < "${HERE}/opencode/ACTIVE")"
fi
PDIR="${HERE}/opencode/profiles/${PROFILE}"
[[ -d "$PDIR" ]] || { echo "INSTALL_FAIL: unknown profile '${PROFILE}' (${PDIR} missing)" >&2; exit 1; }

[[ -d "$TARGET" && -w "$TARGET" ]] || { echo "INSTALL_FAIL: ${TARGET} is not a writable directory" >&2; exit 1; }

# 1. the manifest must describe committed files only
if ! PYTHONDONTWRITEBYTECODE=1 "$PY" "${REPO}/tools/gen_manifest.py" --repo "$REPO" --check-clean; then
  echo "INSTALL_FAIL: infra files in ${REPO} differ from HEAD; commit or restore them first" >&2
  exit 1
fi

# 2. never swap configs under running seats
alive=()
for pf in "${TARGET}"/run/*.pid; do
  [[ -f "$pf" ]] || continue
  pid="$(cat "$pf" 2>/dev/null || true)"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then alive+=("$(basename "$pf" .pid)"); fi
done
if [[ "${#alive[@]}" -gt 0 && "$FORCE" -ne 1 ]]; then
  echo "INSTALL_FAIL: seat processes are running (${alive[*]}); run factory-ctl stop first or pass --force" >&2
  exit 1
fi

# 2b. validate target profile and verify committed mandates match it
if ! PYTHONDONTWRITEBYTECODE=1 "$PY" "${REPO}/tools/profile_lib.py" --host-root "$HERE" --validate-profile "$PROFILE" >&2; then
  echo "INSTALL_FAIL: profile '${PROFILE}' failed validation" >&2
  exit 1
fi
if ! PYTHONDONTWRITEBYTECODE=1 "$PY" "${REPO}/tools/profile_lib.py" --profile-dir "$PDIR" --mandate-headers "$REPO" >&2; then
  echo "INSTALL_FAIL: mandates/*.md headers do not match profile '${PROFILE}'; run tools/profile_switch.py ${PROFILE} and commit first" >&2
  exit 1
fi

# 3. stage every file to install
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp "${HERE}/factory-ctl" "${STAGE}/factory-ctl"
cp "${HERE}/seat-launch" "${STAGE}/seat-launch"
cp "${PDIR}/profile.json" "${STAGE}/profile.json"
for seat in "${SEATS[@]}"; do
  cp "${PDIR}/opencode-${seat}.json" "${STAGE}/opencode-${seat}.json"
done
PYTHONDONTWRITEBYTECODE=1 "$PY" - "${REPO}" "${HERE}/config.json" "${TARGET}/config.json" "${STAGE}/config.json" "${SYNC_CONFIG}" <<'PY'
import json, os, sys
repo_dir, template_path, installed_path, out_path, sync_flag = sys.argv[1:6]
sys.path.insert(0, os.path.join(repo_dir, "tools"))
from profile_lib import CONFIG_LOCAL_KEYS
sync = sync_flag == "1"
template = json.load(open(template_path, encoding="utf-8"))
installed = json.load(open(installed_path, encoding="utf-8")) if os.path.isfile(installed_path) else {}
merged = dict(installed)
for key, value in template.items():
    if key not in merged:
        merged[key] = value
        print(f"CONFIG_ADD {key}")
    elif merged[key] != value:
        if sync and key not in CONFIG_LOCAL_KEYS:
            merged[key] = value
            print(f"CONFIG_SYNC {key}")
        else:
            print(f"CONFIG_KEEP {key} (installed value differs from the template)")
with open(out_path, "w", encoding="utf-8", newline="\n") as f:
    json.dump(merged, f, indent=2)
    f.write("\n")
PY
PYTHONDONTWRITEBYTECODE=1 "$PY" "${REPO}/tools/gen_manifest.py" --repo "$REPO" --rev HEAD --out "${STAGE}/manifest.sha256"

FILES=(factory-ctl seat-launch profile.json config.json manifest.sha256)
for seat in "${SEATS[@]}"; do FILES+=("opencode-${seat}.json"); done
for name in "${FILES[@]}"; do
  for p in "${PROTECTED[@]}"; do
    [[ "$name" != "$p" ]] || { echo "INSTALL_FAIL: refusing to write protected ${p}" >&2; exit 3; }
  done
done

# 4. back up what changes, then replace atomically
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="${TARGET}/backup/${STAMP}"
changed=()
for name in "${FILES[@]}"; do
  if [[ -f "${TARGET}/${name}" ]] && cmp -s "${STAGE}/${name}" "${TARGET}/${name}"; then
    echo "UNCHANGED ${name}"
  else
    changed+=("$name")
    echo "$([[ "$DRY" -eq 1 ]] && echo WOULD_INSTALL || echo INSTALL) ${name} $(sha256sum "${STAGE}/${name}" | cut -c1-12)"
  fi
done
if [[ "$DRY" -eq 1 ]]; then
  echo "DRY_RUN: ${#changed[@]} file(s) would change in ${TARGET}"
  exit 0
fi
if [[ "${#changed[@]}" -gt 0 ]]; then
  mkdir -p "$BACKUP"
  for name in "${changed[@]}"; do
    if [[ -f "${TARGET}/${name}" ]]; then cp -p "${TARGET}/${name}" "${BACKUP}/${name}"; fi
  done
  for name in "${changed[@]}"; do
    mode=0644
    if [[ "$name" == "factory-ctl" || "$name" == "seat-launch" ]]; then mode=0755; fi
    install -m "$mode" "${STAGE}/${name}" "${TARGET}/.${name}.new"
    mv -f "${TARGET}/.${name}.new" "${TARGET}/${name}"
  done
  echo "BACKUP ${BACKUP}"
fi

# 5. optional audit mirror (non-secret files only)
if [[ -n "$MIRROR" ]]; then
  mkdir -p "$MIRROR"
  for name in "${FILES[@]}"; do
    cp -p "${TARGET}/${name}" "${MIRROR}/${name}"
  done
  echo "MIRRORED ${#FILES[@]} file(s) to ${MIRROR}"
fi
echo "INSTALL_OK target=${TARGET} changed=${#changed[@]} rev=$(git -C "$REPO" rev-parse --short HEAD)"
echo "next: factory-ctl fresh-run ${REPO} --room <uuid>; then factory-ctl start ${REPO}"
