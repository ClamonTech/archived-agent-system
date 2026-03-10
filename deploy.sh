#!/usr/bin/env bash
set -euo pipefail

# Deploy agent-system on a fresh Ubuntu machine.
# Usage: ./deploy.sh              # install + setup cron from config.yaml
#        ./deploy.sh --no-cron    # install only, skip cron setup

INSTALL_DIR="/opt/agent-system"
SKIP_CRON="${1:-}"

# Minimum required versions
MIN_GIT_MAJOR=2; MIN_GIT_MINOR=39
MIN_GH_MAJOR=2;  MIN_GH_MINOR=40
MIN_CLAUDE_MAJOR=1; MIN_CLAUDE_MINOR=0

# ── Version helpers ───────────────────────────────────────────────────────────

version_ge() {
    # Returns 0 if "$1.$2" >= "$3.$4"
    local actual_major=$1 actual_minor=$2 req_major=$3 req_minor=$4
    if [ "$actual_major" -gt "$req_major" ]; then return 0; fi
    if [ "$actual_major" -eq "$req_major" ] && [ "$actual_minor" -ge "$req_minor" ]; then return 0; fi
    return 1
}

check_tool_version() {
    local tool=$1 actual_ver=$2 req_major=$3 req_minor=$4
    local actual_major actual_minor
    actual_major=$(echo "$actual_ver" | cut -d. -f1)
    actual_minor=$(echo "$actual_ver" | cut -d. -f2)
    if ! version_ge "$actual_major" "$actual_minor" "$req_major" "$req_minor"; then
        echo "  ✗ $tool version $actual_ver is below minimum ${req_major}.${req_minor}" >&2
        echo "    Please upgrade $tool and re-run deploy.sh." >&2
        exit 1
    fi
}

echo "=== Agent System Deployment ==="

# ── System dependencies ──────────────────────────────────────────────────────

echo "[1/7] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq git curl python3 python3-pip nodejs npm > /dev/null

# ── GitHub CLI ───────────────────────────────────────────────────────────────

if ! command -v gh &> /dev/null; then
    echo "[2/7] Installing GitHub CLI..."
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | sudo dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg 2>/dev/null
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null
    sudo apt-get update -qq
    sudo apt-get install -y -qq gh > /dev/null
else
    echo "[2/7] GitHub CLI already installed."
fi

# ── Claude Code CLI ──────────────────────────────────────────────────────────

if ! command -v claude &> /dev/null; then
    echo "[3/7] Installing Claude Code CLI..."
    sudo npm install -g @anthropic-ai/claude-code > /dev/null 2>&1
else
    echo "[3/7] Claude Code CLI already installed."
fi

# ── Minimum version checks ───────────────────────────────────────────────────

echo "[3b/7] Checking minimum tool versions..."

git_ver=$(git --version | grep -oE '[0-9]+\.[0-9]+' | head -1)
check_tool_version "git" "$git_ver" "$MIN_GIT_MAJOR" "$MIN_GIT_MINOR"
echo "  ✓ git ${git_ver}"

gh_ver=$(gh --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1)
check_tool_version "gh" "$gh_ver" "$MIN_GH_MAJOR" "$MIN_GH_MINOR"
echo "  ✓ gh ${gh_ver}"

claude_ver=$(claude --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1 || true)
if [ -n "$claude_ver" ]; then
    check_tool_version "claude" "$claude_ver" "$MIN_CLAUDE_MAJOR" "$MIN_CLAUDE_MINOR"
    echo "  ✓ claude ${claude_ver}"
else
    echo "  ⚠ claude version could not be determined; skipping version check"
fi

# ── Clone repo ───────────────────────────────────────────────────────────────

if [ -d "$INSTALL_DIR" ]; then
    echo "[4/7] Updating existing installation..."
    cd "$INSTALL_DIR"
    git pull origin main
else
    echo "[4/7] Cloning agent-system..."
    sudo git clone https://github.com/ClamonTech/agent-system.git "$INSTALL_DIR"
    sudo chown -R "$USER:$USER" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"
mkdir -p logs

# ── Python dependencies ──────────────────────────────────────────────────────

echo "[5/7] Installing Python dependencies..."
pip3 install -q -r requirements.txt

# ── Authentication ───────────────────────────────────────────────────────────

echo "[6/7] Checking authentication..."

if ! gh auth status &> /dev/null; then
    echo "  ⚠ GitHub CLI needs auth. Run: gh auth login"
fi

if ! claude --version &> /dev/null 2>&1; then
    echo "  ⚠ Claude Code needs auth. Run: claude login"
fi

# ── Cron jobs from config ────────────────────────────────────────────────────

if [ "$SKIP_CRON" = "--no-cron" ]; then
    echo "[7/7] Skipping cron setup (--no-cron)."
else
    echo "[7/7] Installing cron jobs from config.yaml..."
    python3 run.py --setup
fi

# ── Done ─────────────────────────────────────────────────────────────────────

echo ""
echo "=== Deployment complete ==="
echo "  Installed at: ${INSTALL_DIR}"
echo ""
echo "Next steps:"
echo "  1. Edit config.yaml to add your repos"
echo "  2. Set env vars: export AGENT_GIT_NAME='YourName' AGENT_GIT_EMAIL='you@example.com'"
echo "  3. gh auth login"
echo "  4. claude login"
echo "  5. python3 run.py --setup          # install cron jobs"
echo "  6. python3 run.py owner/repo --dry-run  # test"
echo ""
echo "Logs:     tail -f ${INSTALL_DIR}/logs/cron.log"
echo "Versions: git -C ${INSTALL_DIR} tag -l"
