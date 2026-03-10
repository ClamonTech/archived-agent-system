#!/usr/bin/env bash
set -euo pipefail

# Deploy agent-system on a fresh Ubuntu machine.
# Usage: curl -sSL <raw-url>/deploy.sh | bash -s -- owner/repo
#    or: ./deploy.sh owner/repo

REPO="${1:?Usage: deploy.sh owner/repo}"
INSTALL_DIR="/opt/agent-system"
CRON_INTERVAL="2"  # minutes (file lock prevents overlapping runs)

echo "=== Agent System Deployment ==="

# ── System dependencies ──────────────────────────────────────────────────────

echo "[1/6] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq git curl python3 nodejs npm > /dev/null

# ── GitHub CLI ───────────────────────────────────────────────────────────────

if ! command -v gh &> /dev/null; then
    echo "[2/6] Installing GitHub CLI..."
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | sudo dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg 2>/dev/null
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null
    sudo apt-get update -qq
    sudo apt-get install -y -qq gh > /dev/null
else
    echo "[2/6] GitHub CLI already installed."
fi

# ── Claude Code CLI ──────────────────────────────────────────────────────────

if ! command -v claude &> /dev/null; then
    echo "[3/6] Installing Claude Code CLI..."
    sudo npm install -g @anthropic-ai/claude-code > /dev/null 2>&1
else
    echo "[3/6] Claude Code CLI already installed."
fi

# ── Clone repo ───────────────────────────────────────────────────────────────

if [ -d "$INSTALL_DIR" ]; then
    echo "[4/6] Updating existing installation..."
    cd "$INSTALL_DIR"
    git pull origin main
else
    echo "[4/6] Cloning agent-system..."
    sudo git clone https://github.com/ClamonTech/agent-system.git "$INSTALL_DIR"
    sudo chown -R "$USER:$USER" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"
mkdir -p logs

# ── Authentication ───────────────────────────────────────────────────────────

echo "[5/6] Checking authentication..."

if ! gh auth status &> /dev/null; then
    echo "  GitHub CLI needs authentication. Run:"
    echo "    gh auth login"
    echo ""
fi

if ! claude --version &> /dev/null 2>&1; then
    echo "  Claude Code needs authentication. Run:"
    echo "    claude login"
    echo ""
fi

# ── Cron job ─────────────────────────────────────────────────────────────────

CRON_CMD="*/${CRON_INTERVAL} * * * * cd ${INSTALL_DIR} && /usr/bin/python3 run.py ${REPO} >> logs/cron.log 2>&1"

if crontab -l 2>/dev/null | grep -qF "agent-system"; then
    echo "[6/6] Cron job already exists."
else
    echo "[6/6] Adding cron job (every ${CRON_INTERVAL} min)..."
    (crontab -l 2>/dev/null; echo "$CRON_CMD") | crontab -
fi

# ── Done ─────────────────────────────────────────────────────────────────────

echo ""
echo "=== Deployment complete ==="
echo "  Installed at: ${INSTALL_DIR}"
echo "  Repo target:  ${REPO}"
echo "  Cron:         every ${CRON_INTERVAL} min"
echo ""
echo "Next steps:"
echo "  1. gh auth login        (if not already authenticated)"
echo "  2. claude login          (if not already authenticated)"
echo "  3. python3 run.py ${REPO} --dry-run   (test it)"
echo ""
echo "Logs:  tail -f ${INSTALL_DIR}/logs/cron.log"
echo "Tags:  git -C ${INSTALL_DIR} tag -l"
