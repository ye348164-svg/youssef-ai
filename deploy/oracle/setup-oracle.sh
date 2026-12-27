#!/usr/bin/env bash
# Prepare an Oracle Cloud Always Free Ubuntu VM (Ampere A1, ARM64) to run
# YOUSSEF AI. Run as the ubuntu user on the VM, from the repo root:
#   bash deploy/oracle/setup-oracle.sh
# It installs Docker + compose, opens the host firewall for 80/443, and
# creates .env from the example if missing. It does NOT fill secrets and
# does NOT start the stack: edit .env first, then run the compose up
# command printed at the end. Oracle's cloud security list must also
# allow ingress 80/443 (console step, see docs/oracle-deploy.md).
set -euo pipefail

if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl gnupg
  sudo install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io \
    docker-buildx-plugin docker-compose-plugin
  sudo usermod -aG docker "$USER"
  echo "Docker installed. Log out and back in so the docker group applies."
fi

# Host firewall (Oracle Ubuntu images ship restrictive iptables rules).
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT || true
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT || true
if command -v netfilter-persistent >/dev/null 2>&1; then
  sudo netfilter-persistent save || true
fi

if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "Created .env from .env.example — fill it before starting."
fi

cat <<'NEXT'
Next steps:
  1. Edit .env: DOMAIN, SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY,
     SUPABASE_SECRET_KEY (server only), OWNER_EMAILS, model provider.
  2. In the Oracle console, allow ingress TCP 80 and 443 in the
     subnet security list / network security group.
  3. Start:  docker compose -f deploy/oracle/docker-compose.oracle.yml up -d --build
  4. Check:  curl -s http://127.0.0.1:8000/api/health
NEXT
