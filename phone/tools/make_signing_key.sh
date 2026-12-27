#!/usr/bin/env bash
# Create the app's one and only signing key. Run it once, ever.
#
# Android identifies an app by its signing certificate. A new key means the phone
# sees a different application: it refuses the update, and the only way forward is
# an uninstall, which takes his data with it. So this script refuses to overwrite
# an existing key, and the build refuses to run without one.
#
# Where it lives, and why: /workspace/keys/ is this agent's persistent volume, so
# the key survives the sandbox being rebuilt. It is deliberately NOT in the git
# repository: anyone holding it could sign an update the phone would accept. The
# password is next to it in pass.txt, readable only by this account.
set -euo pipefail
keys="${KEYS_DIR:-/workspace/keys}"
key="$keys/youssef-ai-release.jks"
pass_file="$keys/pass.txt"

if [ -f "$key" ]; then
  echo "a key already exists at $key - refusing to replace it"
  echo "replacing it would make every future update need a full uninstall"
  exit 1
fi

mkdir -p "$keys"
chmod 700 "$keys"
if [ ! -f "$pass_file" ]; then
  python3 -c "import secrets; print(secrets.token_urlsafe(24))" > "$pass_file"
  chmod 600 "$pass_file"
fi
pass="$(cat "$pass_file")"
keytool -genkeypair -keystore "$key" -storetype PKCS12 -storepass "$pass" -keypass "$pass" \
  -alias youssef-ai -keyalg RSA -keysize 2048 -validity 10000 \
  -dname "CN=YOUSSEF AI, O=Youssef Eslam, C=EG"
echo
echo "created: $key"
echo "password: $pass_file (keep both; without them an update cannot be signed)"
keytool -list -v -keystore "$key" -storepass "$pass" | sed -n 's/^[[:space:]]*SHA256: /certificate sha256 /p'
