#!/usr/bin/env bash
# Classroom prompt window: separate-process CLI flow plus a real HTTP server
# walked through the committee's three conditions and the two denial examples.
#
#   bash examples/classroom_scenario.sh [ROOT] [PORT]
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"

ROOT="${1:-$REPO/classroom-cli-run}"
PORT="${2:-${CLASSROOM_PORT:-8137}}"
rm -rf "$ROOT"
mkdir -p "$ROOT/exchange" "$ROOT/exports"

CE="python3 -m collab_editor"
GUIDE="$ROOT/guide"

# --- 0. Ordinary subtitle handoff still publishes through the original entry. ---
$CE init --root "$ROOT/subtitle/museum" --role museum --author museum \
  --anchor "SUB1=展场普通字幕原发布句。" >/dev/null
$CE push --root "$ROOT/subtitle/museum" --out "$ROOT/exchange/ordinary-packet.json" >/dev/null
PACKET_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["packet_id"])' "$ROOT/exchange/ordinary-packet.json")"
echo "ordinary subtitle packet: $PACKET_ID"

# --- 1. Instructor-authored trial data: the museum signed prompt 签件. ---
cat > "$ROOT/manifest-green.json" <<'JSON'
{
  "manifest_id": "PM-CLI-GREEN",
  "revision": 1,
  "signer": "museum-guidance",
  "trial": true,
  "author_note": "任课人自拟试用数据：展场一句两段",
  "authorized_classes": ["C1", "C2"],
  "instructions": [
    {
      "instruction_id": "INSTR-CLI-GREEN",
      "title": "绿牌通行句",
      "join": "",
      "segments": [
        {"segment_id": "SEG-LIGHT", "order": 1, "text": "灯亮请等"},
        {"segment_id": "SEG-GREEN", "order": 2, "text": "到绿牌才进"}
      ]
    }
  ]
}
JSON

DEADLINE="$(python3 -c 'from datetime import datetime,timedelta,timezone; print((datetime.now(timezone.utc)+timedelta(hours=3)).isoformat(timespec="seconds"))')"

# --- 2. Initialize the classroom store and seal the manifest. ---
$CE classroom init --root "$GUIDE" >/dev/null
$CE classroom manifest-issue --root "$GUIDE" --spec "$ROOT/manifest-green.json" >/dev/null

# --- 3. Screens: ordinary, two-page small, reconnect, one-segment-only. ---
$CE classroom screen-add --root "$GUIDE" --screen-id SCR-CLI-MAIN  --name 导览台普通屏 --kind ordinary \
  --page-chars 40 --full-screen-chars 40 >/dev/null
$CE classroom screen-add --root "$GUIDE" --screen-id SCR-CLI-SMALL --name 仅能两页展示小屏 --kind small-two-page \
  --page-chars 5 --max-pages 2 --full-screen-chars 8 >/dev/null
$CE classroom screen-add --root "$GUIDE" --screen-id SCR-CLI-LOSS  --name 重连工况屏 --kind ordinary \
  --page-chars 40 >/dev/null
$CE classroom screen-add --root "$GUIDE" --screen-id SCR-CLI-ONE   --name 只送达一段的屏 --kind ordinary \
  --page-chars 40 >/dev/null

# --- 4. Visitors: authorized class + practice deadline (one outsider). ---
$CE classroom visitor-add --root "$GUIDE" --visit-id VIS-CLI-OK    --class C1 --deadline "$DEADLINE" --label 普通屏组 >/dev/null
$CE classroom visitor-add --root "$GUIDE" --visit-id VIS-CLI-SMALL  --class C2 --deadline "$DEADLINE" --label 小屏组 >/dev/null
$CE classroom visitor-add --root "$GUIDE" --visit-id VIS-CLI-LOSS  --class C1 --deadline "$DEADLINE" --label 失态重连组 >/dev/null
$CE classroom visitor-add --root "$GUIDE" --visit-id VIS-CLI-ONE  --class C1 --deadline "$DEADLINE" --label 缺段组 >/dev/null
$CE classroom visitor-add --root "$GUIDE" --visit-id VIS-CLI-DENY  --class C9 --deadline "$DEADLINE" --label 许可外组 >/dev/null

# --- 5. Handoffs (旧交稿) and sign-offs (签收记录), branched from the packet. ---
$CE classroom handoff-add --root "$GUIDE" --screen SCR-CLI-MAIN --manifest PM-CLI-GREEN \
  --handoff-id HO-CLI-MAIN --source-packet "$ROOT/exchange/ordinary-packet.json" \
  --segment 'SEG-LIGHT@1=灯亮请等' --segment 'SEG-GREEN@2=到绿牌才进' >/dev/null
