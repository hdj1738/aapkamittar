#!/usr/bin/env bash
# Tests for tools/provision_macos.sh:
#   - bash syntax is clean
#   - --dry-run exits 0 and changes nothing (no users, no socket dir, no [done] lines)
#   - the plan mentions all eight users, the group, the socket dir and launchd
#   - the plist template renders to a valid plist with no placeholders left
#   - flag validation errors out cleanly
#   - two dry-runs produce identical output (stable, idempotent plan)
set -euo pipefail

SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/provision_macos.sh"
fail() { echo "[FAIL] $*"; exit 1; }

# (a) bash -n
bash -n "$SCRIPT" || fail "bash -n check"
echo "[PASS] bash -n check"

# (b) --dry-run exits 0
"$SCRIPT" --dry-run > /dev/null || fail "--dry-run exit code non-zero"
echo "[PASS] --dry-run exit code"

OUTPUT1="$("$SCRIPT" --dry-run)"
OUTPUT2="$("$SCRIPT" --dry-run)"

# (c) the plan mentions everything a reviewer must see
for name in mcp_orchestrator mcp_pm mcp_sa mcp_tp mcp_fe mcp_be mcp_qa mcp_ca; do
	echo "$OUTPUT1" | grep -q "$name" || fail "missing user in plan: $name"
done
echo "[PASS] all eight users present"
echo "$OUTPUT1" | grep -q "mcp_agents" || fail "missing group in plan"
echo "[PASS] group present"
echo "$OUTPUT1" | grep -q "/var/run/mcp_governance" || fail "missing socket dir in plan"
echo "[PASS] socket dir present"
echo "$OUTPUT1" | grep -q "launchd" || fail "missing launchd in plan"
echo "[PASS] launchd present"

# (c2) dry-run output is plan-only: no [done] lines, nothing but [plan]/[skip]/summary
if echo "$OUTPUT1" | grep -q "\[done\]"; then
	fail "dry-run printed [done] lines (dry-run must claim nothing was done)"
fi
echo "[PASS] dry-run prints no [done] lines"

# (d) no side effects
id -u mcp_orchestrator > /dev/null 2>&1 && fail "user mcp_orchestrator exists; this test assumes an unprovisioned machine"
echo "[PASS] no users created"
[[ -d /var/run/mcp_governance ]] && fail "socket dir exists; this test assumes an unprovisioned machine"
echo "[PASS] socket dir not created"

# (e) the rendered plist is valid and fully substituted
EXPANDED="$(sed \
	-e "s|{{PYTHON}}|python3|g" \
	-e "s|{{KIT_DIR}}|/tmp/kit|g" \
	-e "s|{{SOCKET_DIR}}|/var/run/mcp_governance|g" \
	-e "s|{{GROUP}}|mcp_agents|g" \
	"$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/launchd/mcp_governance.launchd.plist.template")"
echo "$EXPANDED" | grep -q "{{" && fail "placeholders left in rendered plist"
echo "[PASS] no placeholders left in rendered plist"
TMP_PLIST="$(mktemp -t mcp_governance).plist"
printf '%s\n' "$EXPANDED" > "$TMP_PLIST"
if command -v plutil > /dev/null 2>&1; then
	plutil -lint "$TMP_PLIST" > /dev/null || { rm -f "$TMP_PLIST"; fail "rendered plist failed plutil -lint"; }
elif command -v python3 > /dev/null 2>&1; then
	python3 -c 'import plistlib,sys; plistlib.load(open(sys.argv[1],"rb"))' "$TMP_PLIST" || { rm -f "$TMP_PLIST"; fail "rendered plist failed plistlib load"; }
fi
rm -f "$TMP_PLIST"
echo "[PASS] rendered plist is valid"

# (f) flag validation
if "$SCRIPT" --socket-dir > /dev/null 2>&1; then
	fail "--socket-dir without a value should exit non-zero"
else
	rc=$?
	[[ $rc -eq 2 ]] || fail "--socket-dir without a value should exit 2 (got $rc)"
fi
echo "[PASS] --socket-dir requires a value (exit 2)"

# (g) two dry-runs are identical
[[ "$OUTPUT1" = "$OUTPUT2" ]] || fail "two dry-runs differ"
echo "[PASS] two dry-runs identical"

echo "All tests passed"