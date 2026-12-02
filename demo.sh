#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "== Unit tests =="
python3 -m unittest discover -s tests

echo
echo "== Built-in end-to-end demo =="
python3 -m collab_editor demo --root /workspace/demo-run >/workspace/demo-run-cli.json
python3 - <<'PY'
import json
r = json.load(open('/workspace/demo-run-cli.json'))
print(f"demo ok={r['ok']} checks={r['check_count']}")
if not r['ok']:
    raise SystemExit(1)
PY

echo
echo "== Separate-process CLI scenario =="
bash examples/scenario.sh /workspace/cli-run

echo
echo "== Classroom prompt window: built-in end-to-end demo =="
# Unit tests in tests/test_classroom.py were already picked up by discover above.
python3 -m collab_editor classroom-demo --root /workspace/classroom-run >/workspace/classroom-demo-cli.json
python3 - <<'PY'
import json
r = json.load(open('/workspace/classroom-demo-cli.json'))
print(f"classroom demo ok={r['ok']} checks={r['check_count']} passed={r.get('passed')}")
if not r['ok']:
    raise SystemExit(1)
PY

echo
echo "== Classroom separate-process CLI + HTTP walkthrough =="
bash examples/classroom_scenario.sh /workspace/classroom-cli-run 8137

echo
echo "All checks passed."
echo "See /workspace/demo-run/DEMO-REPORT.md, /workspace/cli-run/audit.json,"
echo "     /workspace/classroom-run/CLASSROOM-REPORT.md and /workspace/classroom-cli-run/"
