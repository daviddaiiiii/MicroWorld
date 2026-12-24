#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
exec "$root/script/start_virtual_viewer.sh" --open-browser
