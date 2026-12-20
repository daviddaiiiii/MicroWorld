#!/bin/bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$root/virtual-viewer"
if [[ ! -f node_modules/openseadragon/build/openseadragon/openseadragon.min.js ]] || \
   ! cmp -s package-lock.json node_modules/.microworld-npm-lock; then
    npm ci --ignore-scripts --no-audit --no-fund
    cp package-lock.json node_modules/.microworld-npm-lock
fi