$CE classroom signoff-add --root "$GUIDE" --handoff HO-CLI-MAIN --signer duty-officer-值班员 >/dev/null

$CE classroom handoff-add --root "$GUIDE" --screen SCR-CLI-SMALL --manifest PM-CLI-GREEN \
  --handoff-id HO-CLI-SMALL \
  --segment 'SEG-LIGHT@1=灯亮请等' --segment 'SEG-GREEN@2=到绿牌才进' >/dev/null
$CE classroom signoff-add --root "$GUIDE" --handoff HO-CLI-SMALL >/dev/null

$CE classroom handoff-add --root "$GUIDE" --screen SCR-CLI-LOSS --manifest PM-CLI-GREEN \
  --handoff-id HO-CLI-LOSS \
  --segment 'SEG-LIGHT@1=灯亮请等' --segment 'SEG-GREEN@2=到绿牌才进' >/dev/null
$CE classroom signoff-add --root "$GUIDE" --handoff HO-CLI-LOSS >/dev/null

# The missing-segment example: only the first segment was really delivered.
$CE classroom handoff-add --root "$GUIDE" --screen SCR-CLI-ONE --manifest PM-CLI-GREEN \
  --handoff-id HO-CLI-ONE \
  --segment 'SEG-LIGHT@1=灯亮请等' >/dev/null
$CE classroom signoff-add --root "$GUIDE" --handoff HO-CLI-ONE >/dev/null

# --- 6. Duty audit artifacts (CLI, separate process). ---
$CE classroom audit --root "$GUIDE" --screen SCR-CLI-ONE --out "$ROOT/audit-one.json" \
  --markdown "$ROOT/AUDIT-CLI-ONE.md" >/dev/null
python3 - "$ROOT/audit-one.json" <<'PY'
import json, sys
rep = json.load(open(sys.argv[1], encoding="utf-8"))
instr = rep["instructions"][0]
assert rep["effective_handoff_id"] == "HO-CLI-ONE", rep["effective_handoff_id"]
assert instr["missing_segments"] == ["SEG-GREEN"], instr["missing_segments"]
rows = {r["segment_id"]: r for r in instr["segments"]}
assert rows["SEG-LIGHT"]["complete_readable"] and rows["SEG-LIGHT"]["source"]["handoff_id"] == "HO-CLI-ONE"
print("CLI audit SCR-CLI-ONE: missing SEG-GREEN, SEG-LIGHT provenance HO-CLI-ONE/SO-CLI-ONE ok")
PY

# --- 7. Serve the selected interface and walk the three conditions + denials. ---
$CE classroom serve --root "$GUIDE" --host 127.0.0.1 --port "$PORT" >"$ROOT/server.log" 2>&1 &
SRV_PID=$!
cleanup() { kill "$SRV_PID" 2>/dev/null || true; wait "$SRV_PID" 2>/dev/null || true; }
trap cleanup EXIT

python3 - "$PORT" <<'PY'
import json, sys, time, urllib.request, urllib.error

port = sys.argv[1]
base = f"http://127.0.0.1:{port}"

def req(method, path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    r = urllib.request.Request(base + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))

for _ in range(60):
    try:
        status, _ = req("GET", "/api/health")
        if status == 200:
            break
    except Exception:
        pass
    time.sleep(0.2)
else:
    raise SystemExit("classroom server did not start; see server.log")

with urllib.request.urlopen(base + "/", timeout=10) as resp:
    html = resp.read().decode("utf-8")
assert "可折返" in html and "通行" in html and "第" in html, "UI markers missing"
print("UI served: segmented-rewind page markers ok")

def walk(screen, visit, *, read_all=True, first_only=False):
    st, created = req("POST", "/api/sessions", {"screen_id": screen, "visit_id": visit})
    assert st == 201, (st, created)
    sid = created["session"]["session_id"]
    st, op = req("POST", f"/api/sessions/{sid}/open", {"segment_id": "SEG-LIGHT"})
    assert st == 200 and "第 1 段" in op["view"]["display"]["hint"], (st, op)
    st, _ = req("POST", f"/api/sessions/{sid}/read", {"segment_id": "SEG-LIGHT", "pages_seen": 1})
    assert st == 200, (st, _)
    if first_only:
        return sid
    st, op2 = req("POST", f"/api/sessions/{sid}/open", {"segment_id": "SEG-GREEN"})
    assert st == 200 and op2["view"]["segment"]["text"] == "到绿牌才进", (st, op2)
    st, _ = req("POST", f"/api/sessions/{sid}/read", {"segment_id": "SEG-GREEN", "pages_seen": 1})
    assert st == 200, (st, _)
    st, comp = req("POST", f"/api/sessions/{sid}/complete", {})
    return sid, st, comp

