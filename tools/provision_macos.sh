#!/usr/bin/env bash
# macOS provisioning script for MCP Governance.
#
# Usage:
#   ./tools/provision_macos.sh --dry-run        # print the plan, change nothing
#   sudo ./tools/provision_macos.sh             # apply (idempotent: safe to re-run)
#
# Options: --socket-dir DIR (default /var/run/mcp_governance)
#          --gid GID        (default 10000)
#          --kit-dir PATH   (default: repo root, derived from this script's path)
#
# Dry-run output is plan-only: every line is prefixed [plan] and marked
# "would ...". Nothing is created, printed as done, or executed for effect.
set -euo pipefail

# --- Defaults ---
SOCKET_DIR="/var/run/mcp_governance"
GID="10000"
GROUP="mcp_agents"
USERS=( "mcp_orchestrator" "mcp_pm" "mcp_sa" "mcp_tp" "mcp_fe" "mcp_be" "mcp_qa" "mcp_ca" )

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KIT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# --- Argument parsing ---
DRY_RUN=0
need_value() {
	local flag="$1"
	local count="$2"
	if [[ $count -lt 2 ]]; then
		echo "$flag requires a value" >&2
		exit 2
	fi
}
while [[ $# -gt 0 ]]; do
	case "$1" in
		--dry-run)
			DRY_RUN=1
			shift
			;;
		--socket-dir)
			need_value "$1" "$#"
			SOCKET_DIR="$2"
			shift 2
			;;
		--gid)
			need_value "$1" "$#"
			GID="$2"
			shift 2
			;;
		--kit-dir)
			need_value "$1" "$#"
			KIT_DIR="$2"
			shift 2
			;;
		*)
			echo "Unknown option: $1" >&2
			exit 1
			;;
	esac
done

# --- Root guard (dry-run stays unprivileged) ---
if [[ $DRY_RUN -eq 0 && $EUID -ne 0 ]]; then
	echo "This command must be run as root (or with sudo)."
	echo "Use: sudo $0 $*"
	exit 1
fi

# --- Python interpreter for the launchd job ---
if [[ -x "$KIT_DIR/.venv/bin/python" ]]; then
	PYTHON="$KIT_DIR/.venv/bin/python"
else
	PYTHON="$(command -v python3)"
fi

# --- ensure_group: create the shared mcp_agents group ---
ensure_group() {
	if dscl . -read /Groups/"$GROUP" > /dev/null 2>&1; then
		echo "[skip] group $GROUP already exists"
		return
	fi
	if [[ $DRY_RUN -eq 1 ]]; then
		echo "[plan] would create group $GROUP with GID $GID"
	else
		dscl . -create /Groups/"$GROUP"
		dscl . -create /Groups/"$GROUP" PrimaryGroupID "$GID"
		dscl . -create /Groups/"$GROUP" RealName "MCP Agents"
		dscl . -create /Groups/"$GROUP" Password '*'
		echo "[done] group $GROUP created with GID $GID"
	fi
}

# --- ensure_user: create one service user and add it to the group ---
ensure_user() {
	local name="$1"
	if id -u "$name" > /dev/null 2>&1; then
		echo "[skip] user $name already exists"
		return
	fi
	if [[ $DRY_RUN -eq 1 ]]; then
		echo "[plan] would create user $name (shell /usr/bin/false, home /var/empty)"
		echo "[plan] would add user $name to group $GROUP"
	else
		sysadminctl -addUser "$name" -shell /usr/bin/false -home /var/empty
		echo "[done] user $name created"
		dseditgroup -o edit -a "$name" -t user "$GROUP"
		echo "[done] user $name added to group $GROUP"
	fi
}

# --- ensure_dir: create the socket directory with governed permissions ---
ensure_dir() {
	if [[ -d "$SOCKET_DIR" ]]; then
		echo "[skip] socket dir $SOCKET_DIR exists"
	else
		if [[ $DRY_RUN -eq 1 ]]; then
			echo "[plan] would create socket dir $SOCKET_DIR (0750 root:$GROUP)"
		else
			install -d -m 0750 -o root -g "$GROUP" "$SOCKET_DIR"
			echo "[done] socket dir $SOCKET_DIR created (0750 root:$GROUP)"
		fi
	fi
}

