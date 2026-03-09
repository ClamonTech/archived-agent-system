#!/usr/bin/env bash
set -euo pipefail

# ============================================================================
# Server Setup Script for Agent System
# ============================================================================
# Sets up a fresh Ubuntu server (22.04/24.04) with everything needed:
#   - Docker + Docker Compose
#   - Firewall (UFW)
#   - Non-root deploy user
#   - Clones the repo
#   - Prepares .env
#   - Optionally starts the system
#
# Usage:
#   # Run as root on a fresh Ubuntu server:
#   curl -sSL <raw_url>/server-setup.sh | bash -s -- --domain agent.yourdomain.com --email you@example.com
#
#   # Or after cloning:
#   sudo ./server-setup.sh --domain agent.yourdomain.com --email you@example.com
#
#   # Minimal (local-only, no domain):
#   sudo ./server-setup.sh
# ============================================================================

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; exit 1; }
step()  { echo -e "\n${BLUE}[STEP]${NC} $*"; }

# === Parse arguments ===
DOMAIN=""
ACME_EMAIL=""
DEPLOY_USER="deploy"
REPO_URL="git@github.com:ClamonTech/agent-system.git"
INSTALL_DIR="/opt/agent-system"
SKIP_FIREWALL=false
AUTO_START=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --domain)       DOMAIN="$2"; shift 2 ;;
        --email)        ACME_EMAIL="$2"; shift 2 ;;
        --user)         DEPLOY_USER="$2"; shift 2 ;;
        --repo)         REPO_URL="$2"; shift 2 ;;
        --dir)          INSTALL_DIR="$2"; shift 2 ;;
        --skip-firewall) SKIP_FIREWALL=true; shift ;;
        --start)        AUTO_START=true; shift ;;
        -h|--help)
            cat <<EOF
Usage: sudo ./server-setup.sh [options]

Options:
  --domain <domain>       Domain for production TLS (e.g., agent.yourdomain.com)
  --email <email>         Email for Let's Encrypt TLS certificates
  --user <username>       Deploy user to create (default: deploy)
  --repo <git_url>        Git repo URL (default: ClamonTech/agent-system)
  --dir <path>            Install directory (default: /opt/agent-system)
  --skip-firewall         Skip UFW firewall setup
  --start                 Auto-start services after setup
  -h, --help              Show this help

Examples:
  # Production with domain:
  sudo ./server-setup.sh --domain agent.example.com --email admin@example.com --start

  # Local/dev only:
  sudo ./server-setup.sh --start
EOF
            exit 0
            ;;
        *) error "Unknown option: $1. Use --help for usage." ;;
    esac
done

# === Checks ===
if [ "$(id -u)" -ne 0 ]; then
    error "This script must be run as root (use sudo)"
fi

if ! grep -qi 'ubuntu' /etc/os-release 2>/dev/null; then
    warn "This script is designed for Ubuntu. It may work on Debian but is untested."
fi

if [ -n "$DOMAIN" ] && [ -z "$ACME_EMAIL" ]; then
    error "Production mode requires --email for TLS certificates. Usage: --domain X --email Y"
fi

# ============================================================================
step "1/8 — Updating system packages"
# ============================================================================
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get upgrade -y -qq

# ============================================================================
step "2/8 — Installing Docker"
# ============================================================================
if command -v docker &>/dev/null; then
    info "Docker already installed: $(docker --version)"
else
    info "Installing Docker..."

    # Install prerequisites
    apt-get install -y -qq \
        ca-certificates \
        curl \
        gnupg \
        lsb-release

    # Add Docker GPG key
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg | \
        gpg --dearmor -o /etc/apt/keyrings/docker.gpg
    chmod a+r /etc/apt/keyrings/docker.gpg

    # Add Docker repo
    echo \
        "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
        https://download.docker.com/linux/ubuntu \
        $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
        tee /etc/apt/sources.list.d/docker.list > /dev/null

    apt-get update -qq
    apt-get install -y -qq \
        docker-ce \
        docker-ce-cli \
        containerd.io \
        docker-buildx-plugin \
        docker-compose-plugin

    # Enable and start Docker
    systemctl enable docker
    systemctl start docker

    info "Docker installed: $(docker --version)"
fi

# Verify Docker Compose
if docker compose version &>/dev/null; then
    info "Docker Compose: $(docker compose version --short)"
else
    error "Docker Compose plugin not found. Install it: apt-get install docker-compose-plugin"
fi

# ============================================================================
step "3/8 — Creating deploy user"
# ============================================================================
if id "$DEPLOY_USER" &>/dev/null; then
    info "User '$DEPLOY_USER' already exists"
else
    info "Creating user '$DEPLOY_USER'..."
    useradd -m -s /bin/bash "$DEPLOY_USER"
    info "User '$DEPLOY_USER' created"
fi

# Add to docker group
usermod -aG docker "$DEPLOY_USER"
info "User '$DEPLOY_USER' added to docker group"

# ============================================================================
step "4/8 — Setting up firewall"
# ============================================================================
if $SKIP_FIREWALL; then
    warn "Skipping firewall setup (--skip-firewall)"
else
    apt-get install -y -qq ufw

    # Allow SSH first (don't lock yourself out)
    ufw allow OpenSSH

    if [ -n "$DOMAIN" ]; then
        # Production: allow HTTP/HTTPS for Caddy
        ufw allow 80/tcp
        ufw allow 443/tcp
        info "Firewall: SSH + HTTP + HTTPS allowed"
    else
        # Local only: allow 8000 from localhost
        ufw allow from 127.0.0.1 to any port 8000
        info "Firewall: SSH + localhost:8000 allowed"
    fi

    # Enable firewall (non-interactive)
    echo "y" | ufw enable
    ufw status
fi

