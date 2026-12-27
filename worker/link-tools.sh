#!/bin/bash
# Register image-owned tools without replacing user files.
set -euo pipefail
for root in "$HOME/.agents/skills" "$HOME/.claude/skills"; do
    mkdir -p "$root"
    for skill in /usr/local/share/openspec/skills/*; do
        link="$root/${skill##*/}"
        if [[ ! -e $link && ! -L $link ]]; then
            ln -sT "$skill" "$link"
        fi
    done
done
mkdir -p "$HOME/.local/bin"
for tool in node npm npx; do
    link="$HOME/.local/bin/$tool"
    target="/opt/fnm/aliases/default/bin/$tool"
    if [[ ! -e $link && ! -L $link ]]; then
        ln -sT "$target" "$link"
    elif [[ ! -L $link || $(readlink "$link") != "$target" ]]; then
        echo "Preserving existing $link; managed Node is available at $target" >&2
    fi
done

# Digest of openspec inside the official v2.3.0 Linux x64 (glibc) archive.
# https://github.com/Fission-AI/OpenSpec/releases/download/v2.3.0/openspec-linux-x64.tar.gz
is_legacy_openspec() {
    local path=$1
    local digest=4293cebe178a24a21f9de88ec349fa695e33ec619fbb8f16a3dd0cee92ace5cf
    [[ -f $path && ! -L $path && -r $path && -x $path &&
        $(stat -c %s -- "$path") == 93599712 &&
        $(sha256sum < "$path") == "$digest  -" ]]
}

openspec="$HOME/.local/bin/openspec"
legacy="$openspec.bbbox-legacy"
if [[ ! -L $HOME/.local && ! -L $HOME/.local/bin ]]; then
    if [[ ! -e $legacy && ! -L $legacy ]] && is_legacy_openspec "$openspec"; then
        mv --update=none -T -- "$openspec" "$legacy"
    fi
    # Also finish linking if a previous startup stopped after the rename.
    if [[ ! -e $openspec && ! -L $openspec ]] && is_legacy_openspec "$legacy"; then
        ln -sT /usr/local/bin/openspec "$openspec"
    fi
fi
