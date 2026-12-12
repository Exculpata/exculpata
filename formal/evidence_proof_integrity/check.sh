#!/bin/sh
set -eu

case ${1:-control} in
    control|mutants) ;;
    *) echo 'Usage: check.sh [control|mutants]' >&2; exit 2 ;;
esac
: "${TLA2TOOLS_JAR:?Set TLA2TOOLS_JAR to a TLA+ tools jar as described in README.md}"
model=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
cp "$TLA2TOOLS_JAR" "$work/tla2tools.jar"
cp "$model/EvidenceProofIntegrity.tla" "$model/EvidenceProofIntegrity.cfg" "$work/"
cd "$work"

# v1.8.0 is a rolling pre-release, pinned here to revision 308bdb6.
pin=${TLA2TOOLS_SHA256-f2f243b0a8207e164e7291ef14d0c1fae7be9c7ff00f3b613a72fc407ac4e22a}
if [ "${#pin}" -ne 64 ] || ! printf '%s\n' "$pin" | grep -Exq '[0-9a-f]{64}'; then
    echo 'Expected a lowercase SHA-256 digest.' >&2
    exit 1
fi
printf 'Required TLC SHA-256: %s\n' "$pin"
printf '%s  tla2tools.jar\n' "$pin" | sha256sum -c - || {
    echo 'TLC SHA-256 mismatch. Review the upstream release digest.' >&2
    exit 1
}
major=$(java -version 2>&1 | sed -n 's/.*version "\([0-9][0-9]*\)[."-].*/\1/p' | head -n 1)
if [ -z "$major" ] || [ "$major" -lt 21 ]; then
    echo 'Java 21 or newer is required.' >&2
    exit 1
fi

check_model() {
    java -XX:+UseParallelGC -Xmx512m -cp tla2tools.jar tlc2.TLC \
        -workers 1 -config "$1" EvidenceProofIntegrity.tla
}

if [ "${1:-control}" = control ]; then
    check_model EvidenceProofIntegrity.cfg
    exit 0
fi
for mutant in E1_bytes E1_version E1_worker E2_uncited E2_receipt E4_editor E4_worker E4_proposal A1_projection A1_export; do
    invariant=${mutant%%_*}
    sed -e "s/Mutant = \"none\"/Mutant = \"$mutant\"/" \
        -e "s/^INVARIANTS .*/INVARIANT $invariant/" EvidenceProofIntegrity.cfg > mutant.cfg
    status=0
    check_model mutant.cfg > result.log 2>&1 || status=$?
    cat result.log
    if [ "$status" -ne 12 ] || ! grep -Fq "Error: Invariant $invariant is violated." result.log; then
        echo "Mutant $mutant did not produce the expected $invariant violation." >&2
        exit 1
    fi
    echo "MUTANT $mutant: expected $invariant violation detected"
done
