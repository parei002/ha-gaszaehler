#!/usr/bin/env bash
# Replaces the placeholder GITHUB_USER with your GitHub user name.
# Usage: scripts/set_github_user.sh mein-github-name
set -euo pipefail
user="${1:?Usage: $0 <github-user>}"
cd "$(dirname "$0")/.."
sed -i "s/GITHUB_USER/${user}/g" custom_components/gaszaehler/manifest.json README.md LICENSE
grep -n "${user}" custom_components/gaszaehler/manifest.json
