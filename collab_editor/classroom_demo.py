"""Executable proof of the classroom prompt / pass-receipt rules.

The scenario is the committee walkthrough plus every worked example from the
task brief:

1. Two segments ``灯亮请等`` + ``到绿牌才进`` on an authorized class screen,
   read completely -> one synthesized pass receipt.
2. Only ``灯亮请等`` actually delivered -> missing segment -> receipt held.
3. Two segments delivered but the visitor's class is not authorized -> held.
4. A same-position subtitle replacement arrives after the first read; the final
   receipt must not splice the two bundle versions.

And the three committee conditions for the chosen segmented-rewind interface:
ordinary screen, two-page small screen with ample deadline, and mid-session
state loss / reconnect.  The HTTP layer is exercised over real sockets too.
"""
from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .classroom import (
    ClassroomBlocked,
    ClassroomStore,
    audit_markdown,
    capacity_report,
    utc_now,
    utc_now_dt,
    verify_named_seal,
    verify_seal,
)
from .classroom_web import start_server, stop_server
from .privacy import scan_for_leaks
from .workspace import Workspace

LIGHT = "灯亮请等"
GREEN = "到绿牌才进"
REPLACED_GREEN = "见绿牌再走"
REPLACED_LIGHT_V2 = "红灯勿动"

