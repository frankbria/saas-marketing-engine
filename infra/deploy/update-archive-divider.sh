#!/usr/bin/env bash
# Live sites keep their generated CSS across releases. Split the old rule in
# place while the worker is stopped, preserving the site's original theme.
set -euo pipefail
old='^\.archive li { padding: 1\.35rem 0; border-bottom: 1px solid var(--rule); }$'
for product in "$1"/*; do
    css="$product/site/site.css"
    [[ ! -L "$product" && ! -L "$product/site" && ! -L "$css" && -f "$css" ]] || continue
    if grep -q "$old" "$css"; then
        sed -i "/$old/s/; border-bottom:/; }\\n.archive li:not(:last-child) { border-bottom:/" "$css"
    fi
done
