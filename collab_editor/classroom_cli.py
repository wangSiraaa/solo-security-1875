"""Command-line entry point for the classroom prompt window.

Wired into the main ``collab`` CLI as ``collab classroom ...`` so the classroom
window is reached from the same handoff entry as the ordinary subtitle editor.
All commands print JSON (or the audit Markdown with ``--markdown``).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

from .classroom import (
    ClassroomError,
    ClassroomStore,
    audit_markdown,
    utc_now,
)
from .privacy import safe_json_dumps


def _print(value: Any) -> None:
    print(safe_json_dumps(value), end="")


def _parse_segment_spec(value: str) -> dict:
    """Parse ``SEGMENT_ID@ORDER=TEXT`` (TEXT may contain '=')."""
    if "=" not in value or "@" not in value.split("=", 1)[0]:
        raise argparse.ArgumentTypeError("segment must be SEGMENT_ID@ORDER=TEXT")
    left, text = value.split("=", 1)
    sid, order_text = left.split("@", 1)
    try:
        order = int(order_text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("order must be an integer") from exc
    return {"segment_id": sid, "order": order, "text": text}


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="collab classroom", description="教室提示窗口与合成通行回执")
    sub = parser.add_subparsers(dest="classroom_command", required=True)

    p = sub.add_parser("init", help="initialize a classroom evidence store")
    p.add_argument("--root", required=True)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("manifest-issue", help="seal a museum-issued signed prompt manifest")
    p.add_argument("--root", required=True)
    p.add_argument("--spec", required=True, help="JSON manifest spec (instructor-authored trial data)")
    p.add_argument("--manifest-id")

    p = sub.add_parser("manifest-revoke", help="record museum withdrawal of a signed manifest")
    p.add_argument("--root", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--signer", default="museum-guidance")
    p.add_argument("--at")

    p = sub.add_parser("screen-add", help="register a screen and its display capacity")
    p.add_argument("--root", required=True)
    p.add_argument("--screen-id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--kind", default="ordinary")
    p.add_argument("--page-chars", type=int, default=40)
    p.add_argument("--max-pages", type=int, default=1)
    p.add_argument("--full-screen-chars", type=int)

    p = sub.add_parser("visitor-add", help="register a visitor's authorized class and practice deadline")
    p.add_argument("--root", required=True)
    p.add_argument("--visit-id", required=True)
    p.add_argument("--class", dest="class_id", required=True)
    p.add_argument("--deadline", required=True, help="ISO timestamp")
    p.add_argument("--label")
    p.add_argument("--round-id")

    p = sub.add_parser("handoff-add", help="record what was actually handed to a screen")
    p.add_argument("--root", required=True)
    p.add_argument("--screen", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--handoff-id")
    p.add_argument("--replaces", action="append", default=[])
    p.add_argument("--status", default="delivered", choices=["draft", "delivered", "signed", "withdrawn"])
    p.add_argument("--segment", action="append", default=[], type=_parse_segment_spec)
    p.add_argument("--segments-json", help="JSON list of {segment_id,order,text,code?}")
    p.add_argument("--source-packet", help="existing collab public packet this handoff branches from")
    p.add_argument("--note")
    p.add_argument("--at")

    p = sub.add_parser("handoff-withdraw", help="withdraw a handoff (a mid replacement must not enter the final handoff)")
    p.add_argument("--root", required=True)
    p.add_argument("--handoff", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--at")

    p = sub.add_parser("signoff-add", help="record a screen sign-off of delivered segments")
    p.add_argument("--root", required=True)
    p.add_argument("--handoff", required=True)
    p.add_argument("--signer", default="duty-officer")
    p.add_argument("--signoff-id")
    p.add_argument("--at")
    p.add_argument("--segments-json", help="optional explicit per-segment receipt list")
    p.add_argument("--note")

    p = sub.add_parser("audit", help="duty-officer per-screen segment readability and provenance report")
    p.add_argument("--root", required=True)
    p.add_argument("--screen", required=True)
    p.add_argument("--at")
    p.add_argument("--out", help="write JSON report here")
    p.add_argument("--markdown", help="write Markdown report here and print it")

    p = sub.add_parser("session-start", help="open a segmented reading session bound to the effective bundle")
    p.add_argument("--root", required=True)
    p.add_argument("--screen", required=True)
    p.add_argument("--visit", required=True)
    p.add_argument("--instruction")
    p.add_argument("--session-id")
    p.add_argument("--at")

    p = sub.add_parser("segment-open", help="project one controlled segment (the screen-reader view)")
    p.add_argument("--root", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--segment", required=True)
    p.add_argument("--page", type=int, default=0)

    p = sub.add_parser("segment-read", help="confirm one segment read in order")
    p.add_argument("--root", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--segment", required=True)
    p.add_argument("--pages-seen", type=int)
    p.add_argument("--at")

    p = sub.add_parser("session-resume", help="reconnect reconciliation: verify reads still belong to the valid handoff")
    p.add_argument("--root", required=True)
    p.add_argument("--session", required=True)

    p = sub.add_parser("session-refresh", help="invalidate stale reads and rebind to the current handoff")
    p.add_argument("--root", required=True)
    p.add_argument("--session", required=True)

    p = sub.add_parser("session-complete", help="issue the current-interface read-complete credential")
    p.add_argument("--root", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--at")

    p = sub.add_parser("issue", help="teaching aid: issue the one synthesized pass receipt or withhold")
    p.add_argument("--root", required=True)
    p.add_argument("--credential")
    p.add_argument("--session")
    p.add_argument("--at")
    p.add_argument("--actor", default="teaching-aid")

    p = sub.add_parser("receipt-show", help="show one pass receipt")
    p.add_argument("--root", required=True)
    p.add_argument("--receipt", required=True)

    p = sub.add_parser("group-records", help="the practice receipts belonging to one class group")
    p.add_argument("--root", required=True)
    p.add_argument("--class", dest="class_id", required=True)

    p = sub.add_parser("external-export", help="write the external view: authorized prompts + this group's receipts")
    p.add_argument("--root", required=True)
    p.add_argument("--class", dest="class_id", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--at")

    p = sub.add_parser("serve", help="serve the segmented reader + duty console + group records over HTTP")
    p.add_argument("--root", required=True)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8137)

    p = sub.add_parser("demo", help="run the full classroom rule scenario with assertions")
    p.add_argument("--root", default="classroom-run")

    return parser


def _source_ref(packet_path: Optional[str]) -> Optional[dict]:
    if not packet_path:
        return None
    path = Path(packet_path)
    ref = {"kind": "collab-public-packet", "path": str(path)}
    if path.exists():
        try:
            packet = _load_json(str(path))
            ref["packet_id"] = packet.get("packet_id")
            ref["author"] = packet.get("author")
        except Exception:
            pass
    return ref


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.classroom_command == "demo":
            from .classroom_demo import run_classroom_demo

            report = run_classroom_demo(Path(args.root))
            _print(report)
            return 0 if report.get("ok") else 1

        if args.classroom_command == "serve":
            from .classroom_web import serve_forever

            store = ClassroomStore(args.root)
            serve_forever(store, host=args.host, port=args.port)
            return 0

        if args.classroom_command == "init":
            store = ClassroomStore.init(args.root, force=args.force)
            _print({"status": "initialized", "root": str(store.root), "schema": "classroom-store/v1"})
            return 0

        store = ClassroomStore(args.root)

        if args.classroom_command == "manifest-issue":
            spec = _load_json(args.spec)
            manifest = store.issue_manifest(spec, manifest_id=args.manifest_id)
            _print({"status": "sealed", "manifest_id": manifest["manifest_id"], "seal": manifest["seal"],
                    "instructions": [i["instruction_id"] for i in manifest["instructions"]]})
            return 0

        if args.classroom_command == "manifest-revoke":
            record = store.revoke_manifest(args.manifest, reason=args.reason, signer=args.signer, at=args.at)
            _print({"status": "revoked", **record})
            return 0

        if args.classroom_command == "screen-add":
            screen = store.add_screen(
                args.screen_id, name=args.name, kind=args.kind, page_chars=args.page_chars,
                max_pages=args.max_pages, full_screen_chars=args.full_screen_chars,
            )
            _print({"status": "screen-added", "screen": screen})
            return 0

        if args.classroom_command == "visitor-add":
            visitor = store.add_visitor(
                args.visit_id, class_id=args.class_id, practice_deadline=args.deadline,
                label=args.label, round_id=args.round_id,
            )
            _print({"status": "visitor-added", "visitor": visitor})
            return 0

        if args.classroom_command == "handoff-add":
            segments = list(args.segment)
            if args.segments_json:
                segments.extend(_load_json(args.segments_json))
            if not segments:
                parser.error("handoff-add requires --segment or --segments-json")
            handoff = store.record_handoff(
                screen_id=args.screen, manifest_id=args.manifest, segments=segments,
                handoff_id=args.handoff_id, replaces=args.replaces or None, status=args.status,
                delivered_at=args.at, source_ref=_source_ref(args.source_packet), note=args.note,
            )
            _print({"status": "handoff-recorded", "handoff_id": handoff["handoff_id"],
                    "segments": [s["segment_id"] for s in handoff["segments"]],
                    "manifest_match": [s["manifest_match"] for s in handoff["segments"]]})
            return 0

        if args.classroom_command == "handoff-withdraw":
            handoff = store.withdraw_handoff(args.handoff, reason=args.reason, at=args.at)
            _print({"status": "withdrawn", "handoff_id": handoff["handoff_id"], "reason": handoff["withdraw_reason"]})
            return 0

        if args.classroom_command == "signoff-add":
            receipts = _load_json(args.segments_json) if args.segments_json else None
            signoff = store.record_signoff(
                args.handoff, signer=args.signer, signoff_id=args.signoff_id, signed_at=args.at,
                segment_receipts=receipts, note=args.note,
            )
            _print({"status": "signed", "signoff_id": signoff["signoff_id"],
                    "coverage": [(r["segment_id"], r["readable"], r["complete"]) for r in signoff["segment_receipts"]]})
            return 0

        if args.classroom_command == "audit":
            report = store.audit_screen(args.screen, at=args.at)
            if args.out:
                from .workspace import write_json

                write_json(Path(args.out), report)
            if args.markdown:
                md = audit_markdown(report)
                Path(args.markdown).write_text(md, encoding="utf-8")
                print(md, end="")
            else:
                _print(report)
            return 0

        if args.classroom_command == "session-start":
            session = store.start_session(
                screen_id=args.screen, visit_id=args.visit, instruction_id=args.instruction,
                session_id=args.session_id, at=args.at,
            )
            _print({"status": "session-started", "session_id": session["session_id"],
                    "handoff_id": session["handoff_id"], "bundle_fp": session["bundle_fp"],
                    "segments": [s["segment_id"] for s in session["bundle"]["segments"]]})
            return 0

        if args.classroom_command == "segment-open":
            view = store.open_segment(args.session, args.segment, page=args.page)
            _print(view)
            return 0

        if args.classroom_command == "segment-read":
            result = store.confirm_segment_read(
                args.session, args.segment, pages_seen=args.pages_seen, at=args.at
            )
            _print(result)
            return 0

        if args.classroom_command == "session-resume":
            result = store.resume_session(args.session)
            _print({"session_id": args.session, "reconciliation": result["reconciliation"],
                    "reads": list(result["session"].get("reads", {}).keys()),
                    "status": result["session"]["status"]})
            return 0

        if args.classroom_command == "session-refresh":
            session = store.refresh_session(args.session)
            _print({"status": "refreshed", "session_id": session["session_id"],
                    "handoff_id": session["handoff_id"], "reads": list(session["reads"].keys())})
            return 0

        if args.classroom_command == "session-complete":
            result = store.complete_session(args.session, at=args.at)
            _print(result)
            return 0 if result.get("status") == "complete" else 3

        if args.classroom_command == "issue":
            result = store.issue_pass_receipt(
                credential_id=args.credential, session_id=args.session, at=args.at, actor=args.actor
            )
            _print(result)
            return 0 if result["status"] in {"issued", "already-issued"} else 4

        if args.classroom_command == "receipt-show":
            _print(store.get_receipt(args.receipt))
            return 0

        if args.classroom_command == "group-records":
            _print(store.group_records(args.class_id))
            return 0

        if args.classroom_command == "external-export":
            bundle = store.export_external(args.class_id, args.out, at=args.at)
            _print({"status": "exported", "class_id": args.class_id, "path": str(args.out),
                    "prompts": [p["manifest_id"] for p in bundle["authorized_prompts"]],
                    "receipts": [r["receipt_id"] for r in bundle["practice_receipts"]]})
            return 0

        parser.error(f"unhandled classroom command {args.classroom_command}")
        return 2

    except ClassroomError as exc:
        _print({"ok": False, "error": {"code": exc.code, "message": str(exc), "details": exc.details}})
        return 2
    except (FileExistsError, FileNotFoundError) as exc:
        _print({"ok": False, "error": {"code": "storage-error", "message": str(exc)}})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
