#!/bin/bash
# Portable wrapper: resolves its own directory then delegates to launch_proxy_test.sh
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec "$DIR/launch_proxy_test.sh"