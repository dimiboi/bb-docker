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
