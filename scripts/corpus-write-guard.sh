#!/usr/bin/env bash
set -euo pipefail

repository=$(git rev-parse --show-toplevel)
cd "$repository"
case "${1:-}" in
  prepare)
    chmod -R a-w -- benchmarks/corpus
    ;;
  check)
    revision=HEAD
    has_ci_revision=0
    if [[ -n ${CORPUS_GUARD_BASE_SHA+x} ]]; then
      revision=$CORPUS_GUARD_BASE_SHA
      has_ci_revision=1
    elif [[ -n ${GITHUB_SHA+x} ]]; then
      revision=$GITHUB_SHA
      has_ci_revision=1
    fi
    if [[ $has_ci_revision -eq 1 && ! $revision =~ ^([0-9a-fA-F]{40}|[0-9a-fA-F]{64})$ ]]; then
      echo 'Invalid CI corpus revision.' >&2
      exit 1
    fi
    base=$(git rev-parse --verify --end-of-options "$revision^{commit}")
    git ls-files -v -z -- benchmarks/corpus | (
      hidden=0
      while IFS= read -r -d '' entry; do
        case "$entry" in
          [a-z]*|S*)
            printf 'Corpus index entry hidden from Git checks: %q\n' "$entry" >&2
            hidden=1
            ;;
        esac
      done
      exit "$hidden"
    )
    git diff --no-ext-diff --no-textconv --name-only --exit-code "$base" -- benchmarks/corpus
    git diff --no-ext-diff --no-textconv --name-only --exit-code --cached "$base" -- benchmarks/corpus
    status=$(git status --porcelain --ignored --untracked-files=all -- benchmarks/corpus)
    if [ -n "$status" ]; then
      printf 'Corpus changed during testing:\n%s\n' "$status" >&2
      exit 1
    fi
    ;;
  *)
    echo 'Usage: bash scripts/corpus-write-guard.sh prepare|check' >&2
    exit 2
    ;;
esac
