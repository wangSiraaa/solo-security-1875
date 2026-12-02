"""Classroom prompt window and synthesized pass receipts.

This subsystem is branched from the existing subtitle handoff entry
(``collab_editor.workspace``) but keeps its own file-backed evidence chain:

* A *signed prompt manifest* (签件) names the subtitle segments, their order,
  the instruction each group of segments forms when read together, and the
  classes authorized to use it.  The signed document is write-once; later
  withdrawal/supersession is recorded as separate append-only records.
* *Handoffs* (旧交稿) record what was actually sent to each screen, segment by
  segment, with the on-screen segment code and text hash.  *Signoffs* (签收记录)
  evidence which segments were complete and readable on the screen.
* A duty audit reconstructs the effective handoff for a screen and reports, for
  every required segment, whether it is complete-readable and which handoff it
  came from.  Withdrawn replacement handoffs are never folded into the final
  handoff.
* A reading session binds every confirmed segment read to one exact bundle
  (handoff + signed manifest seal + ordered segment hashes).  Reconnect or a
  segment-code replacement is reconciled against the current effective bundle;
  reads from a superseded bundle can never be spliced into the final credential.
* The teaching aid issues at most one *synthesized pass receipt* per
  visit/instruction, and only from a current-interface read-complete
  credential, an authorized class, an unexpired deadline and an applicable
  instruction.  Every other case withholds the receipt with a reason code.

The chosen display method is the rewindable segmented reader
(``segmented-rewind``): the screen shows one controlled segment at a time with
"第 k 段，尚未读完" progress text; the pass control unlocks only after the
ordered reads are complete.  Half segments are never projected as a complete
instruction.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .workspace import atomic_write_text, read_json, write_json

STORE_SCHEMA = "classroom-store/v1"
MANIFEST_SCHEMA = "classroom-signed-manifest/v1"
SCREEN_SCHEMA = "classroom-screen/v1"
VISITOR_SCHEMA = "classroom-visitor/v1"
HANDOFF_SCHEMA = "classroom-handoff/v1"
SIGNOFF_SCHEMA = "classroom-signoff/v1"
SESSION_SCHEMA = "classroom-reading-session/v1"
CREDENTIAL_SCHEMA = "classroom-read-credential/v1"
RECEIPT_SCHEMA = "classroom-pass-receipt/v1"
DECISION_SCHEMA = "classroom-issuance-decision/v1"
REVOCATION_SCHEMA = "classroom-manifest-revocation/v1"
AUDIT_SCHEMA = "classroom-screen-audit/v1"
EXTERNAL_SCHEMA = "classroom-external-view/v1"

READER_MODE = "segmented-rewind"

# Withhold / block reason codes.
MISSING_SEGMENTS = "missing-segments"
CREDENTIAL_MISSING = "read-complete-credential-missing"
CREDENTIAL_NOT_CURRENT = "credential-not-current"
VERSION_MISMATCH = "version-mismatch"
CLASS_NOT_AUTHORIZED = "class-not-authorized"
DEADLINE_EXPIRED = "practice-deadline-expired"
INSTRUCTION_NOT_APPLICABLE = "instruction-not-applicable"
CAPACITY_INSUFFICIENT = "screen-capacity-insufficient"
PAGE_NOT_FINISHED = "page-not-finished"
SEGMENT_NOT_DELIVERED = "segment-missing-on-screen"


class ClassroomError(Exception):
    """A usage/state error (unknown id, bad spec, no delivery)."""

    def __init__(self, message: str, *, code: str = "classroom-error", details: Any = None):
        super().__init__(message)
        self.code = code
        self.details = details


class ClassroomBlocked(ClassroomError):
    """A reader action is blocked by a version/order/page rule."""

    def __init__(self, message: str, *, code: str = VERSION_MISMATCH, details: Any = None):
        super().__init__(message, code=code, details=details)


# ---------------------------------------------------------------------------
# Time, canonicalization and seals
# ---------------------------------------------------------------------------


def utc_now_dt() -> datetime:
    return datetime.now(timezone.utc)


def utc_now() -> str:
    return utc_now_dt().isoformat(timespec="seconds")


def to_dt(value: Any) -> datetime:
    """Parse an ISO timestamp (or datetime) into an aware UTC datetime."""
    if value is None:
        return utc_now_dt()
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_from_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def deadline_from_now(minutes: float = 120.0) -> str:
    return iso_from_dt(utc_now_dt() + timedelta(minutes=minutes))


def canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def text_hash(text: str) -> str:
    return "sha256:" + sha_hex(text)[:16]


def seal_payload(obj: Dict[str, Any]) -> str:
    return "sha256:" + sha_hex(canonical({k: v for k, v in obj.items() if k != "seal"}))


def verify_seal(obj: Dict[str, Any]) -> bool:
    stored = obj.get("seal")
    return bool(stored) and stored == seal_payload(obj)


def verify_named_seal(obj: Dict[str, Any], seal_key: str) -> bool:
    """Verify a seal stored under a non-``seal`` key (credential/receipt)."""
    stored = obj.get(seal_key)
    if not stored:
        return False
    payload = {k: v for k, v in obj.items() if k != seal_key}
    return stored == seal_payload(payload)


def paginate(text: str, page_chars: int) -> List[str]:
    """Split a controlled segment into renderable pages by character count."""
    size = max(1, int(page_chars or 1))
    if not text:
        return [""]
    return [text[i : i + size] for i in range(0, len(text), size)]


def assemble_instruction(instruction: Dict[str, Any]) -> str:
    segments = sorted(instruction.get("segments", []), key=lambda s: int(s.get("order", 0)))
    join = instruction.get("join", "") or ""
    return join.join(str(s.get("text", "")) for s in segments)


def capacity_report(screen: Dict[str, Any], instruction: Dict[str, Any]) -> Dict[str, Any]:
    page_chars = int(screen.get("page_chars", 40) or 40)
    full_width = int(screen.get("full_screen_chars", page_chars) or page_chars)
    full = assemble_instruction(instruction)
    page_counts = {
        str(seg["segment_id"]): len(paginate(str(seg.get("text", "")), page_chars))
        for seg in instruction.get("segments", [])
    }
    return {
        "reader_mode": screen.get("reader_mode", READER_MODE),
        "page_chars": page_chars,
        "max_pages": int(screen.get("max_pages", 1) or 1),
        "full_screen_chars": full_width,
        "assembled_chars": len(full),
        "assembled_one_screen_fits": len(full) <= full_width,
        "segment_page_counts": page_counts,
        "segmented_reader_feasible": page_chars >= 1 and all(n >= 1 for n in page_counts.values()),
    }


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class ClassroomStore:
    """File-backed classroom evidence store.

    Every artifact is a JSON file under ``root``; directories are the trust
    boundaries for the duty console, the screen reader and the external export.
    """

    SUBDIRS = (
        "manifests",
        "revocations",
        "screens",
        "visitors",
        "handoffs",
        "signoffs",
        "sessions",
        "credentials",
        "receipts",
        "decisions",
        "audit",
        "exports",
    )

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.config_path = self.root / "classroom.json"
        if not self.config_path.exists():
            raise FileNotFoundError(f"not a classroom store: {self.root}")
        self.config = read_json(self.config_path)
        self._lock = threading.RLock()

    # ----- setup / persistence -----

    @classmethod
    def init(cls, root: str | Path, *, force: bool = False) -> "ClassroomStore":
        root = Path(root)
        if (root / "classroom.json").exists() and not force:
            raise FileExistsError(f"classroom store already exists: {root}")
        root.mkdir(parents=True, exist_ok=True)
        for name in cls.SUBDIRS:
            (root / name).mkdir(parents=True, exist_ok=True)
        config = {
            "schema": STORE_SCHEMA,
            "created_at": utc_now(),
            "counters": {
                "manifest_seq": 0,
                "revocation_seq": 0,
                "screen_seq": 0,
                "visitor_seq": 0,
                "handoff_seq": 0,
                "signoff_seq": 0,
                "session_seq": 0,
                "credential_seq": 0,
                "receipt_seq": 0,
                "decision_seq": 0,
                "read_seq": 0,
            },
        }
        write_json(root / "classroom.json", config)
        return cls(root)

    def save_config(self) -> None:
        write_json(self.config_path, self.config)

    def _alloc(self, prefix: str, key: str) -> Tuple[str, int]:
        with self._lock:
            counters = self.config.setdefault("counters", {})
            n = int(counters.get(key, 0)) + 1
            counters[key] = n
            self.save_config()
            return f"{prefix}-{n:04d}", n

    def _next_order(self, key: str) -> int:
        """Monotonic per-store ordering token for records created in one second."""
        with self._lock:
            counters = self.config.setdefault("counters", {})
            n = int(counters.get(key, 0)) + 1
            counters[key] = n
            self.save_config()
            return n

    def _path(self, subdir: str, item_id: str) -> Path:
        return self.root / subdir / f"{item_id}.json"

    def _write(self, subdir: str, item_id: str, value: Dict[str, Any]) -> Path:
        path = self._path(subdir, item_id)
        write_json(path, value)
        return path

    def _read(self, subdir: str, item_id: str) -> Dict[str, Any]:
        path = self._path(subdir, item_id)
        if not path.exists():
            raise ClassroomError(f"not found: {subdir}/{item_id}", code="not-found")
        return read_json(path)

    def _list_ids(self, subdir: str) -> List[str]:
        directory = self.root / subdir
        if not directory.exists():
            return []
        return sorted(p.stem for p in directory.glob("*.json"))

    def _list(self, subdir: str) -> List[Dict[str, Any]]:
        return [self._read(subdir, item_id) for item_id in self._list_ids(subdir)]

    # ----- signed prompt manifests (馆方签件) -----

    def issue_manifest(self, spec: Dict[str, Any], *, manifest_id: Optional[str] = None) -> Dict[str, Any]:
        """Seal a museum-issued prompt manifest from an instructor-authored spec.

        The spec is trial data authored by the任课人; the store adds the
        museum signer seal so the signed version can be verified later.
        """
        manifest_id = manifest_id or spec.get("manifest_id") or self._alloc("PM", "manifest_seq")[0]
        if self._path("manifests", manifest_id).exists():
            raise FileExistsError(f"manifest already exists: {manifest_id}")

        raw_instructions = spec.get("instructions") or []
        if not raw_instructions:
            raise ClassroomError("manifest requires at least one instruction")
        authorized = [str(c) for c in (spec.get("authorized_classes") or [])]
        if not authorized:
            raise ClassroomError("manifest requires authorized_classes")

        instructions: List[Dict[str, Any]] = []
        seen_segments: set[str] = set()
        for raw in raw_instructions:
            instruction_id = str(raw.get("instruction_id") or f"INSTR-{len(instructions) + 1}")
            raw_segments = list(raw.get("segments") or [])
            if not raw_segments:
                raise ClassroomError(f"instruction {instruction_id} has no segments")
            normalized: List[Dict[str, Any]] = []
            orders: List[int] = []
            for seg in raw_segments:
                sid = str(seg["segment_id"])
                if sid in seen_segments:
                    raise ClassroomError(f"duplicate named segment across manifest: {sid}")
                seen_segments.add(sid)
                order = int(seg.get("order", len(normalized) + 1))
                text = str(seg.get("text", ""))
                if not text:
                    raise ClassroomError(f"segment {sid} has empty text")
                orders.append(order)
                normalized.append(
                    {
                        "segment_id": sid,
                        "order": order,
                        "text": text,
                        "text_hash": text_hash(text),
                    }
                )
            if sorted(orders) != list(range(1, len(orders) + 1)):
                raise ClassroomError(
                    f"instruction {instruction_id} orders must be a contiguous 1..n permutation",
                    details={"orders": orders},
                )
            normalized.sort(key=lambda s: s["order"])
            instructions.append(
                {
                    "instruction_id": instruction_id,
                    "title": raw.get("title") or instruction_id,
                    "join": str(raw.get("join", "") or ""),
                    "segments": normalized,
                }
            )

        manifest: Dict[str, Any] = {
            "schema": MANIFEST_SCHEMA,
            "manifest_id": manifest_id,
            "revision": int(spec.get("revision", 1) or 1),
            "signer": str(spec.get("signer") or "museum-guidance"),
            "issued_at": spec.get("issued_at") or utc_now(),
            "valid_from": spec.get("valid_from"),
            "valid_until": spec.get("valid_until"),
            "supersedes": list(spec.get("supersedes") or []),
            "trial": bool(spec.get("trial", True)),
            "author_note": spec.get("author_note"),
            "instructions": instructions,
            "authorized_classes": authorized,
        }
        manifest["seal"] = seal_payload(manifest)
        self._write("manifests", manifest_id, manifest)
        return manifest

    def get_manifest(self, manifest_id: str, *, verify: bool = True) -> Dict[str, Any]:
        manifest = self._read("manifests", manifest_id)
        if verify and not verify_seal(manifest):
            raise ClassroomError(f"manifest seal verification failed: {manifest_id}", code="seal-invalid")
        return manifest

    def list_manifests(self) -> List[Dict[str, Any]]:
        return self._list("manifests")

    def find_manifest_segment(
        self, manifest: Dict[str, Any], segment_id: str
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
        for instruction in manifest["instructions"]:
            for seg in instruction["segments"]:
                if seg["segment_id"] == segment_id:
                    return instruction, seg
        return None

    def revoke_manifest(
        self, manifest_id: str, *, reason: str, signer: str = "museum-guidance", at: Any = None
    ) -> Dict[str, Any]:
        manifest = self.get_manifest(manifest_id)
        revocation_id, _ = self._alloc("REV", "revocation_seq")
        record = {
            "schema": REVOCATION_SCHEMA,
            "revocation_id": revocation_id,
            "manifest_id": manifest_id,
            "manifest_seal": manifest["seal"],
            "signer": signer,
            "reason": reason,
            "revoked_at": iso_from_dt(to_dt(at)),
        }
        self._write("revocations", revocation_id, record)
        return record

    def revocations_for(self, manifest_id: str) -> List[Dict[str, Any]]:
        return [r for r in self._list("revocations") if r.get("manifest_id") == manifest_id]

    def manifest_applicable(self, manifest: Dict[str, Any], at: Any = None) -> Tuple[bool, Optional[str]]:
        """Return (applicable, reason-code-if-not).

        A sealed manifest is immutable; withdrawal and supersession are
        separate records and newer manifests point at older ones via
        ``supersedes``.  Validity windows use the injected clock.
        """
        moment = to_dt(at)
        if self.revocations_for(manifest["manifest_id"]):
            return False, INSTRUCTION_NOT_APPLICABLE
        for other in self.list_manifests():
            if manifest["manifest_id"] in other.get("supersedes", []):
                return False, INSTRUCTION_NOT_APPLICABLE
        if manifest.get("valid_from") and moment < to_dt(manifest["valid_from"]):
            return False, INSTRUCTION_NOT_APPLICABLE
        if manifest.get("valid_until") and moment > to_dt(manifest["valid_until"]):
            return False, DEADLINE_EXPIRED
        return True, None

    # ----- screens and visitors (教室上下文) -----

    def add_screen(
        self,
        screen_id: str,
        *,
        name: str,
        kind: str = "ordinary",
        page_chars: int = 40,
        max_pages: int = 1,
        full_screen_chars: Optional[int] = None,
        reader_mode: str = READER_MODE,
    ) -> Dict[str, Any]:
        if self._path("screens", screen_id).exists():
            raise FileExistsError(f"screen already exists: {screen_id}")
        screen = {
            "schema": SCREEN_SCHEMA,
            "screen_id": screen_id,
            "name": name,
            "kind": kind,
            "reader_mode": reader_mode,
            "page_chars": int(page_chars),
            "max_pages": int(max_pages),
            "full_screen_chars": int(full_screen_chars if full_screen_chars is not None else page_chars),
            "created_at": utc_now(),
        }
        self._write("screens", screen_id, screen)
        return screen

    def get_screen(self, screen_id: str) -> Dict[str, Any]:
        return self._read("screens", screen_id)

    def list_screens(self) -> List[Dict[str, Any]]:
        return self._list("screens")

    def add_visitor(
        self,
        visit_id: str,
        *,
        class_id: str,
        practice_deadline: Any,
        label: Optional[str] = None,
        round_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if self._path("visitors", visit_id).exists():
            raise FileExistsError(f"visitor visit already exists: {visit_id}")
        visitor = {
            "schema": VISITOR_SCHEMA,
            "visit_id": visit_id,
            "label": label or visit_id,
            "class_id": str(class_id),
            "round_id": round_id or visit_id,
            "practice_deadline": iso_from_dt(to_dt(practice_deadline)),
            "created_at": utc_now(),
        }
        self._write("visitors", visit_id, visitor)
        return visitor

    def get_visitor(self, visit_id: str) -> Dict[str, Any]:
        return self._read("visitors", visit_id)

    def list_visitors(self) -> List[Dict[str, Any]]:
        return self._list("visitors")

    # ----- handoffs and signoffs (旧交稿 / 签收记录) -----

    def record_handoff(
        self,
        *,
        screen_id: str,
        manifest_id: str,
        segments: Sequence[Dict[str, Any]],
        handoff_id: Optional[str] = None,
        replaces: Optional[Sequence[str]] = None,
        status: str = "delivered",
        delivered_at: Any = None,
        source_ref: Optional[Dict[str, Any]] = None,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record what was actually handed to one screen.

        Each segment entry is ``{segment_id, order, text, code?}``.  The
        actual delivered text is preserved even when it disagrees with the
        sealed manifest (that disagreement is evidence for the audit).
        """
        screen = self.get_screen(screen_id)
        manifest = self.get_manifest(manifest_id)
        hid = handoff_id or self._alloc("HO", "handoff_seq")[0]
        if self._path("handoffs", hid).exists():
            raise FileExistsError(f"handoff already exists: {hid}")
        if status not in {"draft", "delivered", "signed", "withdrawn"}:
            raise ClassroomError(f"bad handoff status: {status}")

        normalized: List[Dict[str, Any]] = []
        for raw in segments:
            sid = str(raw["segment_id"])
            order = int(raw.get("order", len(normalized) + 1))
            text = str(raw.get("text", ""))
            code = str(raw.get("code") or sid)
            found = self.find_manifest_segment(manifest, sid)
            manifest_match = False
            if found is not None:
                _, mseg = found
                manifest_match = mseg["text"] == text and int(mseg["order"]) == order
            normalized.append(
                {
                    "segment_id": sid,
                    "code": code,
                    "order": order,
                    "text": text,
                    "text_hash": text_hash(text),
                    "manifest_match": manifest_match,
                }
            )
        normalized.sort(key=lambda s: s["order"])

        handoff = {
            "schema": HANDOFF_SCHEMA,
            "handoff_id": hid,
            "order_seq": self._next_order("handoff_order_seq"),
            "seq": int(hid.split("-")[-1]) if hid.startswith("HO-") and hid.split("-")[-1].isdigit() else None,
            "screen_id": screen_id,
            "manifest_id": manifest_id,
            "manifest_seal": manifest["seal"],
            "kind": "subtitle-handoff",
            "status": status,
            "replaces": list(replaces or []),
            "source_ref": source_ref,
            "note": note,
            "created_at": utc_now(),
            "delivered_at": iso_from_dt(to_dt(delivered_at)) if delivered_at else utc_now(),
            "withdrawn": status == "withdrawn",
            "withdrawn_at": None,
            "withdraw_reason": None,
            "segments": normalized,
        }
        self._write("handoffs", hid, handoff)
        return handoff

    def get_handoff(self, handoff_id: str) -> Dict[str, Any]:
        return self._read("handoffs", handoff_id)

    def handoffs_for_screen(self, screen_id: str) -> List[Dict[str, Any]]:
        items = [h for h in self._list("handoffs") if h.get("screen_id") == screen_id]
        # Monotonic order_seq is authoritative; timestamp/id are fallbacks for
        # records written before the ordering field existed.
        return sorted(
            items,
            key=lambda h: (
                int(h.get("order_seq") or 0),
                h.get("created_at", ""),
                h.get("handoff_id", ""),
            ),
        )

    def withdraw_handoff(self, handoff_id: str, *, reason: str, at: Any = None) -> Dict[str, Any]:
        handoff = self.get_handoff(handoff_id)
        handoff["status"] = "withdrawn"
        handoff["withdrawn"] = True
        handoff["withdrawn_at"] = iso_from_dt(to_dt(at))
        handoff["withdraw_reason"] = reason
        self._write("handoffs", handoff_id, handoff)
        return handoff

    def record_signoff(
        self,
        handoff_id: str,
        *,
        signer: str = "duty-officer",
        signoff_id: Optional[str] = None,
        signed_at: Any = None,
        segment_receipts: Optional[Sequence[Dict[str, Any]]] = None,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        handoff = self.get_handoff(handoff_id)
        sid = signoff_id or self._alloc("SO", "signoff_seq")[0]
        if self._path("signoffs", sid).exists():
            raise FileExistsError(f"signoff already exists: {sid}")
        if segment_receipts is None:
            segment_receipts = [
                {
                    "segment_id": seg["segment_id"],
                    "code": seg["code"],
                    "order": seg["order"],
                    "text_hash": seg["text_hash"],
                    "complete": True,
                    "readable": True,
                }
                for seg in handoff["segments"]
            ]
        receipts = [
            {
                "segment_id": str(r["segment_id"]),
                "code": str(r.get("code") or r["segment_id"]),
                "order": int(r.get("order", 0)),
                "text_hash": r.get("text_hash"),
                "complete": bool(r.get("complete", True)),
                "readable": bool(r.get("readable", True)),
                "note": r.get("note"),
            }
            for r in segment_receipts
        ]
        signoff = {
            "schema": SIGNOFF_SCHEMA,
            "signoff_id": sid,
            "handoff_id": handoff_id,
            "screen_id": handoff["screen_id"],
            "manifest_id": handoff["manifest_id"],
            "signer": signer,
            "signed_at": iso_from_dt(to_dt(signed_at)),
            "status": "signed",
            "segment_receipts": receipts,
            "note": note,
        }
        self._write("signoffs", sid, signoff)
        if handoff["status"] != "withdrawn":
            handoff["status"] = "signed"
            self._write("handoffs", handoff_id, handoff)
        return signoff

    def signoffs_for_handoff(self, handoff_id: str) -> List[Dict[str, Any]]:
        return [s for s in self._list("signoffs") if s.get("handoff_id") == handoff_id]

    def effective_handoff(self, screen_id: str) -> Optional[Dict[str, Any]]:
        """Latest non-withdrawn handoff that is still in delivery/signoff state."""
        candidates = [
            h
            for h in self.handoffs_for_screen(screen_id)
            if not h.get("withdrawn") and h.get("status") in {"delivered", "signed"}
        ]
        return candidates[-1] if candidates else None

    # ----- bundle fingerprints and reading sessions -----

    def bundle_view(
        self, handoff: Dict[str, Any], manifest: Dict[str, Any], instruction: Dict[str, Any]
    ) -> Dict[str, Any]:
        delivered = {seg["segment_id"]: seg for seg in handoff.get("segments", [])}
        segments: List[Dict[str, Any]] = []
        for req in sorted(instruction["segments"], key=lambda s: s["order"]):
            got = delivered.get(req["segment_id"])
            segments.append(
                {
                    "segment_id": req["segment_id"],
                    "order": int(req["order"]),
                    "delivered": got is not None,
                    "code": got["code"] if got else None,
                    "text_sha256": got["text_hash"] if got else None,
                }
            )
        return {
            "handoff_id": handoff["handoff_id"],
            "manifest_id": manifest["manifest_id"],
            "manifest_seal": manifest["seal"],
            "instruction_id": instruction["instruction_id"],
            "segments": segments,
        }

    @staticmethod
    def bundle_fingerprint(view: Dict[str, Any]) -> str:
        return seal_payload(view)

    def _current_bundle(self, session: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Resolve the current effective bundle for a session's screen/instruction."""
        handoff = self.effective_handoff(session["screen_id"])
        if handoff is None:
            return None, None, None
        try:
            manifest = self.get_manifest(handoff["manifest_id"])
        except ClassroomError:
            return handoff, None, None
        instruction = next(
            (i for i in manifest["instructions"] if i["instruction_id"] == session["instruction_id"]),
            None,
        )
        if instruction is None:
            return handoff, manifest, None
        view = self.bundle_view(handoff, manifest, instruction)
        return handoff, manifest, {"view": view, "fp": self.bundle_fingerprint(view), "instruction": instruction}

    def start_session(
        self,
        *,
        screen_id: str,
        visit_id: str,
        instruction_id: Optional[str] = None,
        session_id: Optional[str] = None,
        at: Any = None,
    ) -> Dict[str, Any]:
        screen = self.get_screen(screen_id)
        visit = self.get_visitor(visit_id)
        handoff = self.effective_handoff(screen_id)
        if handoff is None:
            raise ClassroomError(
                f"no effective (non-withdrawn) handoff for screen {screen_id}",
                code="no-delivery",
            )
        manifest = self.get_manifest(handoff["manifest_id"])
        if instruction_id is None:
            if len(manifest["instructions"]) != 1:
                raise ClassroomError("multiple instructions on manifest; specify instruction_id")
            instruction = manifest["instructions"][0]
        else:
            instruction = next(
                (i for i in manifest["instructions"] if i["instruction_id"] == instruction_id),
                None,
            )
            if instruction is None:
                raise ClassroomError(
                    f"instruction {instruction_id} not on manifest {manifest['manifest_id']}",
                    code="instruction-not-found",
                )
        view = self.bundle_view(handoff, manifest, instruction)
        fp = self.bundle_fingerprint(view)
        sid = session_id or self._alloc("SES", "session_seq")[0]
        if self._path("sessions", sid).exists():
            raise FileExistsError(f"session already exists: {sid}")
        session = {
            "schema": SESSION_SCHEMA,
            "session_id": sid,
            "screen_id": screen_id,
            "visit_id": visit_id,
            "class_id": visit["class_id"],
            "manifest_id": manifest["manifest_id"],
            "instruction_id": instruction["instruction_id"],
            "handoff_id": handoff["handoff_id"],
            "bundle_fp": fp,
            "bundle": view,
            "status": "reading",
            "created_at": iso_from_dt(to_dt(at)),
            "updated_at": iso_from_dt(to_dt(at)),
            "reads": {},
            "read_order": [],
            "page_views": {},
            "credential": None,
            "events": [
                {
                    "type": "session-started",
                    "at": iso_from_dt(to_dt(at)),
                    "handoff_id": handoff["handoff_id"],
                    "bundle_fp": fp,
                    "reader_mode": screen.get("reader_mode", READER_MODE),
                }
            ],
        }
        self._write("sessions", sid, session)
        return session

    def get_session(self, session_id: str) -> Dict[str, Any]:
        return self._read("sessions", session_id)

    def _save_session(self, session: Dict[str, Any]) -> None:
        session["updated_at"] = utc_now()
        self._write("sessions", session["session_id"], session)

    def _append_event(self, session: Dict[str, Any], event_type: str, **extra: Any) -> None:
        event = {"type": event_type, "at": utc_now(), **extra}
        session.setdefault("events", []).append(event)

    def reconcile_session(self, session_id: str) -> Dict[str, Any]:
        """Reconnect/version check.

        Compares the session's bound bundle with the screen's current effective
        bundle.  Identical signed content re-delivered under a new handoff is
        rebound; changed segment codes/hashes mark the session stale and keep
        the old reads as evidence (they must not be spliced).
        """
        session = self.get_session(session_id)
        handoff, manifest, current = self._current_bundle(session)
        if handoff is None:
            result = {"bundle_status": "no-effective-handoff", "stale_reads": [], "current_handoff_id": None}
            session["status"] = "stale" if session["status"] != "completed" else session["status"]
            self._append_event(session, "reconcile-no-handoff")
            self._save_session(session)
            return {"session": session, "reconciliation": result}
        assert manifest is not None and current is not None
        current_view = current["view"]
        current_fp = current["fp"]
        stale_reads: List[str] = []
        for sid, read in session.get("reads", {}).items():
            entry = next((s for s in current_view["segments"] if s["segment_id"] == sid), None)
            if entry is None or not entry["delivered"] or read.get("text_hash") != entry["text_sha256"]:
                stale_reads.append(sid)

        if handoff["handoff_id"] == session["handoff_id"] and current_fp == session["bundle_fp"]:
            status = "current"
        elif current_fp == session["bundle_fp"]:
            # Same signed bytes and ordered segment hashes, only the handoff
            # record id differs (re-delivery of the same valid 交件).
            status = "rebound"
            session["handoff_id"] = handoff["handoff_id"]
            session["bundle_fp"] = current_fp
            session["bundle"] = current_view
            self._append_event(session, "bundle-rebound", handoff_id=handoff["handoff_id"])
        else:
            status = "changed"
            if session.get("status") == "reading":
                session["status"] = "stale"
            self._append_event(
                session,
                "bundle-changed",
                old_handoff_id=session["handoff_id"],
                new_handoff_id=handoff["handoff_id"],
                stale_reads=stale_reads,
            )
        result = {
            "bundle_status": status,
            "stale_reads": stale_reads,
            "session_handoff_id": session["handoff_id"] if status != "changed" else session.get("handoff_id"),
            "current_handoff_id": handoff["handoff_id"],
            "current_manifest_id": manifest["manifest_id"],
            "action": "continue" if status in {"current", "rebound"} else "reread-required",
        }
        self._save_session(session)
        return {"session": session, "reconciliation": result}

    def resume_session(self, session_id: str) -> Dict[str, Any]:
        return self.reconcile_session(session_id)

    def refresh_session(self, session_id: str) -> Dict[str, Any]:
        """Discard reads bound to a superseded bundle and rebind to current."""
        reconciled = self.reconcile_session(session_id)
        session = reconciled["session"]
        handoff, _manifest, current = self._current_bundle(session)
        if handoff is None or current is None:
            raise ClassroomError("cannot refresh: no effective bundle", code="no-delivery")
        session["handoff_id"] = handoff["handoff_id"]
        session["manifest_id"] = current["view"]["manifest_id"]
        session["bundle_fp"] = current["fp"]
        session["bundle"] = current["view"]
        session["status"] = "reading"
        session["reads"] = {}
        session["read_order"] = []
        session["page_views"] = {}
        session["credential"] = None
        self._append_event(session, "session-refreshed", handoff_id=handoff["handoff_id"])
        self._save_session(session)
        return session

    def _progress(self, session: Dict[str, Any]) -> Dict[str, Any]:
        required = [s["segment_id"] for s in sorted(session["bundle"]["segments"], key=lambda s: s["order"])]
        read_sids = [sid for sid in required if sid in session.get("reads", {})]
        next_id = next((sid for sid in required if sid not in session.get("reads", {})), None)
        missing_delivery = [s["segment_id"] for s in session["bundle"]["segments"] if not s["delivered"]]
        return {
            "required_count": len(required),
            "read_count": len(read_sids),
            "read_segments": read_sids,
            "next_segment_id": next_id,
            "all_read": all(sid in session.get("reads", {}) for sid in required),
            "missing_delivery": missing_delivery,
            "assembly_delivered": not missing_delivery,
        }

    def open_segment(self, session_id: str, segment_id: str, *, page: int = 0) -> Dict[str, Any]:
        """Project one controlled segment for the screen reader.

        This is the only text-bearing view of the interface.  It deliberately
        never returns the assembled full instruction.
        """
        reconciled = self.reconcile_session(session_id)
        session = reconciled["session"]
        if session["status"] == "stale":
            raise ClassroomBlocked(
                "the delivered bundle changed after earlier reads; refresh and reread the current handoff",
                code=VERSION_MISMATCH,
                details=reconciled["reconciliation"],
            )
        entry = next((s for s in session["bundle"]["segments"] if s["segment_id"] == segment_id), None)
        if entry is None:
            raise ClassroomError(f"segment {segment_id} not part of this instruction", code="unknown-segment")
        if not entry["delivered"]:
            raise ClassroomBlocked(
                f"segment {segment_id} was not delivered to this screen",
                code=SEGMENT_NOT_DELIVERED,
                details={"missing_delivery": self._progress(session)["missing_delivery"]},
            )
        handoff = self.get_handoff(session["handoff_id"])
        delivery = next(seg for seg in handoff["segments"] if seg["segment_id"] == segment_id)
        screen = self.get_screen(session["screen_id"])
        pages = paginate(delivery["text"], screen["page_chars"])
        page_index = max(0, min(int(page), len(pages) - 1))
        order = int(entry["order"])
        total = len(session["bundle"]["segments"])
        already_read = segment_id in session.get("reads", {})
        progress = self._progress(session)
        return {
            "session_id": session_id,
            "screen_id": session["screen_id"],
            "instruction_id": session["instruction_id"],
            "segment": {
                "segment_id": segment_id,
                "code": delivery["code"],
                "order": order,
                "total_orders": total,
                "text": pages[page_index],
                "pages": pages,
                "page_index": page_index,
                "page_count": len(pages),
            },
            "display": {
                "kind": "controlled-segment",
                "reader_mode": READER_MODE,
                "is_complete_instruction": False,
                "hint": f"第 {order} 段，已读，可折返复查" if already_read else f"第 {order} 段，尚未读完",
                "partial_notice": "本卡只是合看指令的具名分段，不是完整指令；全部段依序读齐前通行按钮不开放。",
            },
            "progress": progress,
            "reconciliation": reconciled["reconciliation"],
        }

    def confirm_segment_read(
        self,
        session_id: str,
        segment_id: str,
        *,
        pages_seen: Optional[int] = None,
        at: Any = None,
    ) -> Dict[str, Any]:
        """Record one ordered segment read bound to the current bundle."""
        reconciled = self.reconcile_session(session_id)
        session = reconciled["session"]
        if session["status"] == "stale":
            raise ClassroomBlocked(
                "cannot confirm a read against a superseded bundle; refresh and reread",
                code=VERSION_MISMATCH,
                details=reconciled["reconciliation"],
            )
        entry = next((s for s in session["bundle"]["segments"] if s["segment_id"] == segment_id), None)
        if entry is None:
            raise ClassroomError(f"segment {segment_id} not part of this instruction", code="unknown-segment")
        if not entry["delivered"]:
            raise ClassroomBlocked(
                f"segment {segment_id} was not delivered",
                code=SEGMENT_NOT_DELIVERED,
            )

        existing = session.get("reads", {}).get(segment_id)
        if existing is not None:
            return {"status": "already-read", "read": existing, "progress": self._progress(session)}

        required_sorted = sorted(session["bundle"]["segments"], key=lambda s: s["order"])
        order = int(entry["order"])
        # Ordered completion: every earlier required segment must already be read.
        for prior in required_sorted:
            if int(prior["order"]) < order and prior["segment_id"] not in session["reads"]:
                raise ClassroomBlocked(
                    f"请先依序读完第 {int(prior['order'])} 段（{prior['segment_id']}）",
                    code="order-out-of-sequence",
                    details={"missing_before": prior["segment_id"]},
                )

        handoff = self.get_handoff(session["handoff_id"])
        delivery = next(seg for seg in handoff["segments"] if seg["segment_id"] == segment_id)
        screen = self.get_screen(session["screen_id"])
        page_count = len(paginate(delivery["text"], screen["page_chars"]))
        if pages_seen is not None and int(pages_seen) < page_count:
            raise ClassroomBlocked(
                f"本段还有分页未读完（{int(pages_seen)}/{page_count} 页）",
                code=PAGE_NOT_FINISHED,
                details={"pages_seen": int(pages_seen), "page_count": page_count},
            )

        read_id, _ = self._alloc("RD", "read_seq")
        read_at = iso_from_dt(to_dt(at))
        read = {
            "read_id": read_id,
            "segment_id": segment_id,
            "code": delivery["code"],
            "order": order,
            "text": delivery["text"],
            "text_hash": delivery["text_hash"],
            "manifest_id": session["manifest_id"],
            "manifest_seal": session["bundle"]["manifest_seal"],
            "handoff_id": session["handoff_id"],
            "bundle_fp": session["bundle_fp"],
            "pages_seen": int(pages_seen if pages_seen is not None else page_count),
            "read_at": read_at,
        }
        session.setdefault("reads", {})[segment_id] = read
        session.setdefault("read_order", []).append(segment_id)
        session.setdefault("page_views", {})[segment_id] = page_count
        self._append_event(session, "segment-read", segment_id=segment_id, read_id=read_id, order=order)
        self._save_session(session)
        return {"status": "read", "read": read, "progress": self._progress(session)}

    def complete_session(self, session_id: str, *, at: Any = None) -> Dict[str, Any]:
        """Produce the current interface read-complete credential.

        Returns ``complete`` with a sealed credential only when every required
        segment has a read bound to the current effective bundle.  Otherwise
        returns a structured incomplete/blocked result; no credential is made.
        """
        reconciled = self.reconcile_session(session_id)
        session = reconciled["session"]
        recon = reconciled["reconciliation"]
        if recon["bundle_status"] == "changed" or session["status"] == "stale":
            return {"status": "blocked", "code": VERSION_MISMATCH, "reconciliation": recon}
        progress = self._progress(session)
        if not progress["assembly_delivered"]:
            return {
                "status": "incomplete",
                "code": MISSING_SEGMENTS,
                "missing_delivery": progress["missing_delivery"],
                "progress": progress,
            }
        unread = [s["segment_id"] for s in sorted(session["bundle"]["segments"], key=lambda s: s["order"])
                  if s["segment_id"] not in session["reads"]]
        if unread:
            return {"status": "incomplete", "code": MISSING_SEGMENTS, "missing_reads": unread, "progress": progress}

        credential_id, _ = self._alloc("CR", "credential_seq")
        segment_reads = []
        for entry in sorted(session["bundle"]["segments"], key=lambda s: s["order"]):
            read = session["reads"][entry["segment_id"]]
            if read.get("text_hash") != entry["text_sha256"] or read.get("handoff_id") != session["handoff_id"]:
                return {
                    "status": "blocked",
                    "code": CREDENTIAL_NOT_CURRENT,
                    "reconciliation": recon,
                    "bad_segment": entry["segment_id"],
                }
            segment_reads.append(
                {
                    "segment_id": entry["segment_id"],
                    "code": read["code"],
                    "order": int(entry["order"]),
                    "text_sha256": read["text_hash"],
                    "read_id": read["read_id"],
                    "read_at": read["read_at"],
                }
            )
        credential: Dict[str, Any] = {
            "schema": CREDENTIAL_SCHEMA,
            "credential_id": credential_id,
            "session_id": session_id,
            "visit_id": session["visit_id"],
            "class_id": session["class_id"],
            "screen_id": session["screen_id"],
            "instruction_id": session["instruction_id"],
            "manifest_id": session["manifest_id"],
            "manifest_seal": session["bundle"]["manifest_seal"],
            "handoff_id": session["handoff_id"],
            "bundle_fp": session["bundle_fp"],
            "interface": f"{READER_MODE}-ui/v1",
            "all_segments_read": True,
            "segment_reads": segment_reads,
            "completed_at": iso_from_dt(to_dt(at)),
        }
        credential["credential_seal"] = seal_payload(credential)
        self._write("credentials", credential_id, credential)
        session["credential"] = {"credential_id": credential_id, "credential_seal": credential["credential_seal"]}
        session["status"] = "completed"
        self._append_event(session, "read-complete", credential_id=credential_id)
        self._save_session(session)
        return {"status": "complete", "credential": credential, "progress": progress}

    def get_credential(self, credential_id: str) -> Dict[str, Any]:
        return self._read("credentials", credential_id)

    # ----- duty audit -----

    def audit_screen(self, screen_id: str, *, at: Any = None, write: bool = True) -> Dict[str, Any]:
        screen = self.get_screen(screen_id)
        chain: List[Dict[str, Any]] = []
        effective = self.effective_handoff(screen_id)
        for handoff in self.handoffs_for_screen(screen_id):
            try:
                manifest = self.get_manifest(handoff["manifest_id"])
                manifest_seal_ok = verify_seal(manifest)
            except ClassroomError:
                manifest = None
                manifest_seal_ok = False
            signoffs = self.signoffs_for_handoff(handoff["handoff_id"])
            seg_checks = []
            for seg in handoff["segments"]:
                match = None
                if manifest is not None:
                    found = self.find_manifest_segment(manifest, seg["segment_id"])
                    if found is not None:
                        _, mseg = found
                        match = {
                            "manifest_text": mseg["text"],
                            "manifest_order": int(mseg["order"]),
                            "hash_match": mseg["text_hash"] == seg["text_hash"],
                            "order_match": int(mseg["order"]) == int(seg["order"]),
                        }
                seg_checks.append({"delivered": seg, "manifest_match": match})
            chain.append(
                {
                    "handoff_id": handoff["handoff_id"],
                    "seq": handoff.get("seq"),
                    "status": handoff["status"],
                    "withdrawn": handoff.get("withdrawn", False),
                    "withdraw_reason": handoff.get("withdraw_reason"),
                    "created_at": handoff["created_at"],
                    "delivered_at": handoff.get("delivered_at"),
                    "replaces": handoff.get("replaces", []),
                    "manifest_id": handoff["manifest_id"],
                    "manifest_seal": handoff.get("manifest_seal"),
                    "manifest_seal_verified": manifest_seal_ok,
                    "source_ref": handoff.get("source_ref"),
                    "note": handoff.get("note"),
                    "is_effective": effective is not None and effective["handoff_id"] == handoff["handoff_id"],
                    "signoffs": [
                        {
                            "signoff_id": s["signoff_id"],
                            "signer": s["signer"],
                            "signed_at": s["signed_at"],
                            "coverage": [
                                {
                                    "segment_id": r["segment_id"],
                                    "order": r.get("order"),
                                    "text_hash": r.get("text_hash"),
                                    "complete": r.get("complete"),
                                    "readable": r.get("readable"),
                                }
                                for r in s["segment_receipts"]
                            ],
                        }
                        for s in signoffs
                    ],
                    "segment_checks": seg_checks,
                }
            )

        instructions_report: List[Dict[str, Any]] = []
        if effective is not None:
            manifest = self.get_manifest(effective["manifest_id"])
            for instruction in manifest["instructions"]:
                rows: List[Dict[str, Any]] = []
                for req in sorted(instruction["segments"], key=lambda s: s["order"]):
                    sid = req["segment_id"]
                    delivery = next((s for s in effective["segments"] if s["segment_id"] == sid), None)
                    evidence = None
                    for signoff in self.signoffs_for_handoff(effective["handoff_id"]):
                        cover = next((r for r in signoff["segment_receipts"] if r["segment_id"] == sid), None)
                        if cover is not None and cover.get("readable") and cover.get("complete"):
                            hash_ok = cover.get("text_hash") == (delivery["text_hash"] if delivery else None)
                            evidence = {
                                "signoff_id": signoff["signoff_id"],
                                "signer": signoff["signer"],
                                "signed_at": signoff["signed_at"],
                                "coverage_hash_matches": hash_ok,
                            }
                            break
                    complete_readable = bool(
                        delivery is not None
                        and delivery["text_hash"] == req["text_hash"]
                        and evidence is not None
                        and evidence["coverage_hash_matches"]
                    )
                    also_in_withdrawn: List[str] = []
                    for h in self.handoffs_for_screen(screen_id):
                        if h["handoff_id"] == effective["handoff_id"]:
                            continue
                        if h.get("withdrawn") and any(s["segment_id"] == sid for s in h["segments"]):
                            also_in_withdrawn.append(h["handoff_id"])
                    rows.append(
                        {
                            "instruction_id": instruction["instruction_id"],
                            "segment_id": sid,
                            "order": int(req["order"]),
                            "required_text": req["text"],
                            "on_effective_handoff": delivery is not None,
                            "delivered_code": delivery["code"] if delivery else None,
                            "delivered_text": delivery["text"] if delivery else None,
                            "text_hash_match": bool(delivery and delivery["text_hash"] == req["text_hash"]),
                            "complete_readable": complete_readable,
                            "readable_evidence": evidence,
                            "source": {
                                "handoff_id": effective["handoff_id"],
                                "handoff_status": effective["status"],
                                "manifest_id": manifest["manifest_id"],
                                "manifest_revision": manifest.get("revision"),
                                "manifest_seal": manifest["seal"],
                                "signoff_id": evidence["signoff_id"] if evidence else None,
                            },
                            "also_in_withdrawn_handoffs": also_in_withdrawn,
                        }
                    )
                missing = [r["segment_id"] for r in rows if not r["on_effective_handoff"]]
                unreadable = [r["segment_id"] for r in rows if r["on_effective_handoff"] and not r["complete_readable"]]
                mismatched = [r["segment_id"] for r in rows if r["on_effective_handoff"] and not r["text_hash_match"]]
                instructions_report.append(
                    {
                        "manifest_id": manifest["manifest_id"],
                        "manifest_seal": manifest["seal"],
                        "instruction_id": instruction["instruction_id"],
                        "title": instruction.get("title"),
                        "capacity": capacity_report(screen, instruction),
                        "segments": rows,
                        "assembly_complete": not missing and not mismatched,
                        "all_complete_readable": not missing and not unreadable and not mismatched,
                        "missing_segments": missing,
                        "unreadable_segments": unreadable,
                        "mismatched_segments": mismatched,
                    }
                )

        report = {
            "schema": AUDIT_SCHEMA,
            "generated_at": utc_now(),
            "screen": screen,
            "effective_handoff_id": effective["handoff_id"] if effective else None,
            "chain": chain,
            "instructions": instructions_report,
        }
        if write:
            self._write("audit", f"screen-{screen_id}-latest", report)
        return report

    # ----- issuance: the teaching aid's single synthesized pass receipt -----

    def _existing_receipt(self, visit_id: str, instruction_id: str) -> Optional[Dict[str, Any]]:
        for receipt in self._list("receipts"):
            if receipt.get("visit_id") == visit_id and receipt.get("instruction_id") == instruction_id:
                return receipt
        return None

    def _evaluate(
        self,
        *,
        session: Optional[Dict[str, Any]] = None,
        credential: Optional[Dict[str, Any]] = None,
        at: Any = None,
    ) -> Dict[str, Any]:
        """Run every gate and return structured reasons (no side effects)."""
        moment = to_dt(at)
        reasons: List[Dict[str, str]] = []
        checks: Dict[str, Any] = {}

        if credential is not None:
            if not verify_named_seal(credential, "credential_seal"):
                reasons.append({"code": CREDENTIAL_NOT_CURRENT, "message": "读毕凭据封印校验失败"})
            try:
                cred_session = self.get_session(credential["session_id"])
            except ClassroomError:
                cred_session = None
                reasons.append({"code": CREDENTIAL_NOT_CURRENT, "message": "凭据所属会话不存在"})
            if cred_session is not None:
                current_cred = cred_session.get("credential") or {}
                if current_cred.get("credential_id") != credential.get("credential_id"):
                    reasons.append(
                        {"code": CREDENTIAL_NOT_CURRENT, "message": "提交的不是当前界面最近一次确认读毕的凭据"}
                    )
                session = cred_session
        elif session is not None:
            if session.get("credential"):
                try:
                    credential = self.get_credential(session["credential"]["credential_id"])
                except ClassroomError:
                    credential = None
            if credential is None:
                reasons.append(
                    {"code": CREDENTIAL_MISSING, "message": "当前界面尚未确认整句读毕，没有读毕凭据"}
                )

        if session is None:
            return {"reasons": reasons, "checks": checks, "credential": credential, "session": None}

        visit = self.get_visitor(session["visit_id"])
        screen = self.get_screen(session["screen_id"])
        checks["visit"] = {"visit_id": visit["visit_id"], "class_id": visit["class_id"], "round_id": visit.get("round_id")}
        checks["screen_id"] = screen["screen_id"]

        manifest_id = (credential or {}).get("manifest_id") or session["manifest_id"]
        try:
            manifest = self.get_manifest(manifest_id)
        except ClassroomError:
            manifest = None
            reasons.append({"code": INSTRUCTION_NOT_APPLICABLE, "message": f"签件 {manifest_id} 无法校验"})

        instruction = None
        if manifest is not None:
            instruction = next(
                (i for i in manifest["instructions"] if i["instruction_id"] == session["instruction_id"]), None
            )
            applicable, why = self.manifest_applicable(manifest, moment)
            checks["manifest_applicable"] = applicable
            if not applicable:
                reasons.append(
                    {"code": INSTRUCTION_NOT_APPLICABLE, "message": "当前指令已被馆方撤签/替换或不在有效期", "detail": why}
                )

        # Bundle currency against the screen's effective handoff.
        effective = self.effective_handoff(screen["screen_id"])
        checks["effective_handoff_id"] = effective["handoff_id"] if effective else None
        bundle_current = False
        if effective is not None and manifest is not None and instruction is not None:
            eff_manifest = self.get_manifest(effective["manifest_id"])
            eff_instruction = next(
                (i for i in eff_manifest["instructions"] if i["instruction_id"] == session["instruction_id"]), None
            )
            if eff_instruction is not None:
                view = self.bundle_view(effective, eff_manifest, eff_instruction)
                fp = self.bundle_fingerprint(view)
                bound_fp = (credential or {}).get("bundle_fp") or session.get("bundle_fp")
                bound_handoff = (credential or {}).get("handoff_id") or session.get("handoff_id")
                bundle_current = bool(bound_fp == fp and bound_handoff == effective["handoff_id"])
                checks["bundle_current"] = bundle_current
                if not bundle_current:
                    reasons.append(
                        {
                            "code": CREDENTIAL_NOT_CURRENT,
                            "message": "读过的段不属于该屏当前有效交件（存在版本替换/重连后未复核），不得拼接两版",
                            "detail": {"bound_handoff": bound_handoff, "current_handoff": effective["handoff_id"]},
                        }
                    )
                # Assembly completeness on the current effective bundle.
                missing = [s["segment_id"] for s in view["segments"] if not s["delivered"]]
                if missing:
                    reasons.append(
                        {"code": MISSING_SEGMENTS, "message": "当前交件缺少必须合看的具名段", "detail": {"missing": missing}}
                    )
        else:
            reasons.append({"code": CREDENTIAL_NOT_CURRENT, "message": "该屏没有可核查的有效交件"})

        # Read completeness from the credential/session.
        if credential is not None:
            required_ids = [s["segment_id"] for s in sorted(
                (instruction or {}).get("segments", []), key=lambda s: s["order"])]
            read_ids = {r["segment_id"] for r in credential.get("segment_reads", [])}
            unread = [sid for sid in required_ids if sid not in read_ids]
            if not credential.get("all_segments_read") or unread:
                reasons.append(
                    {"code": MISSING_SEGMENTS, "message": "读毕凭据未覆盖全部必需段", "detail": {"unread": unread}}
                )
            # Every credential read must match the bound bundle hashes.
            for row in credential.get("segment_reads", []):
                bound_entry = next(
                    (s for s in session["bundle"]["segments"] if s["segment_id"] == row["segment_id"]), None
                )
                if bound_entry is None or row.get("text_sha256") != bound_entry.get("text_sha256"):
                    reasons.append(
                        {"code": CREDENTIAL_NOT_CURRENT, "message": f"凭据段 {row['segment_id']} 与绑定交件哈希不一致"}
                    )
        elif session is not None:
            required_ids = [s["segment_id"] for s in sorted(
                (instruction or {}).get("segments", []), key=lambda s: s["order"])] if instruction else []
            unread = [sid for sid in required_ids if sid not in session.get("reads", {})]
            if unread or session.get("status") != "completed":
                reasons.append(
                    {"code": MISSING_SEGMENTS, "message": "会话尚未依序读齐全部段", "detail": {"unread": unread}}
                )

        # Authorization of the visitor's class.
        class_id = visit["class_id"]
        authorized = list(manifest.get("authorized_classes", [])) if manifest else []
        checks["class_id"] = class_id
        checks["authorized_classes"] = authorized
        if class_id not in authorized:
            reasons.append(
                {
                    "code": CLASS_NOT_AUTHORIZED,
                    "message": "预约来访者班别不在签件获准使用的班级内",
                    "detail": {"class_id": class_id, "authorized_classes": authorized},
                }
            )

        # Practice deadline.
        deadline = to_dt(visit["practice_deadline"])
        checks["practice_deadline"] = visit["practice_deadline"]
        checks["now"] = iso_from_dt(moment)
        checks["deadline_ok"] = moment <= deadline
        if moment > deadline:
            reasons.append(
                {
                    "code": DEADLINE_EXPIRED,
                    "message": "已超过本次练习截止时刻",
                    "detail": {"deadline": visit["practice_deadline"], "now": checks["now"]},
                }
            )

        # Screen capacity for the chosen segmented reader.  The segmented UI
        # only needs each controlled segment to be pageable; the one-screen
        # assembled gate is reported for the record (and would block mode A).
        if instruction is not None:
            cap = capacity_report(screen, instruction)
            checks["capacity"] = cap
            if screen.get("reader_mode", READER_MODE) == "assembled-one-screen":
                if not cap["assembled_one_screen_fits"]:
                    reasons.append(
                        {
                            "code": CAPACITY_INSUFFICIENT,
                            "message": "屏面容不下整句一屏原文",
                            "detail": cap,
                        }
                    )
            elif not cap["segmented_reader_feasible"]:
                reasons.append({"code": CAPACITY_INSUFFICIENT, "message": "分段界面无法在该屏呈现受控段", "detail": cap})

        existing = self._existing_receipt(visit["visit_id"], session["instruction_id"])
        checks["existing_receipt_id"] = existing["receipt_id"] if existing else None
        return {"reasons": reasons, "checks": checks, "credential": credential, "session": session, "visit": visit}

    def _write_decision(self, decision: Dict[str, Any]) -> Dict[str, Any]:
        decision_id, _ = self._alloc("WD", "decision_seq")
        decision["schema"] = DECISION_SCHEMA
        decision["decision_id"] = decision_id
        self._write("decisions", decision_id, decision)
        with (self.root / "issuance-log.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(canonical(decision) + "\n")
        return decision

    def issue_pass_receipt(
        self,
        *,
        credential_id: Optional[str] = None,
        session_id: Optional[str] = None,
        at: Any = None,
        actor: str = "teaching-aid",
    ) -> Dict[str, Any]:
        """Issue the one synthesized pass receipt, or withhold with reasons."""
        credential = None
        session = None
        if credential_id is not None:
            credential = self.get_credential(credential_id)
            session = self.get_session(credential["session_id"])
        elif session_id is not None:
            session = self.get_session(session_id)
            # The UI/API submits the session; resolve the current interface
            # credential it recorded so the same seal/currency checks and the
            # per-segment receipt provenance apply on this path too.
            ref = session.get("credential") or {}
            if ref.get("credential_id"):
                credential = self.get_credential(ref["credential_id"])
        else:
            raise ClassroomError("issue requires credential_id or session_id", code="bad-request")

        evaluation = self._evaluate(session=session, credential=credential, at=at)
        reasons = evaluation["reasons"]
        checks = evaluation["checks"]
        moment = iso_from_dt(to_dt(at))

        if reasons:
            decision = self._write_decision(
                {
                    "outcome": "withheld",
                    "actor": actor,
                    "at": moment,
                    "credential_id": credential.get("credential_id") if credential else (session.get("credential") or {}).get("credential_id"),
                    "session_id": session.get("session_id") if session else None,
                    "visit_id": session.get("visit_id") if session else None,
                    "instruction_id": session.get("instruction_id") if session else None,
                    "reasons": reasons,
                    "checks": checks,
                }
            )
            return {"status": "withheld", "decision_id": decision["decision_id"], "reasons": reasons, "checks": checks}

        assert evaluation["visit"] is not None
        visit = evaluation["visit"]
        instruction_id = session["instruction_id"]
        existing = self._existing_receipt(visit["visit_id"], instruction_id)
        if existing is not None:
            decision = self._write_decision(
                {
                    "outcome": "already-issued",
                    "actor": actor,
                    "at": moment,
                    "credential_id": credential.get("credential_id") if credential else None,
                    "session_id": session["session_id"],
                    "visit_id": visit["visit_id"],
                    "instruction_id": instruction_id,
                    "receipt_id": existing["receipt_id"],
                    "reasons": [],
                    "checks": checks,
                }
            )
            return {"status": "already-issued", "receipt": existing, "decision_id": decision["decision_id"]}

        manifest = self.get_manifest(session["manifest_id"])
        instruction = next(i for i in manifest["instructions"] if i["instruction_id"] == instruction_id)
        effective = self.effective_handoff(session["screen_id"])
        receipt_id, _ = self._alloc("PASS", "receipt_seq")
        cred_ref = credential or session.get("credential")
        receipt_segments = []
        for row in (credential["segment_reads"] if credential else []):
            delivery = next(
                s for s in effective["segments"] if s["segment_id"] == row["segment_id"]
            ) if effective else None
            signoff_id = None
            if effective is not None:
                for signoff in self.signoffs_for_handoff(effective["handoff_id"]):
                    if any(r["segment_id"] == row["segment_id"] and r.get("readable") for r in signoff["segment_receipts"]):
                        signoff_id = signoff["signoff_id"]
                        break
            receipt_segments.append(
                {
                    "segment_id": row["segment_id"],
                    "order": int(row["order"]),
                    "text": delivery["text"] if delivery else None,
                    "text_hash": row["text_sha256"],
                    "source_handoff_id": effective["handoff_id"] if effective else session["handoff_id"],
                    "source_signoff_id": signoff_id,
                    "read_id": row["read_id"],
                    "read_at": row["read_at"],
                }
            )
        receipt: Dict[str, Any] = {
            "schema": RECEIPT_SCHEMA,
            "receipt_id": receipt_id,
            "kind": "synthesized-pass",
            "issued_by": actor,
            "issued_at": moment,
            "visit_id": visit["visit_id"],
            "round_id": visit.get("round_id"),
            "class_id": visit["class_id"],
            "visitor_label": visit.get("label"),
            "screen_id": session["screen_id"],
            "session_id": session["session_id"],
            "credential_id": cred_ref.get("credential_id") if isinstance(cred_ref, dict) else cred_ref,
            "instruction_id": instruction_id,
            "instruction_text": assemble_instruction(instruction),
            "manifest_id": manifest["manifest_id"],
            "manifest_revision": manifest.get("revision"),
            "manifest_seal": manifest["seal"],
            "handoff_id": effective["handoff_id"] if effective else session["handoff_id"],
            "bundle_fp": (credential or {}).get("bundle_fp") or session.get("bundle_fp"),
            "segments": receipt_segments,
            "practice_deadline": visit["practice_deadline"],
            "status": "issued",
            "note": "一次合成通行回执；仅对本次来访者本轮练习有效，上轮回执不能解释/通行新场。",
        }
        receipt["receipt_seal"] = seal_payload(receipt)
        self._write("receipts", receipt_id, receipt)
        decision = self._write_decision(
            {
                "outcome": "issued",
                "actor": actor,
                "at": moment,
                "credential_id": receipt["credential_id"],
                "session_id": session["session_id"],
                "visit_id": visit["visit_id"],
                "instruction_id": instruction_id,
                "receipt_id": receipt_id,
                "reasons": [],
                "checks": checks,
            }
        )
        return {"status": "issued", "receipt": receipt, "decision_id": decision["decision_id"]}

    def get_receipt(self, receipt_id: str) -> Dict[str, Any]:
        return self._read("receipts", receipt_id)

    def list_receipts(self, *, class_id: Optional[str] = None, visit_id: Optional[str] = None) -> List[Dict[str, Any]]:
        receipts = self._list("receipts")
        if class_id is not None:
            receipts = [r for r in receipts if r.get("class_id") == class_id]
        if visit_id is not None:
            receipts = [r for r in receipts if r.get("visit_id") == visit_id]
        return sorted(receipts, key=lambda r: r.get("issued_at", ""))

    def group_records(self, class_id: str) -> Dict[str, Any]:
        visitors = [v for v in self.list_visitors() if v["class_id"] == class_id]
        return {
            "class_id": class_id,
            "visitors": visitors,
            "receipts": self.list_receipts(class_id=class_id),
        }

    # ----- external trust boundary -----

    def external_bundle(self, class_id: str, *, at: Any = None) -> Dict[str, Any]:
        """Project only the authorized classroom prompt and this group's receipts."""
        moment = to_dt(at)
        prompts: List[Dict[str, Any]] = []
        for manifest in self.list_manifests():
            if class_id not in manifest.get("authorized_classes", []):
                continue
            applicable, _why = self.manifest_applicable(manifest, moment)
            if not applicable:
                continue
            prompts.append(
                {
                    "manifest_id": manifest["manifest_id"],
                    "revision": manifest.get("revision"),
                    "signer": manifest["signer"],
                    "issued_at": manifest["issued_at"],
                    "seal": manifest["seal"],
                    "instructions": [
                        {
                            "instruction_id": i["instruction_id"],
                            "title": i.get("title"),
                            "join": i.get("join", ""),
                            "segments": [
                                {"segment_id": s["segment_id"], "order": s["order"], "text": s["text"]}
                                for s in sorted(i["segments"], key=lambda x: x["order"])
                            ],
                        }
                        for i in manifest["instructions"]
                    ],
                }
            )
        return {
            "schema": EXTERNAL_SCHEMA,
            "generated_at": utc_now(),
            "class_id": class_id,
            "authorized_prompts": prompts,
            "practice_receipts": self.list_receipts(class_id=class_id),
        }

    def export_external(self, class_id: str, out_path: str | Path, *, at: Any = None) -> Dict[str, Any]:
        bundle = self.external_bundle(class_id, at=at)
        out = Path(out_path)
        if out.is_dir():
            out = out / f"classroom-external-{class_id}.json"
        write_json(out, bundle)
        return bundle


def audit_markdown(report: Dict[str, Any]) -> str:
    lines = [
        f"# 值班屏面核查：{report['screen']['screen_id']}（{report['screen'].get('name','')}）",
        "",
        f"生成时间：{report['generated_at']}",
        f"当前有效交接：{report.get('effective_handoff_id') or '无'}",
        "",
        "## 交接链（旧交稿 + 签收记录）",
        "",
    ]
    for chain in report["chain"]:
        flag = "【当前有效】" if chain["is_effective"] else ("【已撤下】" if chain["withdrawn"] else "【历史】")
        lines.append(
            f"- {flag} {chain['handoff_id']} status={chain['status']} manifest={chain['manifest_id']} "
            f"seal_ok={chain['manifest_seal_verified']} at={chain['delivered_at']}"
        )
        if chain.get("withdraw_reason"):
            lines.append(f"  - 撤下原因：{chain['withdraw_reason']}")
        for signoff in chain["signoffs"]:
            covered = ", ".join(
                f"{c['segment_id']}{'✓' if c.get('readable') and c.get('complete') else '✗'}"
                for c in signoff["coverage"]
            )
            lines.append(f"  - 签收 {signoff['signoff_id']} by {signoff['signer']} @ {signoff['signed_at']}：{covered}")
    lines.extend(["", "## 必需段可读与来源", ""])
    for instr in report["instructions"]:
        lines.append(
            f"### {instr['instruction_id']}（manifest {instr['manifest_id']} rev {instr.get('manifest_revision')}）"
        )
        lines.append(
            f"整句组装完整={instr['assembly_complete']}；全部完整可读={instr['all_complete_readable']}；"
            f"缺段={instr['missing_segments']}；不可读={instr['unreadable_segments']}；哈希不符={instr['mismatched_segments']}"
        )
        cap = instr["capacity"]
        lines.append(
            f"屏容：每段页宽 {cap['page_chars']} 字，整句 {cap['assembled_chars']} 字，"
            f"一屏可容={cap['assembled_one_screen_fits']}，分段界面可行={cap['segmented_reader_feasible']}"
        )
        for row in instr["segments"]:
            src = row["source"]
            lines.append(
                f"- 第{row['order']}段 `{row['segment_id']}` = {row['required_text']!r}："
                f"完整可读={'是' if row['complete_readable'] else '否'}；"
                f"来自交接 {src['handoff_id']} / 签收 {src['signoff_id']} / 签件封印 {src['manifest_seal'][:19]}…"
            )
            if row["also_in_withdrawn_handoffs"]:
                lines.append(f"  - 同段也出现在已撤下交接：{', '.join(row['also_in_withdrawn_handoffs'])}（不计入最后交接）")
        lines.append("")
    return "\n".join(lines) + "\n"
