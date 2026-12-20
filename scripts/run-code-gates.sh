#!/bin/sh
# Run the core tests under coverage, write LCOV where mutator reads it, then run code-gates.
# Needs uv and code-gates; the throwaway coverage venv lives in target/ (git-ignored).
set -eu
cd "$(git rev-parse --show-toplevel)"
venv=target/gates-venv
cov=target/coverage/python
tests="-m unittest discover -s tests/core -q"
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=core:tests/core:.

[ -x "$venv/bin/python" ] || { uv venv --python 3.14 "$venv" && uv pip install --python "$venv/bin/python" coverage; }
py="$PWD/$venv/bin/python"
rm -rf target/coverage && mkdir -p "$cov"
COVERAGE_FILE="$cov/.coverage" "$py" -m coverage run $tests
COVERAGE_FILE="$cov/.coverage" "$py" -m coverage lcov -o "$cov/lcov.info"
exec code-gates run --test-command "$py $tests" --coverage-command "test -s $cov/lcov.info"