OLD_ROUND_AT = datetime(2026, 10, 30, 10, 0, tzinfo=timezone.utc)
OLD_DEADLINE = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _http(base: str, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def run_classroom_demo(root: Path) -> Dict[str, Any]:
    root = Path(root)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    store = ClassroomStore.init(root / "guide")

    checks: List[Dict[str, Any]] = []
    fatal: Optional[str] = None

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            raise AssertionError(name if detail is None else f"{name}: {detail}")

    receipts_summary: List[str] = []
    http_summary: Dict[str, Any] = {}

    try:
        # ---- 0. Ordinary subtitle publishing flow still works alongside. ----
        sub_dir = root / "subtitle" / "museum"
        sub_ws = Workspace.init(
            sub_dir, role="museum", author="museum", anchors=[("SUB1", "展场普通字幕原发布句。")]
        )
        sub_packet_path = root / "subtitle" / "ordinary-packet.json"
        sub_packet = sub_ws.push(sub_packet_path)
        check(
            "普通字幕原发布流程仍可运行（init/push）",
            Workspace(sub_dir).public_text().strip() == "展场普通字幕原发布句。",
            sub_packet["packet_id"],
        )

        # ---- 1. Museum signed manifest: named segments +合看 grouping + classes. ----
        pm_green = store.issue_manifest(
            {
                "manifest_id": "PM-GREEN",
                "revision": 1,
                "signer": "museum-guidance",
                "trial": True,
                "author_note": "任课人自拟试用数据：展场绿牌练习句",
                "authorized_classes": ["C3A", "C3B"],
                "instructions": [
                    {
                        "instruction_id": "INSTR-GREEN",
                        "title": "绿牌通行句",
                        "join": "",
                        "segments": [
                            {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                            {"segment_id": "SEG-GREEN", "order": 2, "text": GREEN},
                        ],
                    }
                ],
            }
        )
        check("签件带馆方封印且可校验", pm_green["seal"].startswith("sha256:") and verify_seal(pm_green))

        pm_splice = store.issue_manifest(
            {
                "manifest_id": "PM-SPLICE",
                "revision": 1,
                "signer": "museum-guidance",
                "authorized_classes": ["C3A"],
                "instructions": [
                    {
                        "instruction_id": "INSTR-SPLICE",
                        "title": "同位置换段验证句",
                        "segments": [
                            {"segment_id": "SP1", "order": 1, "text": LIGHT},
                            {"segment_id": "SP2", "order": 2, "text": GREEN},
                        ],
                    }
                ],
            }
        )
        pm_rev = store.issue_manifest(
            {
                "manifest_id": "PM-REV",
                "revision": 1,
                "signer": "museum-guidance",
                "authorized_classes": ["C3A"],
                "instructions": [
                    {
                        "instruction_id": "INSTR-REV",
                        "title": "将被撤签的提示",
                        "segments": [
                            {"segment_id": "RV-1", "order": 1, "text": "请先确认警铃"},
                            {"segment_id": "RV-2", "order": 2, "text": "再沿灯带前行"},
                        ],
                    }
                ],
            }
        )

        # ---- 2. Screens with the capacity fact (small screen = two pages). ----
        store.add_screen("SCR-MAIN", name="导览台普通屏", kind="ordinary", page_chars=40, full_screen_chars=40)
        store.add_screen(
            "SCR-SMALL", name="仅能两页展示小屏", kind="small-two-page",
            page_chars=5, max_pages=2, full_screen_chars=8,
        )
        store.add_screen("SCR-RESUME", name="重连工况屏", kind="ordinary", page_chars=40)
        store.add_screen("SCR-ONLY1", name="只送达一段的屏", kind="ordinary", page_chars=40)
        store.add_screen("SCR-REV", name="撤签工况屏", kind="ordinary", page_chars=40)
        store.add_screen("SCR-SPLICE", name="换段工况屏", kind="ordinary", page_chars=40)
        store.add_screen("SCR-OLD", name="旧场屏", kind="ordinary", page_chars=40)
        store.add_screen("SCR-NEW", name="新轮场屏", kind="ordinary", page_chars=40)
        check("屏台档案齐备", len(store.list_screens()) == 8)

        # ---- 3. Visitors: authorized class + practice deadline. ----
        def deadline_hours(hours: float) -> str:
            return _iso(utc_now_dt() + timedelta(hours=hours))

        store.add_visitor("VIS-MAIN", class_id="C3A", practice_deadline=deadline_hours(2), label="第三练习组", round_id="R-MAIN")
        store.add_visitor("VIS-SMALL", class_id="C3B", practice_deadline=deadline_hours(3), label="小屏练习组", round_id="R-SMALL")
        store.add_visitor("VIS-RESUME", class_id="C3A", practice_deadline=deadline_hours(2), label="重连练习组")
        store.add_visitor("VIS-ONLY", class_id="C3A", practice_deadline=deadline_hours(2), label="缺段练习组")
        store.add_visitor("VIS-DENY", class_id="C9Z", practice_deadline=deadline_hours(2), label="预约表归到许可外的组")
        store.add_visitor("VIS-LATE", class_id="C3A", practice_deadline=_iso(utc_now_dt() - timedelta(minutes=10)), label="超时组")
        store.add_visitor("VIS-REV", class_id="C3A", practice_deadline=deadline_hours(2), label="撤签工况组")
        store.add_visitor("VIS-SPLICE", class_id="C3A", practice_deadline=deadline_hours(2), label="换段验证组")
        store.add_visitor("VIS-PREV", class_id="C3A", practice_deadline=_iso(OLD_DEADLINE), label="上轮旧场组", round_id="R-OLD-1030")
        store.add_visitor("VIS-NEW", class_id="C3A", practice_deadline=deadline_hours(2), label="新一轮组", round_id="R-NEW-1202")
        store.add_visitor("VIS-HTTP-OK", class_id="C3A", practice_deadline=deadline_hours(2), label="HTTP普通屏组")
        store.add_visitor("VIS-HTTP-SMALL", class_id="C3B", practice_deadline=deadline_hours(3), label="HTTP小屏组")
        store.add_visitor("VIS-HTTP-LOSS", class_id="C3A", practice_deadline=deadline_hours(2), label="HTTP失态组")

        # ---- 4. SCR-MAIN handoff chain: canonical -> withdrawn replacement -> final. ----
        ho1 = store.record_handoff(
            screen_id="SCR-MAIN", manifest_id="PM-GREEN", handoff_id="HO-1001",
            segments=[
                {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                {"segment_id": "SEG-GREEN", "order": 2, "text": GREEN},
            ],
            note="首次完整交稿",
        )
        store.record_signoff("HO-1001", signoff_id="SO-1001", signer="duty-officer-值班员")

        ho2 = store.record_handoff(
            screen_id="SCR-MAIN", manifest_id="PM-GREEN", handoff_id="HO-1002", replaces=["HO-1001"],
            segments=[
                {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                {"segment_id": "SEG-GREEN", "order": 2, "text": REPLACED_GREEN},
            ],
            note="中途替换句（同位置改字）",
        )
        store.record_signoff("HO-1002", signoff_id="SO-1002", signer="duty-officer-值班员",
                             note="替换句曾上屏签收，随后被馆方撤下")
        store.withdraw_handoff("HO-1002", reason=f"馆方撤下中途替换句 {REPLACED_GREEN!r}：未进入最后交接")

        ho3 = store.record_handoff(
            screen_id="SCR-MAIN", manifest_id="PM-GREEN", handoff_id="HO-1003", replaces=["HO-1002"],
            segments=[
                {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                {"segment_id": "SEG-GREEN", "order": 2, "text": GREEN},
            ],
            source_ref={"kind": "collab-public-packet", "path": str(sub_packet_path), "packet_id": sub_packet["packet_id"]},
            note="最后一次有效交接：与签件两段一致",
        )
        store.record_signoff("HO-1003", signoff_id="SO-1003", signer="duty-officer-值班员",
                             note="逐段核屏：两段完整可读，次序与签件一致")
        check("最后交接记录两段且与签件哈希一致", all(s["manifest_match"] for s in ho3["segments"]))

        # Other screens' handoffs.
        store.record_handoff(
            screen_id="SCR-SMALL", manifest_id="PM-GREEN", handoff_id="HO-2001",
            segments=[
                {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                {"segment_id": "SEG-GREEN", "order": 2, "text": GREEN},
            ],
        )
        store.record_signoff("HO-2001", signoff_id="SO-2001")
        store.record_handoff(
            screen_id="SCR-RESUME", manifest_id="PM-GREEN", handoff_id="HO-3001",
            segments=[
                {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                {"segment_id": "SEG-GREEN", "order": 2, "text": GREEN},
            ],
        )
        store.record_signoff("HO-3001", signoff_id="SO-3001")
        store.record_handoff(
            screen_id="SCR-ONLY1", manifest_id="PM-GREEN", handoff_id="HO-5001",
            segments=[{"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT}],
            note="真正送达的只有第一段",
        )
        store.record_signoff("HO-5001", signoff_id="SO-5001")
        store.record_handoff(
            screen_id="SCR-REV", manifest_id="PM-REV", handoff_id="HO-6001",
            segments=[
                {"segment_id": "RV-1", "order": 1, "text": "请先确认警铃"},
                {"segment_id": "RV-2", "order": 2, "text": "再沿灯带前行"},
            ],
        )
        store.record_signoff("HO-6001", signoff_id="SO-6001")
        store.record_handoff(
            screen_id="SCR-SPLICE", manifest_id="PM-SPLICE", handoff_id="HO-4001",
            segments=[
                {"segment_id": "SP1", "order": 1, "text": LIGHT},
                {"segment_id": "SP2", "order": 2, "text": GREEN},
            ],
        )
        store.record_signoff("HO-4001", signoff_id="SO-4001")
        store.record_handoff(
            screen_id="SCR-OLD", manifest_id="PM-GREEN", handoff_id="HO-8001",
            segments=[
                {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                {"segment_id": "SEG-GREEN", "order": 2, "text": GREEN},
            ],
        )
        store.record_signoff("HO-8001", signoff_id="SO-8001")
        store.record_handoff(
            screen_id="SCR-NEW", manifest_id="PM-GREEN", handoff_id="HO-7001",
            segments=[
                {"segment_id": "SEG-LIGHT", "order": 1, "text": LIGHT},
                {"segment_id": "SEG-GREEN", "order": 2, "text": GREEN},
            ],
        )
        store.record_signoff("HO-7001", signoff_id="SO-7001")

        # ---- 5. Duty audit on SCR-MAIN: provenance + withdrawn exclusion. ----
        audit_main = store.audit_screen("SCR-MAIN")
        check("值班核查定位当前有效交接 HO-1003", audit_main["effective_handoff_id"] == "HO-1003")
        chain_ids = [c["handoff_id"] for c in audit_main["chain"]]
        check("交接链保留三份旧交稿", chain_ids == ["HO-1001", "HO-1002", "HO-1003"], chain_ids)
        chain_by_id = {c["handoff_id"]: c for c in audit_main["chain"]}
        check("HO-1002 标记为已撤下且非当前有效",
              chain_by_id["HO-1002"]["withdrawn"] and not chain_by_id["HO-1002"]["is_effective"])
        check("HO-1003 标记为当前有效", chain_by_id["HO-1003"]["is_effective"])
        instr_main = audit_main["instructions"][0]
        check("SCR-MAIN 整句组装完整且两段全部完整可读",
              instr_main["assembly_complete"] and instr_main["all_complete_readable"],
              {"missing": instr_main["missing_segments"], "unreadable": instr_main["unreadable_segments"]})
        rows_main = {r["segment_id"]: r for r in instr_main["segments"]}
        for sid in ("SEG-LIGHT", "SEG-GREEN"):
            row = rows_main[sid]
            check(f"{sid} 确已完整可读且来自 HO-1003/SO-1003",
                  row["complete_readable"] and row["source"]["handoff_id"] == "HO-1003"
                  and row["source"]["signoff_id"] == "SO-1003", row["source"])
        check("SEG-GREEN 记录其亦见于已撤下 HO-1002 但不计入最后交接",
              rows_main["SEG-GREEN"]["also_in_withdrawn_handoffs"] == ["HO-1002"])
        audit_md = audit_markdown(audit_main)
        (root / "AUDIT-SCR-MAIN.md").write_text(audit_md, encoding="utf-8")
        check("核查报告文本说明撤下替换不计入最后交接", "不计入最后交接" in audit_md and REPLACED_GREEN in audit_md)

        # ---- 6. Example 1 + condition 1: ordinary screen happy path. ----
        ses_main = store.start_session(screen_id="SCR-MAIN", visit_id="VIS-MAIN", session_id="SES-MAIN")
        check("会话绑定最后有效交件 HO-1003", ses_main["handoff_id"] == "HO-1003")
        view_light = store.open_segment("SES-MAIN", "SEG-LIGHT")
        check("屏台只出第1段与“尚未读完”说明",
              view_light["segment"]["text"] == LIGHT and "第 1 段" in view_light["display"]["hint"]
              and "尚未读完" in view_light["display"]["hint"]
              and view_light["display"]["is_complete_instruction"] is False,
              view_light["display"])
        check("单段视图不泄露完整第二句", GREEN not in json.dumps(view_light, ensure_ascii=False))
        try:
            store.confirm_segment_read("SES-MAIN", "SEG-GREEN")
            check("未依序读段被拦截", False)
        except ClassroomBlocked as exc:
            check("依序阅读强制：先读第1段", exc.code == "order-out-of-sequence", exc.code)
        read1 = store.confirm_segment_read("SES-MAIN", "SEG-LIGHT")
        check("第1段读凭据绑定 HO-1003 与段哈希",
              read1["read"]["handoff_id"] == "HO-1003" and read1["read"]["text_hash"] == pm_green["instructions"][0]["segments"][0]["text_hash"])
        view_light_again = store.open_segment("SES-MAIN", "SEG-LIGHT")
        check("可折返：重读已读段提示变为已读", "已读" in view_light_again["display"]["hint"])
        early = store.issue_pass_receipt(session_id="SES-MAIN")
        check("读齐前教具搁下回执（缺凭据/缺段）",
              early["status"] == "withheld"
              and {r["code"] for r in early["reasons"]} >= {"read-complete-credential-missing", "missing-segments"},
              [r["code"] for r in early["reasons"]])
        store.confirm_segment_read("SES-MAIN", "SEG-GREEN")
        comp_main = store.complete_session("SES-MAIN")
        check("当前界面生成读毕凭据", comp_main["status"] == "complete" and comp_main["credential"]["all_segments_read"])
        iss_main = store.issue_pass_receipt(credential_id=comp_main["credential"]["credential_id"])
        check("合法班完整读完 -> 出具通行回执", iss_main["status"] == "issued", iss_main.get("reasons"))
        rc_main = iss_main["receipt"]
        receipts_summary.append(rc_main["receipt_id"])
        check("回执合成整句为两段按序拼接", rc_main["instruction_text"] == LIGHT + GREEN, rc_main["instruction_text"])
        check("回执全部段来自 HO-1003", all(s["source_handoff_id"] == "HO-1003" for s in rc_main["segments"]))
        check("回执带签件/交件封印锚点", rc_main["manifest_seal"] == pm_green["seal"] and rc_main["handoff_id"] == "HO-1003")
        check("回执自身封印可校验", verify_named_seal(rc_main, "receipt_seal"))
        iss_main_again = store.issue_pass_receipt(credential_id=comp_main["credential"]["credential_id"])
        check("同组本轮只出具一次（幂等返回同一回执）",
              iss_main_again["status"] == "already-issued" and iss_main_again["receipt"]["receipt_id"] == rc_main["receipt_id"])
        check("VIS-MAIN 名下只有一张回执", len(store.list_receipts(visit_id="VIS-MAIN")) == 1)

        # ---- 7. Condition 2: small two-page screen, deadline ample -> segmented UI works. ----
        small_screen = store.get_screen("SCR-SMALL")
        cap = capacity_report(small_screen, pm_green["instructions"][0])
        check("小屏整句 9 字超出一屏 8 字容限（方案A需等待整句可容）",
              cap["assembled_chars"] == 9 and cap["assembled_one_screen_fits"] is False, cap)
        check("小屏两段各自一页可由分段界面承载",
              cap["segment_page_counts"] == {"SEG-LIGHT": 1, "SEG-GREEN": 1} and cap["segmented_reader_feasible"])
        ses_small = store.start_session(screen_id="SCR-SMALL", visit_id="VIS-SMALL", session_id="SES-SMALL")
        vs1 = store.open_segment("SES-SMALL", "SEG-LIGHT")
        vs2 = store.open_segment("SES-SMALL", "SEG-GREEN")
        check("小屏分段视图逐段呈现且不组装全句", vs1["segment"]["text"] == LIGHT and vs2["segment"]["text"] == GREEN)
        store.confirm_segment_read("SES-SMALL", "SEG-LIGHT", pages_seen=1)
        store.confirm_segment_read("SES-SMALL", "SEG-GREEN", pages_seen=1)
        comp_small = store.complete_session("SES-SMALL")
        check("小屏依序读齐可生成凭据", comp_small["status"] == "complete")
        iss_small = store.issue_pass_receipt(credential_id=comp_small["credential"]["credential_id"])
        check("两页小屏+截止宽裕 -> 小屏工况出回执", iss_small["status"] == "issued", iss_small.get("reasons"))
        check("小屏回执归属 C3B / SCR-SMALL",
              iss_small["receipt"]["class_id"] == "C3B" and iss_small["receipt"]["screen_id"] == "SCR-SMALL")
        receipts_summary.append(iss_small["receipt"]["receipt_id"])

        # ---- 8. Condition 3: mid state loss + reconnect against the same handoff. ----
        ses_res = store.start_session(screen_id="SCR-RESUME", visit_id="VIS-RESUME", session_id="SES-RESUME")
        store.open_segment("SES-RESUME", "SEG-LIGHT")
        store.confirm_segment_read("SES-RESUME", "SEG-LIGHT")
        # A brand-new store instance from disk is a new process / reconnect.
        store = ClassroomStore(root / "guide")
        resumed = store.resume_session("SES-RESUME")
        check("重连复核：已读段仍来自同一份有效交件",
              resumed["reconciliation"]["bundle_status"] == "current"
              and list(resumed["session"]["reads"].keys()) == ["SEG-LIGHT"],
              resumed["reconciliation"])
        store.confirm_segment_read("SES-RESUME", "SEG-GREEN")
        comp_res = store.complete_session("SES-RESUME")
        check("失态恢复后读齐可出凭据", comp_res["status"] == "complete")
        iss_res = store.issue_pass_receipt(credential_id=comp_res["credential"]["credential_id"])
        check("中途失去阅读状态工况 -> 恢复后出回执", iss_res["status"] == "issued", iss_res.get("reasons"))
        receipts_summary.append(iss_res["receipt"]["receipt_id"])
        # From here on use the fresh store instance (counters are authoritative on disk).

        # ---- 9. Example 2: only the first segment really arrived -> withhold. ----
        ses_only = store.start_session(screen_id="SCR-ONLY1", visit_id="VIS-ONLY", session_id="SES-ONLY")
        check("缺段屏会话bundle标明 SEG-GREEN 未送达",
              any(s["segment_id"] == "SEG-GREEN" and not s["delivered"] for s in ses_only["bundle"]["segments"]))
        view_only = store.open_segment("SES-ONLY", "SEG-LIGHT")
        check("仅送达段仍以受控分段呈现（不冒充完整指令）", view_only["segment"]["text"] == LIGHT
              and view_only["display"]["is_complete_instruction"] is False)
        store.confirm_segment_read("SES-ONLY", "SEG-LIGHT")
        comp_only = store.complete_session("SES-ONLY")
        check("缺第二段时当前界面不生成读毕凭据",
              comp_only["status"] == "incomplete" and comp_only["code"] == "missing-segments", comp_only)
        iss_only = store.issue_pass_receipt(session_id="SES-ONLY")
        check("只到“灯亮请等”不能签准入：教具搁下",
              iss_only["status"] == "withheld" and "missing-segments" in {r["code"] for r in iss_only["reasons"]},
              [r["code"] for r in iss_only["reasons"]])
        check("缺段组没有任何回执", store._existing_receipt("VIS-ONLY", "INSTR-GREEN") is None)
        audit_only = store.audit_screen("SCR-ONLY1")
        instr_only = audit_only["instructions"][0]
        rows_only = {r["segment_id"]: r for r in instr_only["segments"]}
        check("SCR-ONLY1 核查：组装不完整且缺 SEG-GREEN",
              instr_only["assembly_complete"] is False and instr_only["missing_segments"] == ["SEG-GREEN"])
        check("SCR-ONLY1 上 SEG-LIGHT 完整可读、来自 HO-5001/SO-5001",
              rows_only["SEG-LIGHT"]["complete_readable"]
              and rows_only["SEG-LIGHT"]["source"]["handoff_id"] == "HO-5001"
              and rows_only["SEG-LIGHT"]["source"]["signoff_id"] == "SO-5001")
        check("SCR-ONLY1 上 SEG-GREEN 不在有效交接中",
              rows_only["SEG-GREEN"]["on_effective_handoff"] is False and rows_only["SEG-GREEN"]["complete_readable"] is False)

        # ---- 10. Example 3: two segments but visitor class outside permission. ----
        ses_deny = store.start_session(screen_id="SCR-MAIN", visit_id="VIS-DENY", session_id="SES-DENY")
        store.confirm_segment_read("SES-DENY", "SEG-LIGHT")
        store.confirm_segment_read("SES-DENY", "SEG-GREEN")
        comp_deny = store.complete_session("SES-DENY")
        iss_deny = store.issue_pass_receipt(credential_id=comp_deny["credential"]["credential_id"])
        check("两段读齐但班别不在许可内 -> 暂缓",
              iss_deny["status"] == "withheld"
              and any(r["code"] == "class-not-authorized" and r["detail"]["class_id"] == "C9Z" for r in iss_deny["reasons"]),
              [r["code"] for r in iss_deny["reasons"]])
        check("许可外组没有回执", store._existing_receipt("VIS-DENY", "INSTR-GREEN") is None)

        # ---- 11. Deadline expiry. ----
        ses_late = store.start_session(screen_id="SCR-MAIN", visit_id="VIS-LATE", session_id="SES-LATE")
        store.confirm_segment_read("SES-LATE", "SEG-LIGHT")
        store.confirm_segment_read("SES-LATE", "SEG-GREEN")
        comp_late = store.complete_session("SES-LATE")
        iss_late = store.issue_pass_receipt(credential_id=comp_late["credential"]["credential_id"])
        check("超过练习截止时刻 -> 回执搁下",
              iss_late["status"] == "withheld"
              and any(r["code"] == "practice-deadline-expired" for r in iss_late["reasons"]),
              [r["code"] for r in iss_late["reasons"]])

        # ---- 12. Instruction revoked by the museum -> not applicable. ----
        ses_rev = store.start_session(screen_id="SCR-REV", visit_id="VIS-REV", session_id="SES-REV")
        store.confirm_segment_read("SES-REV", "RV-1")
        store.confirm_segment_read("SES-REV", "RV-2")
        comp_rev = store.complete_session("SES-REV")
        store.revoke_manifest("PM-REV", reason="馆方撤签该练习提示，当前指令不适用")
        iss_rev = store.issue_pass_receipt(credential_id=comp_rev["credential"]["credential_id"])
        check("签件被撤 -> 当前指令不适用，回执搁下",
              iss_rev["status"] == "withheld"
              and any(r["code"] == "instruction-not-applicable" for r in iss_rev["reasons"]),
              [r["code"] for r in iss_rev["reasons"]])
        check("撤签工况组没有回执", store._existing_receipt("VIS-REV", "INSTR-REV") is None)

        # ---- 13. Example 4: replacement at same position after first read. ----
        ses_sp = store.start_session(screen_id="SCR-SPLICE", visit_id="VIS-SPLICE", session_id="SES-SPLICE")
        sp_view = store.open_segment("SES-SPLICE", "SP1")
        check("换段前第1段是旧文“灯亮请等”", sp_view["segment"]["text"] == LIGHT)
        store.confirm_segment_read("SES-SPLICE", "SP1")

        pm_v2 = store.issue_manifest(
            {
                "manifest_id": "PM-SPLICE-V2",
                "revision": 2,
                "signer": "museum-guidance",
                "supersedes": ["PM-SPLICE"],
                "authorized_classes": ["C3A"],
                "instructions": [
                    {
                        "instruction_id": "INSTR-SPLICE",
                        "title": "同位置换段验证句（新版）",
                        "segments": [
                            {"segment_id": "SP1", "order": 1, "text": REPLACED_LIGHT_V2},
                            {"segment_id": "SP2", "order": 2, "text": GREEN},
                        ],
                    }
                ],
            }
        )
        store.record_handoff(
            screen_id="SCR-SPLICE", manifest_id="PM-SPLICE-V2", handoff_id="HO-4002", replaces=["HO-4001"],
            segments=[
                {"segment_id": "SP1", "order": 1, "text": REPLACED_LIGHT_V2, "code": "SP1@v2"},
                {"segment_id": "SP2", "order": 2, "text": GREEN},
            ],
            note="已读第一段之后另送的同位置替换字幕（段码更新）",
        )
        store.record_signoff("HO-4002", signoff_id="SO-4002")

        recon_sp = store.resume_session("SES-SPLICE")
        check("重连复核发现交件版本变更且旧第1段失效",
              recon_sp["reconciliation"]["bundle_status"] == "changed"
              and "SP1" in recon_sp["reconciliation"]["stale_reads"]
              and recon_sp["reconciliation"]["action"] == "reread-required",
              recon_sp["reconciliation"])
        iss_stale = store.issue_pass_receipt(session_id="SES-SPLICE")
        stale_codes = {r["code"] for r in iss_stale["reasons"]}
        check("旧会话状态下教具拒绝出回执（不拼接两版）",
              iss_stale["status"] == "withheld"
              and {"credential-not-current", "instruction-not-applicable"} <= stale_codes,
              sorted(stale_codes))
        check("拼接尝试没有产生任何回执", store._existing_receipt("VIS-SPLICE", "INSTR-SPLICE") is None)

        refreshed = store.refresh_session("SES-SPLICE")
        check("刷新后会话绑定新交件 HO-4002 且旧读清空",
              refreshed["handoff_id"] == "HO-4002" and refreshed["reads"] == {})
        new_sp1 = store.open_segment("SES-SPLICE", "SP1")
        check("当前界面第1段已是新文/新段码",
              new_sp1["segment"]["text"] == REPLACED_LIGHT_V2 and new_sp1["segment"]["code"] == "SP1@v2")
        store.confirm_segment_read("SES-SPLICE", "SP1")
        store.confirm_segment_read("SES-SPLICE", "SP2")
        comp_sp = store.complete_session("SES-SPLICE")
        check("新版两段依序读齐生成当前凭据", comp_sp["status"] == "complete", comp_sp.get("code"))
        iss_sp = store.issue_pass_receipt(credential_id=comp_sp["credential"]["credential_id"])
        check("换段工况最终出具回执", iss_sp["status"] == "issued", iss_sp.get("reasons"))
        rc_sp = iss_sp["receipt"]
        receipt_blob = json.dumps(rc_sp, ensure_ascii=False)
        check("最终回执整句只用新版：红灯勿动+到绿牌才进",
              rc_sp["instruction_text"] == REPLACED_LIGHT_V2 + GREEN, rc_sp["instruction_text"])
        check("最终回执不包含旧版首句文本", LIGHT not in receipt_blob)
        check("最终回执不引用旧交件 HO-4001（没有拼版本）", "HO-4001" not in receipt_blob)
        check("最终回执所有段来源都是 HO-4002 / PM-SPLICE-V2",
              rc_sp["handoff_id"] == "HO-4002" and rc_sp["manifest_id"] == "PM-SPLICE-V2"
              and all(s["source_handoff_id"] == "HO-4002" and s["source_signoff_id"] == "SO-4002"
                      for s in rc_sp["segments"]))
        check("VIS-SPLICE 最终只有一张纯新版回执", len(store.list_receipts(visit_id="VIS-SPLICE")) == 1)
        receipts_summary.append(rc_sp["receipt_id"])

        # ---- 14. Old round receipt only explains the old session; new round fresh. ----
        ses_old = store.start_session(
            screen_id="SCR-OLD", visit_id="VIS-PREV", session_id="SES-OLD", at=_iso(OLD_ROUND_AT)
        )
        store.confirm_segment_read("SES-OLD", "SEG-LIGHT", at=_iso(OLD_ROUND_AT))
        store.confirm_segment_read("SES-OLD", "SEG-GREEN", at=_iso(OLD_ROUND_AT))
        comp_old = store.complete_session("SES-OLD", at=_iso(OLD_ROUND_AT))
        iss_old = store.issue_pass_receipt(credential_id=comp_old["credential"]["credential_id"], at=_iso(OLD_ROUND_AT))
        check("旧场在其练习时刻可合法出具回执", iss_old["status"] == "issued", iss_old.get("reasons"))
        rc_old = iss_old["receipt"]
        receipts_summary.append(rc_old["receipt_id"])
        check("旧回执带旧轮次/旧时刻", rc_old["round_id"] == "R-OLD-1030" and rc_old["issued_at"].startswith("2026-10-30"))
        iss_old_reuse = store.issue_pass_receipt(credential_id=comp_old["credential"]["credential_id"])
        check("上轮回执/凭据在当前时刻不能再通行（截止已过，只解释旧场）",
              iss_old_reuse["status"] == "withheld"
              and any(r["code"] == "practice-deadline-expired" for r in iss_old_reuse["reasons"]),
              [r["code"] for r in iss_old_reuse["reasons"]])
        ses_new = store.start_session(screen_id="SCR-NEW", visit_id="VIS-NEW", session_id="SES-NEW")
        store.confirm_segment_read("SES-NEW", "SEG-LIGHT")
        store.confirm_segment_read("SES-NEW", "SEG-GREEN")
        comp_new = store.complete_session("SES-NEW")
        iss_new = store.issue_pass_receipt(credential_id=comp_new["credential"]["credential_id"])
        check("新一轮须重新读齐并出具本组新回执", iss_new["status"] == "issued", iss_new.get("reasons"))
        rc_new = iss_new["receipt"]
        receipts_summary.append(rc_new["receipt_id"])
        check("C3A 结单同时保留旧轮与新轮回执但场景区分",
              {r["receipt_id"] for r in store.list_receipts(class_id="C3A")} >= {rc_old["receipt_id"], rc_new["receipt_id"]}
              and rc_old["visit_id"] != rc_new["visit_id"])

        # ---- 15. External trust boundary: only authorized prompt + own receipts. ----
        export_dir = root / "external"
        export_dir.mkdir(parents=True, exist_ok=True)
        export_path = export_dir / "C3A-bundle.json"
        bundle = store.export_external("C3A", export_path)
        export_text = export_path.read_text(encoding="utf-8")
        check("外部导出不含许可外班别 C9Z", "C9Z" not in export_text)
        check("外部导出不含被撤下的中间交接 HO-1002", "HO-1002" not in export_text)
        check("外部导出含授权签件 PM-GREEN 与本组新旧结单",
              "PM-GREEN" in export_text and rc_old["receipt_id"] in export_text and rc_new["receipt_id"] in export_text)
        check("外部导出不含已撤签 PM-REV", "PM-REV" not in export_text)
        findings = scan_for_leaks([export_dir], ["任课人私有旁注特征串-CANARY"])
        check("外部导出通过隐私/内部编号扫描", findings == [], findings)
        (root / "external" / "C3A-view.json").write_text(
            json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        # ---- 16. Real HTTP UI walkthrough of the three committee conditions. ----
        web_store = ClassroomStore(root / "guide")
        httpd, thread = start_server(web_store, host="127.0.0.1", port=0)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/", timeout=15) as resp:
                html = resp.read().decode("utf-8")
            check("浏览器界面为可折返分段阅读（含关键说明与通行门）",
                  "可折返" in html and "第 " in html and "通行" in html and "segment" in html)
            status, state = _http(base, "GET", "/api/state")
            check("HTTP /api/state 列出全部屏与来访者", status == 200 and len(state["screens"]) == 8 and len(state["visitors"]) >= 12)

            # Condition 1 over HTTP: ordinary screen.
            st, created = _http(base, "POST", "/api/sessions", {"screen_id": "SCR-MAIN", "visit_id": "VIS-HTTP-OK"})
            sid1 = created["session"]["session_id"]
            st, op1 = _http(base, "POST", f"/api/sessions/{sid1}/open", {"segment_id": "SEG-LIGHT"})
            check("HTTP普通屏：首段投影为“第 1 段，尚未读完”",
                  st == 200 and "第 1 段" in op1["view"]["display"]["hint"] and op1["view"]["segment"]["text"] == LIGHT)
            _http(base, "POST", f"/api/sessions/{sid1}/read", {"segment_id": "SEG-LIGHT", "pages_seen": 1})
            st, op2 = _http(base, "POST", f"/api/sessions/{sid1}/open", {"segment_id": "SEG-GREEN"})
            check("HTTP普通屏：折返/顺序打开第二段", st == 200 and op2["view"]["segment"]["text"] == GREEN)
            _http(base, "POST", f"/api/sessions/{sid1}/read", {"segment_id": "SEG-GREEN", "pages_seen": 1})
            st, comp1 = _http(base, "POST", f"/api/sessions/{sid1}/complete", {})
            check("HTTP普通屏：当前界面确认读毕", st == 200 and comp1["status"] == "complete")
            st, iss1 = _http(base, "POST", "/api/issue", {"session_id": sid1})
            check("HTTP普通屏工况出回执", st == 200 and iss1["status"] == "issued", iss1.get("reasons"))
            http_summary["ordinary"] = iss1["receipt"]["receipt_id"]
            receipts_summary.append(iss1["receipt"]["receipt_id"])

            # Condition 2 over HTTP: two-page small screen, ample deadline.
            st, created2 = _http(base, "POST", "/api/sessions", {"screen_id": "SCR-SMALL", "visit_id": "VIS-HTTP-SMALL"})
            sid2 = created2["session"]["session_id"]
            for seg in ("SEG-LIGHT", "SEG-GREEN"):
                _http(base, "POST", f"/api/sessions/{sid2}/open", {"segment_id": seg})
                _http(base, "POST", f"/api/sessions/{sid2}/read", {"segment_id": seg, "pages_seen": 1})
            st, comp2 = _http(base, "POST", f"/api/sessions/{sid2}/complete", {})
            st, iss2 = _http(base, "POST", "/api/issue", {"session_id": sid2})
            check("HTTP两页小屏+截止宽裕工况出回执", st == 200 and iss2["status"] == "issued", iss2.get("reasons"))
            st, aud2 = _http(base, "GET", "/api/audit/SCR-SMALL")
            check("HTTP值班核查小屏两段完整可读",
                  st == 200 and aud2["report"]["instructions"][0]["all_complete_readable"])
            http_summary["small-two-page"] = iss2["receipt"]["receipt_id"]
            receipts_summary.append(iss2["receipt"]["receipt_id"])

            # Condition 3 over HTTP: read first segment, lose client state, reconnect.
            st, created3 = _http(base, "POST", "/api/sessions", {"screen_id": "SCR-RESUME", "visit_id": "VIS-HTTP-LOSS"})
            sid3 = created3["session"]["session_id"]
            _http(base, "POST", f"/api/sessions/{sid3}/open", {"segment_id": "SEG-LIGHT"})
            _http(base, "POST", f"/api/sessions/{sid3}/read", {"segment_id": "SEG-LIGHT", "pages_seen": 1})
            # A brand-new client resumes with only the session id (no in-page state).
            st, resumed3 = _http(base, "POST", f"/api/sessions/{sid3}/resume", {})
            check("HTTP失态重连：服务端保留第1段读凭据且复核有效",
                  st == 200 and resumed3["reconciliation"]["bundle_status"] == "current"
                  and "SEG-LIGHT" in resumed3["session"]["reads"])
            _http(base, "POST", f"/api/sessions/{sid3}/open", {"segment_id": "SEG-GREEN"})
            _http(base, "POST", f"/api/sessions/{sid3}/read", {"segment_id": "SEG-GREEN", "pages_seen": 1})
            _http(base, "POST", f"/api/sessions/{sid3}/complete", {})
            st, iss3 = _http(base, "POST", "/api/issue", {"session_id": sid3})
            check("HTTP中途失态工况恢复后出回执", st == 200 and iss3["status"] == "issued", iss3.get("reasons"))
            http_summary["state-loss-reconnect"] = iss3["receipt"]["receipt_id"]
            receipts_summary.append(iss3["receipt"]["receipt_id"])

            # Group records API stays within the trust boundary.
            st, group = _http(base, "GET", "/api/group/C3A")
            check("HTTP本组结单接口只返回 C3A 授权提示与回执",
                  st == 200 and group["bundle"]["class_id"] == "C3A"
                  and all(r["class_id"] == "C3A" for r in group["bundle"]["practice_receipts"]))
        finally:
            stop_server(httpd, thread)

    except AssertionError as exc:
        fatal = str(exc)
    except Exception as exc:  # noqa: BLE001 - report any harness failure cleanly
        fatal = f"{type(exc).__name__}: {exc}"

    final_store = ClassroomStore(root / "guide")
    all_receipts = [r["receipt_id"] for r in final_store.list_receipts()]
    report: Dict[str, Any] = {
        "ok": fatal is None and all(c["ok"] for c in checks),
        "root": str(root),
        "check_count": len(checks),
        "passed": sum(1 for c in checks if c["ok"]),
        "fatal": fatal,
        "checks": checks,
        "receipt_ids": all_receipts,
        "http_three_conditions": http_summary,
        "chosen_display": "segmented-rewind",
        "rule_summary": {
            "success_two_segments_authorized": rc_main["receipt_id"] if "rc_main" in locals() else None,
            "missing_segment_withheld": "WD decisions recorded for SES-ONLY",
            "unauthorized_class_withheld": True,
            "version_splice_not_combined": rc_sp["receipt_id"] if "rc_sp" in locals() else None,
            "old_round_only_explains_old_session": rc_old["receipt_id"] if "rc_old" in locals() else None,
        },
        "generated_at": utc_now(),
    }
    (root / "CLASSROOM-DEMO-REPORT.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    md = [
        "# 教室提示窗口 · 端到端核验报告",
        "",
        f"结果：{'全部通过' if report['ok'] else '存在失败'}（{report['passed']}/{report['check_count']} 项断言）",
        "",
        f"所选显示办法：**可折返的分段阅读界面（segmented-rewind）**。",
        "",
        "## 题目示例对照",
        "",
        f"1. 两段「{LIGHT}」+「{GREEN}」、合法班、读完 -> 回执 `{report['rule_summary']['success_two_segments_authorized']}`。",
        "2. 真正送达只有「灯亮请等」(HO-5001/SO-5001) -> 组装缺段，回执搁下。",
        "3. 两段齐全但预约班 C9Z 不在 PM-GREEN 许可 [C3A,C3B] -> class-not-authorized 搁下。",
        f"4. 读第一段后 HO-4002/PM-SPLICE-V2 更换同位置段（「{REPLACED_LIGHT_V2}」/段码 SP1@v2）-> 旧读复核失效、刷新重读，"
        f"最终回执 `{report['rule_summary']['version_splice_not_combined']}` 纯新版，不含 HO-4001/旧句。",
        "",
        "## 委员三工况（HTTP 实走）",
        "",
        f"- 普通屏 SCR-MAIN：`{http_summary.get('ordinary')}`",
        f"- 仅两页小屏 SCR-SMALL（截止宽裕）：`{http_summary.get('small-two-page')}`",
        f"- 中途失去阅读状态后重连 SCR-RESUME：`{http_summary.get('state-loss-reconnect')}`",
        "",
        "## 断言清单",
        "",
    ]
    for item in checks:
        md.append(f"- {'PASS' if item['ok'] else 'FAIL'}: {item['name']}")
    if fatal:
        md.extend(["", f"**致命中断：{fatal}**"])
    md.extend(["", "## 全部回执", ""] + [f"- `{rid}`" for rid in all_receipts] + [""])
    (root / "CLASSROOM-REPORT.md").write_text("\n".join(md), encoding="utf-8")
    return report
