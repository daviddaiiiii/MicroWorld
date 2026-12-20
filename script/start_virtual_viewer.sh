#!/bin/bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
viewer="$root/virtual-viewer"
cd "$viewer"

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
python="${MICROWORLD_VIRTUAL_PYTHON:-python3}"
if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    echo 'The virtual viewer requires Python 3.10 or newer.' >&2
    exit 1
fi
if [[ ! -x .venv/bin/python ]] || \
   ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 10))' || \
   ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
    "$python" -m venv --clear .venv
fi
if ! cmp -s requirements.lock.txt .venv/.microworld-requirements; then
    .venv/bin/python -m pip --disable-pip-version-check install -r requirements.lock.txt
    cp requirements.lock.txt .venv/.microworld-requirements
fi
"$root/script/build_virtual_web.sh"

exec .venv/bin/python app.py serve "$@"