# ============================================================================
step "5/8 — Cloning repository"
# ============================================================================
# Install git if missing
apt-get install -y -qq git

if [ -d "$INSTALL_DIR/.git" ]; then
    info "Repo already exists at $INSTALL_DIR, pulling latest..."
    su - "$DEPLOY_USER" -c "cd $INSTALL_DIR && git pull"
else
    info "Cloning $REPO_URL → $INSTALL_DIR"
    mkdir -p "$(dirname "$INSTALL_DIR")"

    # Try SSH first, fall back to HTTPS
    if su - "$DEPLOY_USER" -c "git clone $REPO_URL $INSTALL_DIR" 2>/dev/null; then
        info "Cloned via SSH"
    else
        # Convert SSH URL to HTTPS
        HTTPS_URL=$(echo "$REPO_URL" | sed 's|git@github.com:|https://github.com/|' | sed 's|\.git$||').git
        warn "SSH clone failed, trying HTTPS: $HTTPS_URL"
        su - "$DEPLOY_USER" -c "git clone $HTTPS_URL $INSTALL_DIR"
    fi
fi

chown -R "$DEPLOY_USER:$DEPLOY_USER" "$INSTALL_DIR"

# ============================================================================
step "6/8 — Configuring environment"
# ============================================================================
ENV_FILE="$INSTALL_DIR/.env"

if [ -f "$ENV_FILE" ]; then
    warn ".env already exists, not overwriting. Review it: $ENV_FILE"
else
    cp "$INSTALL_DIR/.env.example" "$ENV_FILE"

    # Generate a random database password
    DB_PASS=$(openssl rand -base64 24 | tr -d '/+=' | head -c 32)
    sed -i "s|changeme_pg_password|$DB_PASS|g" "$ENV_FILE"

    # Set domain and email if provided
    if [ -n "$DOMAIN" ]; then
        sed -i "s|^DOMAIN=.*|DOMAIN=$DOMAIN|" "$ENV_FILE"
        sed -i "s|^WINDMILL_BASE_URL=.*|WINDMILL_BASE_URL=https://$DOMAIN|" "$ENV_FILE"
    fi
    if [ -n "$ACME_EMAIL" ]; then
        sed -i "s|^ACME_EMAIL=.*|ACME_EMAIL=$ACME_EMAIL|" "$ENV_FILE"
    fi

    # Restrict permissions — only deploy user can read
    chown "$DEPLOY_USER:$DEPLOY_USER" "$ENV_FILE"
    chmod 600 "$ENV_FILE"

    info ".env created with random DB password at: $ENV_FILE"
    warn "Edit it to add your LLM API keys:"
    warn "  sudo -u $DEPLOY_USER nano $ENV_FILE"
fi

# ============================================================================
step "7/8 — Installing Claude Code CLI"
# ============================================================================
if command -v node &>/dev/null; then
    info "Node.js already installed: $(node --version)"
else
    info "Installing Node.js..."
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
    apt-get install -y -qq nodejs
    info "Node.js installed: $(node --version)"
fi

if command -v claude &>/dev/null; then
    info "Claude Code already installed"
else
    info "Installing Claude Code CLI..."
    npm install -g @anthropic-ai/claude-code
    info "Claude Code installed"
fi

# ============================================================================
step "8/8 — Final setup"
# ============================================================================

# Make deploy.sh executable
chmod +x "$INSTALL_DIR/deploy.sh"
chmod +x "$INSTALL_DIR/windmill/setup.sh"

if $AUTO_START; then
    if [ -n "$DOMAIN" ]; then
        info "Starting in PRODUCTION mode for $DOMAIN..."
        su - "$DEPLOY_USER" -c "cd $INSTALL_DIR && ./deploy.sh prod --domain $DOMAIN --build"
    else
        info "Starting in LOCAL mode..."
        su - "$DEPLOY_USER" -c "cd $INSTALL_DIR && ./deploy.sh local -d --build"
    fi
fi

# ============================================================================
# Done
# ============================================================================
echo ""
echo "=============================================="
echo -e "${GREEN}  Server setup complete${NC}"
echo "=============================================="
echo ""
echo "  Install dir:  $INSTALL_DIR"
echo "  Deploy user:  $DEPLOY_USER"
echo "  .env file:    $INSTALL_DIR/.env"
echo ""

if [ -n "$DOMAIN" ]; then
    echo "  Mode:         Production"
    echo "  URL:          https://$DOMAIN"
else
    echo "  Mode:         Local"
    echo "  URL:          http://localhost:8000"
fi

echo ""
echo "  Next steps:"
echo ""
echo "  1. Authenticate Claude Code (uses your Claude subscription):"
echo "     sudo -u $DEPLOY_USER claude login"
echo "     Or add API keys: sudo -u $DEPLOY_USER nano $INSTALL_DIR/.env"
echo ""

if ! $AUTO_START; then
    if [ -n "$DOMAIN" ]; then
        echo "  2. Start services:"
        echo "     sudo -u $DEPLOY_USER bash -c 'cd $INSTALL_DIR && ./deploy.sh prod --domain $DOMAIN --build'"
    else
        echo "  2. Start services:"
        echo "     sudo -u $DEPLOY_USER bash -c 'cd $INSTALL_DIR && ./deploy.sh local -d --build'"
    fi
    echo ""
fi

echo "  3. Log into Windmill UI (admin@windmill.dev / changeme)"
echo "     Change the admin password immediately."
echo ""
echo "  4. Create users and push agent scripts:"
echo "     sudo -u $DEPLOY_USER bash -c 'cd $INSTALL_DIR && pip install wmill && ./windmill/setup.sh https://$DOMAIN YOUR_ADMIN_TOKEN'"
echo ""
echo "  5. Store git tokens as Windmill secrets (see README)"
echo ""
