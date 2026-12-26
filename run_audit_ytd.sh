#!/bin/bash
# Wrapper: ambil kredensial e-Pengendalian Ver 2.0 dari macOS Keychain,
# lalu jalankan audit_ytd.py (read-only, GET saja).
set -euo pipefail
cd "$(dirname "$0")"

EPENGENDALIAN_USER="admin_inspektorat"
EPENGENDALIAN_PASS="$(security find-generic-password -s "epengendalian-v2" -a "$EPENGENDALIAN_USER" -w)"
export EPENGENDALIAN_USER EPENGENDALIAN_PASS

exec python3 audit_ytd.py "$@"
