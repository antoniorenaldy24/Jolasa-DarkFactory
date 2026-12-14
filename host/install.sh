#!/usr/bin/env bash
# V1.3.4: install the repo's host templates into the host directory (default /opt/darkfactory).
#
# usage: host/install.sh [--profile NAME] [--target DIR] [--mirror DIR] [--force] [--dry-run] [--sync-config] [--harden]
#   --profile      profile under host/opencode/profiles/ (default: host/opencode/ACTIVE)
#   --target       install root (default: $DF_HOST_DIR or /opt/darkfactory)
#   --mirror       afterwards copy the installed non-secret files to DIR (e.g. an audit copy)
#   --force        install even while a seat process is alive (default: refuse)
#   --dry-run      report what would change; write nothing
#   --sync-config  sync non-local keys from host/config.json template
#   --harden       root-own host files & set target dir root:<seat-group> 1775 (requires sudo;
#                  after hardening, future install.sh runs must also use sudo ... --harden)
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
HARDEN=0
SEAT_GROUP=""
SEATS=(lead-architect core-builder gate-verifier craft-reviewer)
HARDEN_ROOT_0644=(config.json manifest.sha256 profile.json handles.json base-images.txt opencode-lead-architect.json opencode-core-builder.json opencode-gate-verifier.json opencode-craft-reviewer.json)
HARDEN_ROOT_0755=(factory-ctl seat-launch df-execd)
PROTECTED=(seats.env handles.json base-images.txt df-execd run)

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile) PROFILE="$2"; shift ;;
    --target) TARGET="$2"; shift ;;
    --mirror) MIRROR="$2"; shift ;;
    --force) FORCE=1 ;;
    --dry-run) DRY=1 ;;
    --sync-config) SYNC_CONFIG=1 ;;
    --harden) HARDEN=1 ;;
    --seat-group) SEAT_GROUP="$2"; shift ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "install.sh: unknown argument $1" >&2; exit 2 ;;
  esac
  shift
done

if [[ "$HARDEN" -eq 1 && "$DRY" -ne 1 && "$(id -u)" -ne 0 ]]; then
  echo "INSTALL_FAIL: --harden requires root (re-run with sudo; after hardening, subsequent install.sh runs also require sudo ... --harden)" >&2
  exit 2
fi

if [[ -z "$PROFILE" ]]; then
  [[ -f "${HERE}/opencode/ACTIVE" ]] || { echo "INSTALL_FAIL: host/opencode/ACTIVE missing (pass --profile NAME)" >&2; exit 1; }
  PROFILE="$(tr -d '[:space:]' < "${HERE}/opencode/ACTIVE")"
fi
PDIR="${HERE}/opencode/profiles/${PROFILE}"
[[ -d "$PDIR" ]] || { echo "INSTALL_FAIL: unknown profile '${PROFILE}' (${PDIR} missing)" >&2; exit 1; }

if [[ "$DRY" -eq 1 ]]; then
  [[ -d "$TARGET" ]] || { echo "INSTALL_FAIL: ${TARGET} is not a directory" >&2; exit 1; }
else
  [[ -d "$TARGET" && -w "$TARGET" ]] || { echo "INSTALL_FAIL: ${TARGET} is not a writable directory" >&2; exit 1; }
fi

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
_resolve_seat_group() {
  if [[ -n "$SEAT_GROUP" ]]; then
    echo "$SEAT_GROUP"
  elif [[ -n "${SUDO_USER:-}" ]]; then
    id -gn "$SUDO_USER" 2>/dev/null || id -g
  elif [[ -d "$TARGET" ]]; then
    stat -c '%G' "$TARGET" 2>/dev/null || id -gn
  else
    id -gn
  fi
}
_resolve_seat_gid() {
  if [[ -n "$SEAT_GROUP" ]]; then
    getent group "$SEAT_GROUP" | cut -d: -f3 || id -g
  elif [[ -n "${SUDO_USER:-}" ]]; then
    id -g "$SUDO_USER" 2>/dev/null || id -g
  elif [[ -d "$TARGET" ]]; then
    stat -c '%g' "$TARGET" 2>/dev/null || id -g
  else
    id -g
  fi
}

if [[ "$DRY" -eq 1 ]]; then
  if [[ "$HARDEN" -eq 1 ]]; then
    sg_name="$(_resolve_seat_group)"
    echo "HARDEN_PLAN dir=. owner=root group=${sg_name} mode=1775"
    for hf in "${HARDEN_ROOT_0644[@]}"; do
      echo "HARDEN_PLAN file=${hf} owner=root group=root mode=0644"
    done
    for hf in "${HARDEN_ROOT_0755[@]}"; do
      echo "HARDEN_PLAN file=${hf} owner=root group=root mode=0755"
    done
    echo "HARDEN_PLAN seat_owned=seats.env mode=0600"
    echo "HARDEN_PLAN seat_owned=run/ mode=0755"
    echo "HARDEN_PLAN seat_owned=backup/ unchanged"
  fi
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

# 4b. optional --harden (root only; idempotent; sticky root:<seat-group> 1775 dir)
if [[ "$HARDEN" -eq 1 ]]; then
  sg_gid="$(_resolve_seat_gid)"
  mkdir -p "$TARGET"
  chown "0:${sg_gid}" "$TARGET"
  chmod 1775 "$TARGET"
  for hf in "${HARDEN_ROOT_0644[@]}"; do
    if [[ -f "${TARGET}/${hf}" ]]; then
      chown 0:0 "${TARGET}/${hf}"
      chmod 0644 "${TARGET}/${hf}"
    fi
  done
  for hf in "${HARDEN_ROOT_0755[@]}"; do
    if [[ -f "${TARGET}/${hf}" ]]; then
      chown 0:0 "${TARGET}/${hf}"
      chmod 0755 "${TARGET}/${hf}"
    fi
  done
  if [[ -f "${TARGET}/seats.env" ]]; then
    chmod 0600 "${TARGET}/seats.env"
  fi
  if [[ -d "${TARGET}/run" ]]; then
    chmod 0755 "${TARGET}/run"
  fi
  echo "HARDEN_OK target=${TARGET} dir_mode=1775 seat_gid=${sg_gid} (future updates require: sudo host/install.sh --harden)"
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
