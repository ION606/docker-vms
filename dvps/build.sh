#!/usr/bin/env bash
# Build the dvps instance images.
#
#     ./build.sh                 # all of them
#     ./build.sh fedora ubuntu   # only these
#
# Each image is built independently: one failure does not stop the others.
# Exits non-zero if any image failed.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ALL=(artix fedora ubuntu debian)

case "${1:-}" in
    -h|--help) echo "Usage: $0 [${ALL[*]}]"; exit 0 ;;
esac

TARGETS=("$@")
[[ ${#TARGETS[@]} -eq 0 ]] && TARGETS=("${ALL[@]}")

for os in "${TARGETS[@]}"; do
    case "$os" in
        artix|fedora|ubuntu|debian) ;;
        *) echo "Unknown OS: $os (expected: ${ALL[*]})" >&2; exit 2 ;;
    esac
done

FAILED=()
for os in "${TARGETS[@]}"; do
    file="Dockerfile.$os"
    tag="dvps:$os"
    if [[ "$os" == "debian" ]]; then
        # the original image: keeps its name so existing setups still match
        file="Dockerfile"
        tag="dvps:local"
    fi
    if [[ "$os" == "artix" && "$(uname -m)" != "x86_64" ]]; then
        echo ">> Skipping $tag: Artix only supports x86_64"
        continue
    fi
    echo ">> Building $tag"
    docker build --pull -t "$tag" -f "$DIR/$file" "$DIR" || FAILED+=("$os")
done

if [[ ${#FAILED[@]} -gt 0 ]]; then
    echo "Failed to build: ${FAILED[*]}" >&2
    echo "Retry with: $DIR/build.sh ${FAILED[*]}" >&2
    exit 1
fi
