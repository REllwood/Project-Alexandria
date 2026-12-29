#!/usr/bin/env bash
# selftest.sh — checks that the tool works on this machine (no external deps, no network).
# Scaffolds a throwaway vault and runs every runtime script, while the behaviour tests
# in selftest_cases.py run alongside. Exits with an error if anything fails.
set -uo pipefail
PKG="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
S="$PKG/skills/kb/scripts"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
export HOME="$T"                      # keep the throwaway vault out of your real ~/.alexandria registry
export PYTHONPYCACHEPREFIX="$T/pycache"
failed=0

check() {
  local name="$1"; shift
  if "$@" >"$T/out" 2>&1; then
    echo "  ✅ $name"
  else
    echo "  ❌ $name"; sed 's/^/       /' "$T/out"; failed=1
  fi
}

echo "alexandria selftest"
groups="$(sed -n 's/^class \([A-Za-z]*Tests\)(.*/\1/p' "$PKG/bin/selftest_cases.py")"
for g in $groups; do
  { python3 "$PKG/bin/selftest_cases.py" "$g" >"$T/$g.out" 2>&1; echo $? >"$T/$g.code"; } &
done

KB="$T/V/Clients/Acme/Demo"; BIN="$T/V/.kb/bin"
check "scripts compile" python3 -m py_compile "$S"/*.py
check "scaffold vault + client/KB" python3 "$S/kb_init.py" vault --path "$T/V" --name Test --client Acme --kb Demo
printf 'Kickoff with Jane Doe.' > "$KB/.raw/note.md"
check "manifest status"      python3 "$BIN/kb_manifest.py" status --kb "$KB"
check "extract text"         python3 "$BIN/kb_extract.py" "$KB/.raw/note.md"
check "repo scan"            python3 "$BIN/kb_repo_scan.py" --path "$PKG" --out "$T/scan.json"
check "doctor finds nothing blocking" sh -c 'python3 "$1" --vault "$2" | tee "$2/doctor.txt"; grep -Eq "^(0 blocking|All good)" "$2/doctor.txt"' _ "$BIN/kb_doctor.py" "$T/V"
check "review note"          sh -c 'python3 "$1" --kb "$2" && test -s "$2/_review.md"' _ "$BIN/kb_review.py" "$KB"
check "action items rollup"  test -s "$KB/Action Items.md"

wait
for g in $groups; do
  check "behaviour: $g" sh -c 'cat "$1.out"; exit "$(cat "$1.code")"' _ "$T/$g"
done

if [ "$failed" -ne 0 ]; then
  echo "selftest FAILED ❌  (see the ❌ lines above)"; exit 1
fi
echo "selftest passed ✅  (you're good to go)"