# Condition 1: ordinary screen, legal class, full read -> receipt.
sid, st, comp = walk("SCR-CLI-MAIN", "VIS-CLI-OK")
assert st == 200 and comp["status"] == "complete", comp
st, iss = req("POST", "/api/issue", {"session_id": sid})
assert st == 200 and iss["status"] == "issued", iss
rc1 = iss["receipt"]
assert rc1["instruction_text"] == "灯亮请等到绿牌才进"
assert len(rc1["segments"]) == 2 and all(s["source_handoff_id"] == "HO-CLI-MAIN" for s in rc1["segments"]), rc1
print(f"condition ordinary screen: {rc1['receipt_id']} ok (2 segments with HO-CLI-MAIN provenance)")

# Condition 2: two-page small screen, deadline ample -> segmented reader works.
sid2, st, comp2 = walk("SCR-CLI-SMALL", "VIS-CLI-SMALL")
assert st == 200 and comp2["status"] == "complete", comp2
st, iss2 = req("POST", "/api/issue", {"session_id": sid2})
assert st == 200 and iss2["status"] == "issued", iss2
st, aud = req("GET", "/api/audit/SCR-CLI-SMALL")
assert aud["report"]["instructions"][0]["all_complete_readable"]
print(f"condition small two-page screen: {iss2['receipt']['receipt_id']} ok")

# Condition 3: read first segment, lose client state, reconnect (new client call).
sid3 = walk("SCR-CLI-LOSS", "VIS-CLI-LOSS", first_only=True)
st, resumed = req("POST", f"/api/sessions/{sid3}/resume", {})
assert st == 200 and resumed["reconciliation"]["bundle_status"] == "current", resumed
assert "SEG-LIGHT" in resumed["session"]["reads"]
st, _ = req("POST", f"/api/sessions/{sid3}/open", {"segment_id": "SEG-GREEN"})
st, _ = req("POST", f"/api/sessions/{sid3}/read", {"segment_id": "SEG-GREEN", "pages_seen": 1})
st, comp3 = req("POST", f"/api/sessions/{sid3}/complete", {})
assert st == 200 and comp3["status"] == "complete", comp3
st, iss3 = req("POST", "/api/issue", {"session_id": sid3})
assert st == 200 and iss3["status"] == "issued", iss3
print(f"condition state-loss reconnect: {iss3['receipt']['receipt_id']} ok")

# Example 2 over HTTP: only one segment delivered -> completion cannot credential,
# and the teaching aid withholds missing-segments.
sid4 = walk("SCR-CLI-ONE", "VIS-CLI-ONE", first_only=True)
st, comp4 = req("POST", f"/api/sessions/{sid4}/complete", {})
assert st == 409 and comp4["status"] == "incomplete" and comp4["code"] == "missing-segments", comp4
st, iss4 = req("POST", "/api/issue", {"session_id": sid4})
assert st == 422 and iss4["status"] == "withheld"
assert "missing-segments" in {r["code"] for r in iss4["reasons"]}, iss4
print("example missing segment withheld ok")

# Example 3 over HTTP: full read on the valid bundle but class C9 not authorized.
sid5, st, comp5 = walk("SCR-CLI-MAIN", "VIS-CLI-DENY")
assert st == 200 and comp5["status"] == "complete", comp5
st, iss5 = req("POST", "/api/issue", {"session_id": sid5})
assert st == 422 and iss5["status"] == "withheld"
assert "class-not-authorized" in {r["code"] for r in iss5["reasons"]}, iss5
print("example unauthorized class withheld ok")

# External group view is scoped to C1.
st, group = req("GET", "/api/group/C1")
assert st == 200 and group["bundle"]["class_id"] == "C1"
assert all(r["class_id"] == "C1" for r in group["bundle"]["practice_receipts"])
print("group records API scoped to C1 ok")
PY

# --- 8. External export + privacy scan over everything counterpart-readable. ---
$CE classroom external-export --root "$GUIDE" --class C1 --out "$ROOT/exports/C1.json" >/dev/null
$CE audit --external "$ROOT/exports" --canary 'CLI-CLASSROOM-CANARY-7Q2：任课人私有特征串不得外发' >"$ROOT/audit-export.json"
python3 - "$ROOT/audit-export.json" <<'PY'
import json, sys
a = json.load(open(sys.argv[1], encoding="utf-8"))
assert a["clean"], a
print("external export privacy audit clean")
PY

echo "Classroom CLI+HTTP scenario passed: $ROOT (port $PORT)"
