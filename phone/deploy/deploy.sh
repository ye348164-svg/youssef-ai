#!/usr/bin/env bash
# Publish this folder as a site the user can tap.
#
#   ./deploy.sh <site-name>        e.g. ./deploy.sh youssef-ai
#
# Needs the user's own surge.sh login (surge asks for an email and a password, or
# SURGE_LOGIN and SURGE_TOKEN in the environment). Nothing here creates an account:
# a site published under his name is his, so the credential has to be his.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
site="${1:?usage: ./deploy.sh <site-name>}"
cd "$here"
if [ ! -f youssef-ai-phone.apk ]; then
  cp ../out/youssef-ai-phone.apk .
fi
npx --yes surge . "$site.surge.sh"
echo "published: https://$site.surge.sh/youssef-ai-phone.apk"