# --- ensure_launcher_keys: the daemon exits 1 without them ---
# The launchd job runs daemon.py WITHOUT --key-dir, so as the root user it
# reads ~/.mcp_governance (= /var/root/.mcp_governance). TrustedLauncher
# raises "Keys not found ... Run keygen.py first" and the job exits 1 when
# that directory is empty, so the keys must exist before the service starts.
ROOT_KEY_DIR="/var/root/.mcp_governance"
KEYGEN="$SCRIPT_DIR/../mcp_governance/launcher/keygen.py"

ensure_launcher_keys() {
	if [[ -f "$ROOT_KEY_DIR/launcher.key" && -f "$ROOT_KEY_DIR/launcher.pub" ]]; then
		echo "[skip] launcher keys already present in $ROOT_KEY_DIR"
		return 0
	fi
	if [[ $DRY_RUN -eq 1 ]]; then
		echo "[plan] would generate Ed25519 launcher keys in $ROOT_KEY_DIR (keygen.py)"
		return 0
	fi
	mkdir -p "$ROOT_KEY_DIR"
	chmod 700 "$ROOT_KEY_DIR"
	"$PYTHON" "$KEYGEN" --key-dir "$ROOT_KEY_DIR"
	echo "[done] launcher keys generated in $ROOT_KEY_DIR"
}

# --- install_launchd: render the plist template, validate, install ---
install_launchd() {
	local template="$SCRIPT_DIR/launchd/mcp_governance.launchd.plist.template"
	local target="/Library/LaunchDaemons/mcp_governance.launchd.plist"
	local expanded
	expanded="$(sed \
		-e "s|{{PYTHON}}|$PYTHON|g" \
		-e "s|{{KIT_DIR}}|$KIT_DIR|g" \
		-e "s|{{SOCKET_DIR}}|$SOCKET_DIR|g" \
		-e "s|{{GROUP}}|$GROUP|g" \
		"$template")"

	if [[ $DRY_RUN -eq 1 ]]; then
		echo "[plan] would render $template with PYTHON=$PYTHON, KIT_DIR=$KIT_DIR, SOCKET_DIR=$SOCKET_DIR, GROUP=$GROUP"
		echo "[plan] would validate the launchd plist with plutil -lint"
		echo "[plan] would install launchd plist to $target (backing up any existing file)"
		echo "[plan] would leave bootstrap to: sudo launchctl bootstrap system $target"
	else
		local tmp
		tmp="$(mktemp)"
		printf '%s\n' "$expanded" > "$tmp"
		if ! plutil -lint "$tmp" > /dev/null; then
			rm -f "$tmp"
			echo "[FAIL] rendered plist is not valid XML plist; nothing installed" >&2
			exit 1
		fi
		rm -f "$tmp"
		if [[ -f "$target" ]]; then
			local backup="${target}.backup.$(date +%Y%m%d%H%M%S)"
			mv "$target" "$backup"
			echo "[done] backed up existing plist to $backup"
		fi
		printf '%s\n' "$expanded" > "$target"
		chmod 644 "$target"
		echo "[done] launchd plist installed to $target"
		echo "[next] register and start the service: sudo launchctl bootstrap system $target"
	fi
}

# --- Main execution ---
ensure_group
echo ""

for name in "${USERS[@]}"; do
	ensure_user "$name"
done
echo ""

ensure_dir
echo ""

ensure_launcher_keys
echo ""

install_launchd
echo ""

# --- Summary ---
echo "=== Provisioning Summary ==="
echo "Group:       $GROUP (GID: $GID)"
echo "Socket dir:  $SOCKET_DIR"
echo "Kit dir:     $KIT_DIR"
echo "Python:      $PYTHON"
echo "Users:       ${#USERS[@]} service users"
for name in "${USERS[@]}"; do
	echo "  - $name"
done
if [[ $DRY_RUN -eq 1 ]]; then
	echo "Mode:        DRY-RUN (nothing changed)"
else
	echo "Mode:        APPLIED"
fi
echo "=============="
echo "AUDIT: provisioning script completed (dry-run=$DRY_RUN)"
exit 0