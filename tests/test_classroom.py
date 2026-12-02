from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
import urllib.request
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collab_editor.classroom import (
    ClassroomBlocked,
    ClassroomStore,
    capacity_report,
    deadline_from_now,
    verify_named_seal,
    verify_seal,
)
from collab_editor.classroom_cli import main as classroom_cli_main
from collab_editor.classroom_web import start_server, stop_server
from collab_editor.privacy import scan_for_leaks

LIGHT = "灯亮请等"
GREEN = "到绿牌才进"
STOP_V2 = "红灯勿动"


def green_spec(*, manifest_id="PM-G", classes=("C1", "C2"), revision=1, supersedes=None):
    spec = {
        "manifest_id": manifest_id,
        "revision": revision,
        "signer": "museum-guidance",
        "authorized_classes": list(classes),
        "instructions": [
            {
                "instruction_id": "INSTR-G",
                "segments": [
                    {"segment_id": "SEG1", "order": 1, "text": LIGHT},
                    {"segment_id": "SEG2", "order": 2, "text": GREEN},
                ],
            }
        ],
    }
    if supersedes:
        spec["supersedes"] = list(supersedes)
    return spec


class ClassroomEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="classroom-test-"))
        self.store = ClassroomStore.init(self.root / "guide")
        self.future = deadline_from_now(120)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def seed_green_lane(
        self,
        *,
        screen_id="SCR1",
        visit_id="VIS1",
        class_id="C1",
        deadline=None,
        handoff_id="HO1",
        segments=None,
        signoff_id="SO1",
        page_chars=40,
        full_screen_chars=None,
    ):
        if not self.store._path("manifests", "PM-G").exists():
            self.store.issue_manifest(green_spec())
        self.store.add_screen(
            screen_id, name="测试屏", page_chars=page_chars,
            full_screen_chars=full_screen_chars if full_screen_chars is not None else page_chars,
        )
        self.store.add_visitor(
            visit_id, class_id=class_id, practice_deadline=deadline or self.future
        )
        if segments is None:
            segments = [
                {"segment_id": "SEG1", "order": 1, "text": LIGHT},
                {"segment_id": "SEG2", "order": 2, "text": GREEN},
            ]
        self.store.record_handoff(
            screen_id=screen_id, manifest_id="PM-G", handoff_id=handoff_id, segments=segments
        )
        if signoff_id:
            self.store.record_signoff(handoff_id, signoff_id=signoff_id)

    def read_all(self, session_id: str) -> None:
        self.store.confirm_segment_read(session_id, "SEG1", pages_seen=1)
        self.store.confirm_segment_read(session_id, "SEG2", pages_seen=1)

    def test_seal_detects_tampered_manifest(self) -> None:
        manifest = self.store.issue_manifest(green_spec())
        self.assertTrue(verify_seal(manifest))
        manifest["instructions"][0]["segments"][0]["text"] = "被篡改"
        self.assertFalse(verify_seal(manifest))

    def test_happy_path_issues_one_sealed_receipt_with_provenance(self) -> None:
        self.seed_green_lane()
        session = self.store.start_session(screen_id="SCR1", visit_id="VIS1", session_id="SES1")
        self.assertEqual(session["handoff_id"], "HO1")
        view = self.store.open_segment("SES1", "SEG1")
        self.assertFalse(view["display"]["is_complete_instruction"])
        self.assertIn("第 1 段", view["display"]["hint"])
        self.assertNotIn(GREEN, json.dumps(view, ensure_ascii=False))

        with self.assertRaises(ClassroomBlocked):
            self.store.confirm_segment_read("SES1", "SEG2")  # order enforced
        self.read_all("SES1")
        complete = self.store.complete_session("SES1")
        self.assertEqual(complete["status"], "complete")
        credential = complete["credential"]
        self.assertTrue(verify_named_seal(credential, "credential_seal"))

        result = self.store.issue_pass_receipt(credential_id=credential["credential_id"])
        self.assertEqual(result["status"], "issued", result)
        receipt = result["receipt"]
        self.assertEqual(receipt["instruction_text"], LIGHT + GREEN)
        self.assertEqual(receipt["handoff_id"], "HO1")
        self.assertTrue(all(s["source_handoff_id"] == "HO1" for s in receipt["segments"]))
        self.assertTrue(all(s["source_signoff_id"] == "SO1" for s in receipt["segments"]))
        self.assertTrue(verify_named_seal(receipt, "receipt_seal"))

        again = self.store.issue_pass_receipt(credential_id=credential["credential_id"])
        self.assertEqual(again["status"], "already-issued")
        self.assertEqual(again["receipt"]["receipt_id"], receipt["receipt_id"])
        self.assertEqual(len(self.store.list_receipts(visit_id="VIS1")), 1)

    def test_missing_segment_withholds_and_audit_attributes_provenance(self) -> None:
        self.seed_green_lane(
            screen_id="SCR-ONE", visit_id="VIS-ONE", handoff_id="HO-ONE", signoff_id="SO-ONE",
            segments=[{"segment_id": "SEG1", "order": 1, "text": LIGHT}],
        )
        session = self.store.start_session(screen_id="SCR-ONE", visit_id="VIS-ONE", session_id="SES-ONE")
        self.assertTrue(any(s["segment_id"] == "SEG2" and not s["delivered"] for s in session["bundle"]["segments"]))
        self.store.confirm_segment_read("SES-ONE", "SEG1")
        complete = self.store.complete_session("SES-ONE")
        self.assertEqual(complete["status"], "incomplete")
        self.assertEqual(complete["code"], "missing-segments")

        result = self.store.issue_pass_receipt(session_id="SES-ONE")
        self.assertEqual(result["status"], "withheld")
        codes = {r["code"] for r in result["reasons"]}
        self.assertIn("missing-segments", codes)
        self.assertIsNone(self.store._existing_receipt("VIS-ONE", "INSTR-G"))

        audit = self.store.audit_screen("SCR-ONE")
        instr = audit["instructions"][0]
        self.assertFalse(instr["assembly_complete"])
        self.assertEqual(instr["missing_segments"], ["SEG2"])
        rows = {r["segment_id"]: r for r in instr["segments"]}
        self.assertTrue(rows["SEG1"]["complete_readable"])
        self.assertEqual(rows["SEG1"]["source"]["handoff_id"], "HO-ONE")
        self.assertEqual(rows["SEG1"]["source"]["signoff_id"], "SO-ONE")
        self.assertFalse(rows["SEG2"]["complete_readable"])

    def test_unauthorized_class_is_held_even_after_full_read(self) -> None:
        self.seed_green_lane(class_id="C9Z", visit_id="VIS-DENY")
        # The seeded visitor is C9Z while the manifest only authorizes C1/C2.
        session = self.store.start_session(screen_id="SCR1", visit_id="VIS-DENY")
        self.read_all(session["session_id"])
        complete = self.store.complete_session(session["session_id"])
        result = self.store.issue_pass_receipt(credential_id=complete["credential"]["credential_id"])
        self.assertEqual(result["status"], "withheld")
        self.assertIn("class-not-authorized", {r["code"] for r in result["reasons"]})
        self.assertIsNone(self.store._existing_receipt("VIS-DENY", "INSTR-G"))

    def test_deadline_boundary_and_expiry(self) -> None:
        near_deadline = (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat(timespec="seconds")
        self.seed_green_lane(visit_id="VIS-EDGE", deadline=near_deadline)
        session = self.store.start_session(screen_id="SCR1", visit_id="VIS-EDGE", session_id="SES-EDGE")
        self.read_all("SES-EDGE")
        cred = self.store.complete_session("SES-EDGE")["credential"]
        ok_at = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(timespec="seconds")
        result_ok = self.store.issue_pass_receipt(credential_id=cred["credential_id"], at=ok_at)
        self.assertEqual(result_ok["status"], "issued", result_ok.get("reasons"))

        expired_deadline = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
        self.seed_green_lane(screen_id="SCR-LATE", visit_id="VIS-LATE", deadline=expired_deadline,
                             handoff_id="HO-LATE", signoff_id="SO-LATE")
        session2 = self.store.start_session(screen_id="SCR-LATE", visit_id="VIS-LATE", session_id="SES-LATE")
        self.read_all(session2["session_id"])
        cred2 = self.store.complete_session("SES-LATE")["credential"]
        result_late = self.store.issue_pass_receipt(credential_id=cred2["credential_id"])
        self.assertEqual(result_late["status"], "withheld")
        self.assertIn("practice-deadline-expired", {r["code"] for r in result_late["reasons"]})

    def test_revoked_manifest_blocks_issuance(self) -> None:
        self.seed_green_lane()
        session = self.store.start_session(screen_id="SCR1", visit_id="VIS1", session_id="SES-RV")
        self.read_all("SES-RV")
        cred = self.store.complete_session("SES-RV")["credential"]
        self.store.revoke_manifest("PM-G", reason="馆方撤签")
        result = self.store.issue_pass_receipt(credential_id=cred["credential_id"])
        self.assertEqual(result["status"], "withheld")
        self.assertIn("instruction-not-applicable", {r["code"] for r in result["reasons"]})

    def test_same_position_replacement_is_not_spliced_into_receipt(self) -> None:
        self.store.issue_manifest(green_spec(manifest_id="PM-S"))
        self.store.add_screen("SCR-SP", name="换段屏")
        self.store.add_visitor("VIS-SP", class_id="C1", practice_deadline=self.future)
        self.store.record_handoff(
            screen_id="SCR-SP", manifest_id="PM-S", handoff_id="HO-A",
            segments=[{"segment_id": "SEG1", "order": 1, "text": LIGHT},
                      {"segment_id": "SEG2", "order": 2, "text": GREEN}],
        )
        self.store.record_signoff("HO-A", signoff_id="SO-A")
        session = self.store.start_session(screen_id="SCR-SP", visit_id="VIS-SP", session_id="SES-SP")
        self.store.confirm_segment_read("SES-SP", "SEG1")

        # After the first read, a new signed version replaces the same-position
        # segment (new text and updated on-screen code).
        self.store.issue_manifest({
            "manifest_id": "PM-S2", "revision": 2, "signer": "museum-guidance",
            "supersedes": ["PM-S"], "authorized_classes": ["C1"],
            "instructions": [{"instruction_id": "INSTR-G", "segments": [
                {"segment_id": "SEG1", "order": 1, "text": STOP_V2},
                {"segment_id": "SEG2", "order": 2, "text": GREEN}]}],
        })
        self.store.record_handoff(
            screen_id="SCR-SP", manifest_id="PM-S2", handoff_id="HO-B", replaces=["HO-A"],
            segments=[{"segment_id": "SEG1", "order": 1, "text": STOP_V2, "code": "SEG1@v2"},
                      {"segment_id": "SEG2", "order": 2, "text": GREEN}],
        )
        self.store.record_signoff("HO-B", signoff_id="SO-B")

        recon = self.store.resume_session("SES-SP")["reconciliation"]
        self.assertEqual(recon["bundle_status"], "changed")
        self.assertIn("SEG1", recon["stale_reads"])

        stale_issue = self.store.issue_pass_receipt(session_id="SES-SP")
        self.assertEqual(stale_issue["status"], "withheld")
        self.assertIn("credential-not-current", {r["code"] for r in stale_issue["reasons"]})
        self.assertIsNone(self.store._existing_receipt("VIS-SP", "INSTR-G"))

        self.store.refresh_session("SES-SP")
        self.store.confirm_segment_read("SES-SP", "SEG1", pages_seen=1)
        self.store.confirm_segment_read("SES-SP", "SEG2", pages_seen=1)
        complete = self.store.complete_session("SES-SP")
        self.assertEqual(complete["status"], "complete", complete)
        issued = self.store.issue_pass_receipt(credential_id=complete["credential"]["credential_id"])
        self.assertEqual(issued["status"], "issued", issued.get("reasons"))
        receipt = issued["receipt"]
        blob = json.dumps(receipt, ensure_ascii=False)
        self.assertEqual(receipt["instruction_text"], STOP_V2 + GREEN)
        self.assertNotIn(LIGHT, blob)
        self.assertNotIn("HO-A", blob)
        self.assertEqual(receipt["handoff_id"], "HO-B")
        self.assertTrue(all(s["source_handoff_id"] == "HO-B" for s in receipt["segments"]))
        self.assertEqual(len(self.store.list_receipts(visit_id="VIS-SP")), 1)

    def test_completed_credential_becomes_stale_after_new_handoff(self) -> None:
        self.seed_green_lane(screen_id="SCR-ST", visit_id="VIS-ST", handoff_id="HO-OLD")
        session = self.store.start_session(screen_id="SCR-ST", visit_id="VIS-ST", session_id="SES-ST")
        self.read_all("SES-ST")
        cred = self.store.complete_session("SES-ST")["credential"]
        first = self.store.issue_pass_receipt(credential_id=cred["credential_id"])
        self.assertEqual(first["status"], "issued")

        # A new same-content handoff record is delivered (re-delivery) -> still current
        # because signed bytes/hashes are identical; then a changed replacement arrives.
        self.store.issue_manifest(green_spec(manifest_id="PM-G2", revision=2, supersedes=["PM-G"]))
        self.store.record_handoff(
            screen_id="SCR-ST", manifest_id="PM-G2", handoff_id="HO-NEW",
            segments=[{"segment_id": "SEG1", "order": 1, "text": "红灯勿动"},
                      {"segment_id": "SEG2", "order": 2, "text": GREEN}],
        )
        stale = self.store.issue_pass_receipt(credential_id=cred["credential_id"])
        self.assertEqual(stale["status"], "withheld")
        self.assertIn("credential-not-current", {r["code"] for r in stale["reasons"]})

    def test_audit_chain_excludes_withdrawn_replacement_from_final(self) -> None:
        self.seed_green_lane(screen_id="SCR-A", visit_id="VIS-A")
        self.store.record_handoff(
            screen_id="SCR-A", manifest_id="PM-G", handoff_id="HO-MID", replaces=["HO1"],
            segments=[{"segment_id": "SEG1", "order": 1, "text": LIGHT},
                      {"segment_id": "SEG2", "order": 2, "text": "被撤替换句"}],
        )
        self.store.record_signoff("HO-MID", signoff_id="SO-MID")
        self.store.withdraw_handoff("HO-MID", reason="撤下")
        self.store.record_handoff(
            screen_id="SCR-A", manifest_id="PM-G", handoff_id="HO-FINAL", replaces=["HO-MID"],
            segments=[{"segment_id": "SEG1", "order": 1, "text": LIGHT},
                      {"segment_id": "SEG2", "order": 2, "text": GREEN}],
        )
        self.store.record_signoff("HO-FINAL", signoff_id="SO-FINAL")
        audit = self.store.audit_screen("SCR-A")
        self.assertEqual(audit["effective_handoff_id"], "HO-FINAL")
        instr = audit["instructions"][0]
        self.assertTrue(instr["all_complete_readable"])
        row2 = next(r for r in instr["segments"] if r["segment_id"] == "SEG2")
        self.assertEqual(row2["source"]["handoff_id"], "HO-FINAL")
        self.assertEqual(row2["also_in_withdrawn_handoffs"], ["HO-MID"])
        self.assertNotEqual(row2["delivered_text"], "被撤替换句")

    def test_reopen_store_retains_read_progress_after_reconnect(self) -> None:
        self.seed_green_lane(screen_id="SCR-R", visit_id="VIS-R")
        self.store.start_session(screen_id="SCR-R", visit_id="VIS-R", session_id="SES-R")
        self.store.confirm_segment_read("SES-R", "SEG1")
        reopened = ClassroomStore(self.root / "guide")
        recon = reopened.resume_session("SES-R")["reconciliation"]
        self.assertEqual(recon["bundle_status"], "current")
        self.assertEqual(list(reopened.get_session("SES-R")["reads"].keys()), ["SEG1"])
        reopened.confirm_segment_read("SES-R", "SEG2")
        complete = reopened.complete_session("SES-R")
        self.assertEqual(complete["status"], "complete")
        issued = reopened.issue_pass_receipt(credential_id=complete["credential"]["credential_id"])
        self.assertEqual(issued["status"], "issued")

    def test_small_screen_capacity_gate_distinguishes_modes(self) -> None:
        manifest = self.store.issue_manifest(green_spec())
        small = self.store.add_screen(
            "SCR-S", name="两页小屏", page_chars=5, max_pages=2, full_screen_chars=8
        )
        cap = capacity_report(small, manifest["instructions"][0])
        self.assertEqual(cap["assembled_chars"], 9)
        self.assertFalse(cap["assembled_one_screen_fits"])  # mode A must wait
        self.assertTrue(cap["segmented_reader_feasible"])    # mode B works

    def test_external_export_is_class_scoped_and_scan_clean(self) -> None:
        self.seed_green_lane(class_id="C1")
        session = self.store.start_session(screen_id="SCR1", visit_id="VIS1")
        self.read_all(session["session_id"])
        cred = self.store.complete_session(session["session_id"])["credential"]
        self.store.issue_pass_receipt(credential_id=cred["credential_id"])
        out = self.root / "external"
        bundle = self.store.export_external("C1", out / "C1.json")
        text = (out / "C1.json").read_text(encoding="utf-8")
        self.assertEqual(bundle["class_id"], "C1")
        self.assertTrue(all(p["manifest_id"] == "PM-G" for p in bundle["authorized_prompts"]))
        self.assertTrue(all(r["class_id"] == "C1" for r in bundle["practice_receipts"]))
        self.assertNotIn("C9Z", text)
        findings = scan_for_leaks([out], ["CANARY-教室外部扫描"])
        self.assertEqual(findings, [])


class ClassroomCLITests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="classroom-cli-test-"))
        self.cli_root = self.root / "guide"
        self.spec = self.root / "manifest.json"
        self.spec.write_text(json.dumps(green_spec(), ensure_ascii=False), encoding="utf-8")
        self.deadline = deadline_from_now(120)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def run_cli(self, *argv: str) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = classroom_cli_main(list(argv))
        return code, buf.getvalue()

    def test_cli_full_flow_and_withhold_exit_code(self) -> None:
        code, _ = self.run_cli("init", "--root", str(self.cli_root))
        self.assertEqual(code, 0)
        code, out = self.run_cli("manifest-issue", "--root", str(self.cli_root),
                                 "--spec", str(self.spec), "--manifest-id", "PM-G")
        self.assertEqual(code, 0, out)
        code, _ = self.run_cli("screen-add", "--root", str(self.cli_root),
                               "--screen-id", "SCR1", "--name", "CLI屏")
        self.assertEqual(code, 0)
        code, _ = self.run_cli("visitor-add", "--root", str(self.cli_root),
                               "--visit-id", "VIS1", "--class", "C1", "--deadline", self.deadline)
        self.assertEqual(code, 0)
        code, out = self.run_cli(
            "handoff-add", "--root", str(self.cli_root), "--screen", "SCR1", "--manifest", "PM-G",
            "--handoff-id", "HO1",
            "--segment", f"SEG1@1={LIGHT}", "--segment", f"SEG2@2={GREEN}",
        )
        self.assertEqual(code, 0, out)
        code, _ = self.run_cli("signoff-add", "--root", str(self.cli_root), "--handoff", "HO1")
        self.assertEqual(code, 0)
        code, _ = self.run_cli("session-start", "--root", str(self.cli_root),
                               "--screen", "SCR1", "--visit", "VIS1", "--session-id", "SES1")
        self.assertEqual(code, 0)
        code, _ = self.run_cli("segment-open", "--root", str(self.cli_root),
                               "--session", "SES1", "--segment", "SEG1")
        self.assertEqual(code, 0)
        code, _ = self.run_cli("segment-read", "--root", str(self.cli_root),
                               "--session", "SES1", "--segment", "SEG1")
        self.assertEqual(code, 0)
        code, _ = self.run_cli("segment-read", "--root", str(self.cli_root),
                               "--session", "SES1", "--segment", "SEG2")
        self.assertEqual(code, 0)
        code, out = self.run_cli("session-complete", "--root", str(self.cli_root), "--session", "SES1")
        self.assertEqual(code, 0, out)
        cred = json.loads(out)["credential"]["credential_id"]
        code, out = self.run_cli("issue", "--root", str(self.cli_root), "--credential", cred)
        self.assertEqual(code, 0, out)
        issued = json.loads(out)
        self.assertEqual(issued["status"], "issued")
        self.assertTrue((self.cli_root / "receipts" / f"{issued['receipt']['receipt_id']}.json").exists())

        # Unauthorized class via CLI -> exit 4 and a withheld payload.
        self.run_cli("visitor-add", "--root", str(self.cli_root),
                     "--visit-id", "VIS-DENY", "--class", "C9Z", "--deadline", self.deadline)
        self.run_cli("session-start", "--root", str(self.cli_root),
                     "--screen", "SCR1", "--visit", "VIS-DENY", "--session-id", "SES-DENY")
        self.run_cli("segment-read", "--root", str(self.cli_root), "--session", "SES-DENY", "--segment", "SEG1")
        self.run_cli("segment-read", "--root", str(self.cli_root), "--session", "SES-DENY", "--segment", "SEG2")
        code, out = self.run_cli("session-complete", "--root", str(self.cli_root), "--session", "SES-DENY")
        self.assertEqual(code, 0)
        deny_cred = json.loads(out)["credential"]["credential_id"]
        code, out = self.run_cli("issue", "--root", str(self.cli_root), "--credential", deny_cred)
        self.assertEqual(code, 4)
        self.assertEqual(json.loads(out)["status"], "withheld")


class ClassroomHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="classroom-http-test-"))
        self.store = ClassroomStore.init(self.root / "guide")
        self.store.issue_manifest(green_spec())
        self.store.add_screen("SCR1", name="HTTP屏", page_chars=40)
        self.store.add_visitor("VIS1", class_id="C1", practice_deadline=deadline_from_now(120))
        self.store.record_handoff(
            screen_id="SCR1", manifest_id="PM-G", handoff_id="HO1",
            segments=[{"segment_id": "SEG1", "order": 1, "text": LIGHT},
                      {"segment_id": "SEG2", "order": 2, "text": GREEN}],
        )
        self.store.record_signoff("HO1", signoff_id="SO1")
        self.httpd, self.thread = start_server(self.store, host="127.0.0.1", port=0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self) -> None:
        stop_server(self.httpd, self.thread)
        shutil.rmtree(self.root, ignore_errors=True)

    def post(self, path: str, body: dict):
        req = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())

    def get(self, path: str):
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())

    def test_html_served_and_full_reader_flow_over_http(self) -> None:
        with urllib.request.urlopen(self.base + "/", timeout=10) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("可折返", html)
        self.assertIn("通行", html)
        status, state = self.get("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["screens"][0]["screen_id"], "SCR1")

        _, created = self.post("/api/sessions", {"screen_id": "SCR1", "visit_id": "VIS1"})
        sid = created["session"]["session_id"]
        _, op = self.post(f"/api/sessions/{sid}/open", {"segment_id": "SEG1"})
        self.assertIn("第 1 段", op["view"]["display"]["hint"])
        self.post(f"/api/sessions/{sid}/read", {"segment_id": "SEG1", "pages_seen": 1})
        self.post(f"/api/sessions/{sid}/read", {"segment_id": "SEG2", "pages_seen": 1})
        _, complete = self.post(f"/api/sessions/{sid}/complete", {})
        self.assertEqual(complete["status"], "complete")
        _, issued = self.post("/api/issue", {"session_id": sid})
        self.assertEqual(issued["status"], "issued")
        receipt = issued["receipt"]
        self.assertEqual(receipt["instruction_text"], LIGHT + GREEN)
        # Session-path issuance must still synthesize per-segment provenance.
        self.assertEqual(len(receipt["segments"]), 2)
        self.assertTrue(all(s["source_handoff_id"] == "HO1" and s["source_signoff_id"] == "SO1"
                            for s in receipt["segments"]))
        self.assertTrue(verify_named_seal(receipt, "receipt_seal"))

        # Reconnect endpoint keeps the persisted read.
        _, resumed = self.post(f"/api/sessions/{sid}/resume", {})
        self.assertEqual(resumed["reconciliation"]["bundle_status"], "current")


if __name__ == "__main__":
    unittest.main()
