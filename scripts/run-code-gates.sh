#!/bin/sh
# Run the core tests under coverage, write LCOV where mutator reads it, then run code-gates.
# Needs uv and code-gates. Wrapper output stays in target/ (git-ignored); code-gates itself
# also writes .metrics/ (git-ignored) and its gate marker under the user cache directory.
set -eu
root=$(git rev-parse --show-toplevel)
cd "$root"
venv=target/gates-venv
cov=target/coverage/python
tests="-m unittest discover -s tests/core -q"
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=core:tests/core:.

# Reuse the venv only when it can run the suite: the package tests build and install
# wheels with `python -m pip` and the setuptools backend.
if ! "$venv/bin/python" -c 'import pip, coverage, setuptools' 2>/dev/null; then
    rm -rf "$venv"
    uv venv --seed --python 3.14 "$venv"
    uv pip install --python "$venv/bin/python" coverage setuptools
fi
# The path reaches the test command through the environment, so it needs no shell quoting.
GATES_PYTHON="$root/$venv/bin/python"
export GATES_PYTHON
rm -rf "$cov"
mkdir -p "$cov"
COVERAGE_FILE="$cov/.coverage" "$GATES_PYTHON" -m coverage run $tests
COVERAGE_FILE="$cov/.coverage" "$GATES_PYTHON" -m coverage lcov -o "$cov/lcov.info"
exec code-gates run --test-command "\"\$GATES_PYTHON\" $tests" --coverage-command "test -s $cov/lcov.info"
