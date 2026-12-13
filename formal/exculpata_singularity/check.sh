#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
model="$root/formal/exculpata_singularity"
python=${PYTHON:-"$root/.venv/bin/python"}
: "${TLA2TOOLS_JAR:?Set TLA2TOOLS_JAR to the reviewed artifact in README.md}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
cp "$TLA2TOOLS_JAR" "$work/tla2tools.jar"
cp "$model"/*.tla "$model/Singularity.cfg" "$work/"
cd "$work"
pin=${TLA2TOOLS_SHA256-f2f243b0a8207e164e7291ef14d0c1fae7be9c7ff00f3b613a72fc407ac4e22a}
if [ "${#pin}" -ne 64 ] || ! printf '%s\n' "$pin" | grep -Exq '[0-9a-f]{64}'; then
    echo 'Expected a reviewed SHA-256.' >&2
    exit 1
fi
printf '%s  tla2tools.jar\n' "$pin" | sha256sum -c - || {
    echo 'TLC SHA-256 mismatch. Check the reviewed build.' >&2
    exit 1
}
major=$(java -version 2>&1 | sed -n 's/.*version "\([0-9][0-9]*\)[."-].*/\1/p' | head -n 1)
if [ -z "$major" ] || [ "$major" -lt 21 ]; then
    echo 'Java 21 or newer is required.' >&2
    exit 1
fi

tlc() {
    java -XX:+UseParallelGC -Xmx512m -cp tla2tools.jar tlc2.TLC \
        -workers 1 -config "$1" "$2.tla"
}

expect_violation() {
    code=0
    tlc "$1" "$2" > result.log 2>&1 || code=$?
    if [ "$code" -ne 12 ] || ! grep -Fxq "Error: Invariant $3 is violated." result.log; then
        cat result.log >&2
        echo "Expected TLC status 12 and invariant $3." >&2
        exit 1
    fi
    echo "$4: $3 violation detected (TLC $code)"
}

control() { tlc Singularity.cfg Singularity; }

mutants() {
    faults=$(sed -n 's/.*Mutant [=#] "\([A-Za-z_]*\)".*/\1/p' Singularity.tla | sort -u)
    count=0
    for mutant in $faults; do
        invariant=${mutant%%_*}
        sed -e "s/Mutant = \"none\"/Mutant = \"$mutant\"/" \
            -e "s/^INVARIANTS .*/INVARIANT $invariant/" Singularity.cfg > mutant.cfg
        expect_violation mutant.cfg Singularity "$invariant" "MUTANT $mutant"
        count=$((count + 1))
    done
    [ "$count" -eq 24 ] || { echo "Unexpected mutant count: $count" >&2; exit 1; }
    echo "All $count model faults detected"
}

replay() {
    (cd "$root" && CASE_INTELLIGENCE_TEST_MODE=1 CASE_INTELLIGENCE_STORAGE_RESERVE_GIB=0 \
        "$python" -m formal.exculpata_singularity.chaos "$work")
    sed 's/SPECIFICATION Spec/SPECIFICATION Trial/;s/^INVARIANTS /INVARIANTS Refines /' Singularity.cfg > traces.cfg
    expected=$(grep -Fc '[action |-> ' TraceData.tla)
    tlc traces.cfg TraceReplay > replay.log 2>&1 || { cat replay.log >&2; exit 1; }
    cat replay.log
    if ! grep -Fq "generated, $expected distinct states found, 0 states left on queue." replay.log; then
        echo "TLC did not visit all $expected runtime observations." >&2
        exit 1
    fi
    # Corrupt the observed action after validation. TLC must independently reject it.
    sed 's/action |-> "Resume"/action |-> "Record"/' TraceData.tla > bad.tla
    mv bad.tla TraceData.tla
    expect_violation traces.cfg TraceReplay Refines "forged runtime transition"
}

case ${1:-all} in
    all) control; mutants; replay ;;
    control) control ;;
    mutants) mutants ;;
    replay) replay ;;
    *) echo 'Usage: check.sh [all|control|mutants|replay]' >&2; exit 2 ;;
esac
