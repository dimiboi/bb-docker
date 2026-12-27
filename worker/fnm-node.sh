#!/bin/bash
# Install pinned fnm and Node for agents without changing BB's Node runtime.
set -euo pipefail

case "${1:-}" in
    amd64)
        fnm_asset=fnm-linux.zip
        fnm_sha256=7807664f39d39fc518da1c35ba0181e4b3267603c4b1dedeb4b5fc6ae440a224
        node_arch=x64
        node_sha256=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
        ;;
    arm64)
        fnm_asset=fnm-arm64.zip
        fnm_sha256=4eaff58b2c5bf30d0934027572dd0b5bbb60d2a1af309230b53662d4b1d45599
        node_arch=arm64
        node_sha256=47740c479c839dec174bfffccda8207540211c4d33031759fa168472f2fa6420
        ;;
    *)
        echo "Unsupported Node architecture: ${1:-}" >&2
        exit 1
        ;;
esac

fnm_version=1.39.0
node_version=26.15.1
root=/opt/fnm
installation="$root/node-versions/v$node_version/installation"

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

curl --fail --silent --show-error --location --retry 3 \
    "https://github.com/Schniz/fnm/releases/download/v$fnm_version/$fnm_asset" \
    -o "$scratch/$fnm_asset"
printf '%s  %s\n' "$fnm_sha256" "$scratch/$fnm_asset" | sha256sum --check --status

curl --fail --silent --show-error --location --retry 3 \
    "https://nodejs.org/dist/v$node_version/node-v$node_version-linux-$node_arch.tar.xz" \
    -o "$scratch/node.tar.xz"
printf '%s  %s\n' "$node_sha256" "$scratch/node.tar.xz" | sha256sum --check --status

install -d -m 0755 "$root" "$root/bin" "$root/node-versions" \
    "$root/node-versions/v$node_version" "$installation"
unzip -q "$scratch/$fnm_asset" -d "$scratch/fnm"
install -m 0755 "$scratch/fnm/fnm" "$root/bin/fnm"

tar -xJf "$scratch/node.tar.xz" -C "$installation" --strip-components=1
install -d -m 0755 "$installation/etc"
cat >"$installation/etc/npmrc" <<NPMRC
prefix=/home/box/.npm-global
globalconfig=$installation/etc/npmrc
update-notifier=false
fund=false
NPMRC
chmod 0644 "$installation/etc/npmrc"

FNM_DIR="$root" "$root/bin/fnm" alias "v$node_version" default
test -x "$root/aliases/default/bin/node"
test "$("$root/aliases/default/bin/node" --version)" = "v$node_version"

cat >/usr/local/bin/fnm <<'WRAPPER'
#!/bin/sh
export FNM_DIR=/opt/fnm
# fnm current needs an active link. Only this read uses the image default.
if [ "${1:-}" = current ] && [ -z "${FNM_MULTISHELL_PATH:-}" ]; then
    export FNM_MULTISHELL_PATH=/opt/fnm/aliases/default
fi
exec /opt/fnm/bin/fnm "$@"
WRAPPER
chmod 0755 /usr/local/bin/fnm

install -d -m 0755 /etc/profile.d
cat >/etc/profile.d/fnm.sh <<'PROFILE'
FNM_DIR=/opt/fnm
export FNM_DIR
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) PATH="$HOME/.local/bin:$PATH" ;;
esac
case ":$PATH:" in
    *":/opt/fnm/aliases/default/bin:"*) ;;
    *) PATH="/opt/fnm/aliases/default/bin:$PATH" ;;
esac
export PATH
PROFILE
chmod 0644 /etc/profile.d/fnm.sh

# Keep the authoritative installation root-owned and read-only for the agent.
chown -R root:root "$root"
chmod -R u=rwX,go=rX "$root"
