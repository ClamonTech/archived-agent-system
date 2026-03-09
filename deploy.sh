#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOCKER_DIR="$SCRIPT_DIR/docker"
ENV_FILE="$SCRIPT_DIR/.env"
ENV_EXAMPLE="$SCRIPT_DIR/.env.example"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; exit 1; }

usage() {
    cat <<EOF
Usage: ./deploy.sh <command> [options]

Commands:
  local                   Start locally (http://localhost:8000)
  prod --domain <domain>  Start in production with Caddy TLS
  stop                    Stop all services
  status                  Show service status
  logs [service]          Show logs (optional: db, windmill, windmill_worker, caddy)
  setup                   Push agent scripts to Windmill (run after first start)
  shell                   Open a shell in the windmill_worker container

Options:
  --domain <domain>       Required for prod mode
  --build                 Force rebuild containers
  -d, --detach            Run in background
EOF
}

ensure_env() {
    if [ ! -f "$ENV_FILE" ]; then
        info "Creating .env from .env.example"
        cp "$ENV_EXAMPLE" "$ENV_FILE"
        warn "Edit .env to set your API keys and passwords before starting."
        warn "  $ENV_FILE"
        exit 1
    fi
}

compose_cmd() {
    local mode="$1"
    shift
    case "$mode" in
        local)
            docker compose \
                -f "$DOCKER_DIR/docker-compose.base.yml" \
                -f "$DOCKER_DIR/docker-compose.local.yml" \
                --env-file "$ENV_FILE" \
                --project-name agent-system \
                "$@"
            ;;
        prod)
            docker compose \
                -f "$DOCKER_DIR/docker-compose.base.yml" \
                -f "$DOCKER_DIR/docker-compose.prod.yml" \
                --env-file "$ENV_FILE" \
                --project-name agent-system \
                "$@"
            ;;
    esac
}

cmd_local() {
    ensure_env
    local extra_args=()
    local detach=false

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --build) extra_args+=(--build); shift ;;
            -d|--detach) detach=true; shift ;;
            *) shift ;;
        esac
    done

    info "Starting in LOCAL mode..."
    if $detach; then
        compose_cmd local up -d "${extra_args[@]+"${extra_args[@]}"}"
    else
        compose_cmd local up "${extra_args[@]+"${extra_args[@]}"}"
    fi

    if $detach; then
        echo ""
        info "Windmill UI: http://localhost:8000"
        info "Default login: admin@windmill.dev / changeme"
        echo ""
        info "Next: push agent scripts with './deploy.sh setup'"
        info "Run './deploy.sh logs' to see logs"
    fi
}

cmd_prod() {
    ensure_env

    local domain=""
    local extra_args=()

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --domain) domain="$2"; shift 2 ;;
            --build) extra_args+=(--build); shift ;;
            *) shift ;;
        esac
    done

    if [ -z "$domain" ]; then
        error "Production mode requires --domain. Usage: ./deploy.sh prod --domain agent.example.com"
    fi

    # Check .env has required prod fields
    source "$ENV_FILE"
    if [ -z "${ACME_EMAIL:-}" ]; then
        error "Set ACME_EMAIL in .env for TLS certificate provisioning"
    fi

    # Update domain in .env
    sed -i.bak "s|^DOMAIN=.*|DOMAIN=$domain|" "$ENV_FILE" && rm -f "$ENV_FILE.bak"
    sed -i.bak "s|^WINDMILL_BASE_URL=.*|WINDMILL_BASE_URL=https://$domain|" "$ENV_FILE" && rm -f "$ENV_FILE.bak"

    # Generate Caddyfile with actual domain
    cat > "$DOCKER_DIR/Caddyfile" <<CADDYEOF
$domain {
    tls ${ACME_EMAIL}
    reverse_proxy windmill:8000
}
CADDYEOF

    info "Starting in PRODUCTION mode for $domain..."
    compose_cmd prod up -d "${extra_args[@]+"${extra_args[@]}"}"

    echo ""
    info "Windmill UI: https://$domain"
    info "Next: push agent scripts with './deploy.sh setup'"
    info "Run './deploy.sh logs' to see logs"
}

cmd_stop() {
    info "Stopping services..."
    compose_cmd local down 2>/dev/null || true
    compose_cmd prod down 2>/dev/null || true
    info "Stopped."
}

cmd_status() {
    compose_cmd local ps 2>/dev/null || compose_cmd prod ps 2>/dev/null || echo "No services running."
}

cmd_logs() {
    local service="${1:-}"
    if [ -n "$service" ]; then
        compose_cmd local logs -f "$service" 2>/dev/null || compose_cmd prod logs -f "$service" 2>/dev/null
    else
        compose_cmd local logs -f 2>/dev/null || compose_cmd prod logs -f 2>/dev/null
    fi
}

cmd_setup() {
    echo ""
    echo "Push agent scripts to Windmill:"
    echo ""
    echo "  1. Open Windmill UI and log in as admin"
    echo "  2. Go to your user icon → Tokens → Create Token"
    echo "  3. Run:"
    echo ""
    echo "     ./windmill/setup.sh <windmill_url> <admin_token>"
    echo ""
    echo "  Example:"
    echo "     ./windmill/setup.sh http://localhost:8000 YOUR_TOKEN_HERE"
    echo ""
}

cmd_shell() {
    compose_cmd local exec windmill_worker bash 2>/dev/null || \
    compose_cmd prod exec windmill_worker bash 2>/dev/null || \
    error "No running windmill_worker container found. Start services first."
}

# Main
case "${1:-}" in
    local)  shift; cmd_local "$@" ;;
    prod)   shift; cmd_prod "$@" ;;
    stop)   cmd_stop ;;
    status) cmd_status ;;
    logs)   shift; cmd_logs "$@" ;;
    setup)  cmd_setup ;;
    shell)  cmd_shell ;;
    -h|--help|help|"") usage ;;
    *)      error "Unknown command: $1. Run './deploy.sh help' for usage." ;;
esac
