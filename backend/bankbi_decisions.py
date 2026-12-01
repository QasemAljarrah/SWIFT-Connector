"""Release or block held SFTP messages from the decision taken in BankBI.

A message with a possible match is held in 4_ON_HOLD and sent to BankBI (see oracle_export).
The compliance team decides it there; this checker reads the decision back:

    SELECT FINAL_STATUS FROM BI_DWH.PIO_AML_CUSTOMERS WHERE CUS_NUM = :CUS_NUM ...

    FINAL_STATUS = 4  -> the message is blocked  (moved to 5_REJECTED)
    FINAL_STATUS = 2  -> the message is released (moved to its cleared folder)
    anything else     -> still under review in BankBI: the message stays on hold

Both values and the query are set on the Oracle export page. Case Results only shows the
held messages and the decisions (who decided, FINAL_STATUS, when) for viewing and audit.

Held messages without a possible match (held by the duplicate or high-risk country policy)
are never sent to BankBI, so they keep the manual Release / Block decision.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from sqlalchemy import text

from . import oracle_export
from .sftp_service import SFTPHistoryTracker, history_tracker, route_held_record

logger = logging.getLogger("swift_connector.bankbi_decisions")

SOURCE_BANKBI, SOURCE_MANUAL = "BANKBI", "MANUAL"
# Record states shown in Case Results.
WAITING_SEND = "WAITING_SEND"        # not in BankBI yet (the Oracle export has not sent it)
UNDER_REVIEW = "UNDER_REVIEW"        # in BankBI, FINAL_STATUS is neither block nor release
NOT_FOUND = "NOT_FOUND"              # sent, but the decision query returned no row
CHECK_FAILED = "CHECK_FAILED"


class BankBIDecisions:
    def __init__(self, exporter: oracle_export.OracleExporter, database: Callable[[], Any],
                 tracker: SFTPHistoryTracker | None = None,
                 reader: Callable[..., list[Any]] = oracle_export.read_final_statuses,
                 router: Callable[..., dict[str, Any]] = route_held_record):
        self.exporter = exporter
        self._database = database
        self.tracker = tracker or history_tracker
        self._read = reader
        self._route = router
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self.last_run: float | None = None
        self.last_error: str | None = None
        self.last_summary: dict[str, Any] | None = None

    # -- what to look up -----------------------------------------------
    def lookup(self, message_id: int, config: dict[str, Any]) -> dict[str, Any]:
        """Where a held message stands: decided manually, not sent yet, or the BankBI key to read."""
        store, engine = self.exporter._engine()
        results, log = store._qualified("screening_results"), store._qualified("oracle_export_log")
        with engine.connect() as conn:
            hits = conn.execute(text(
                f"SELECT count(*) FROM {results} WHERE message_id = :mid AND screening_status = 'HIT'"),
                {"mid": message_id}).scalar() or 0
            if not hits:
                return {"source": SOURCE_MANUAL}
            sent = conn.execute(text(
                f"SELECT l.cus_num, l.seq_last, l.sent_at FROM {log} l "
                f"JOIN {results} r ON r.result_id = l.result_id "
                f"WHERE r.message_id = :mid AND l.status = 'SENT' AND l.removed_at IS NULL AND l.matches > 0 "
                f"ORDER BY l.sent_at DESC LIMIT 1"), {"mid": message_id}).mappings().first()
        if not sent:
            return {"source": SOURCE_BANKBI, "state": WAITING_SEND}
        number = sent["cus_num"]
        if not number:                    # sent before the log kept CUS_NUM: rebuild it from the message
            message = store.get_result_message(message_id) or {}
            number = oracle_export.cus_num(message, oracle_export.values_for(message, config.get("values")))
        sent_at = sent["sent_at"]
        return {"source": SOURCE_BANKBI, "key": {
            "CUS_NUM": number, "SEQ": int(sent["seq_last"] or 1),
            "DAY_DATE": sent_at.astimezone().date() if sent_at else None}}

    def action_for(self, final_status: Any, config: dict[str, Any]) -> str | None:
        value = None if final_status is None else str(final_status).strip()
        if value == str(config.get("decision_block_status", "4")).strip():
            return "block"
        if value == str(config.get("decision_release_status", "2")).strip():
            return "release"
        return None

    # -- one round -----------------------------------------------------
    def run_once(self, force: bool = False) -> dict[str, Any]:
        """Read the BankBI decision of every held message and route the decided ones."""
        config = self.exporter.settings.load()
        summary = {"checked": 0, "released": 0, "blocked": 0, "waiting": 0, "errors": []}
        if not config.get("decision_enabled", True) and not force:
            return {**summary, "skipped": "Decisions from BankBI are switched off."}
        if not (config.get("dsn") and config.get("username") and config.get("password")):
            return {**summary, "skipped": "The BankBI (Oracle) connection is not set up."}
        pending = [record for record in self.tracker.pending_reviews() if record.get("message_id") is not None]
        keyed: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for record in pending:
            try:
                where = self.lookup(int(record["message_id"]), config)
            except Exception as exc:
                summary["errors"].append(f"{record.get('filename')}: {exc}")
                continue
            if where["source"] == SOURCE_MANUAL:
                self._note(record, {"decision_source": SOURCE_MANUAL, "bankbi_state": None})
            elif "key" not in where:
                summary["waiting"] += 1
                self._note(record, {"decision_source": SOURCE_BANKBI, "bankbi_state": where["state"],
                                    "bankbi_checked_at": time.time()})
            elif where["key"]["CUS_NUM"]:
                keyed.append((record, where["key"]))
        if keyed:
            try:
                statuses = self._read(config, [key for _, key in keyed])
            except Exception as exc:
                message = str(exc) if isinstance(exc, oracle_export.ExportError) else oracle_export._oracle_message(exc)
                for record, key in keyed:
                    self._note(record, {"decision_source": SOURCE_BANKBI, "bankbi_state": CHECK_FAILED,
                                        "bankbi_cus_num": key["CUS_NUM"], "bankbi_error": message[:300],
                                        "bankbi_checked_at": time.time()})
                summary["errors"].append(message)
                keyed, statuses = [], []
            for (record, key), final_status in zip(keyed, statuses):
                summary["checked"] += 1
                action = self.action_for(final_status, config)
                info = {"decision_source": SOURCE_BANKBI, "bankbi_cus_num": key["CUS_NUM"],
                        "bankbi_final_status": final_status, "bankbi_checked_at": time.time(), "bankbi_error": None}
                if action is None:
                    summary["waiting"] += 1
                    self._note(record, {**info, "bankbi_state": NOT_FOUND if final_status is None else UNDER_REVIEW})
                    continue
                try:
                    self._route(record["id"], action, "BankBI", {**info, "bankbi_state": "DECIDED"})
                except LookupError:
                    continue              # decided meanwhile
                except Exception as exc:
                    self._note(record, {**info, "bankbi_state": CHECK_FAILED,
                                        "bankbi_error": f"Decision {action} read from BankBI, but the file could not be moved: {exc}"[:300]})
                    summary["errors"].append(f"{record.get('filename')}: {exc}")
                    continue
                summary["released" if action == "release" else "blocked"] += 1
                self._audit(record, action, key["CUS_NUM"], final_status)
                logger.info("bankbi_decision record=%s message_id=%s cus_num=%s final_status=%s action=%s",
                            record.get("id"), record.get("message_id"), key["CUS_NUM"], final_status, action)
        self.last_run = time.time()
        self.last_error = summary["errors"][-1] if summary["errors"] else None
        self.last_summary = {key: value for key, value in summary.items() if key != "errors"}
        summary["errors"] = summary["errors"][:5]
        return summary

    def _note(self, record: dict[str, Any], changes: dict[str, Any]) -> None:
        if any(record.get(key) != value for key, value in changes.items() if key != "bankbi_checked_at"):
            self.tracker.update_record(record["id"], changes)
        else:                              # only the check time changed: no file write every round
            record.update(changes)

    def _audit(self, record: dict[str, Any], action: str, number: str, final_status: Any) -> None:
        try:
            store = self._database()
            store.record_event(int(record["message_id"]),
                               "BANKBI_RELEASED" if action == "release" else "BANKBI_BLOCKED",
                               f"{'Released' if action == 'release' else 'Blocked'} from BankBI: "
                               f"PIO_AML_CUSTOMERS.FINAL_STATUS = {final_status} for CUS_NUM {number}. "
                               f"File {record.get('filename')} routed out of 4_ON_HOLD.")
        except Exception as exc:
            logger.warning("bankbi_decision_audit_failed message_id=%s error=%s", record.get("message_id"), exc)

    def manual_allowed(self, record: dict[str, Any]) -> bool:
        """A user may decide a held message only when BankBI does not decide it."""
        config = self.exporter.settings.load()
        if not config.get("decision_enabled", True) or record.get("message_id") is None:
            return True
        try:
            return self.lookup(int(record["message_id"]), config)["source"] == SOURCE_MANUAL
        except Exception:
            return record.get("decision_source") == SOURCE_MANUAL

    # -- background loop -----------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.is_running:
            return
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    async def _loop(self) -> None:
        while True:
            config = self.exporter.settings.load()
            if config.get("decision_enabled", True) and self.tracker.pending_reviews():
                try:
                    await asyncio.to_thread(self.run_once)
                except Exception as exc:   # database down etc.: try again next round
                    self.last_error = str(exc)[:500]
                    logger.warning("bankbi_decision_cycle_failed error=%s", exc)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=int(config.get("interval_seconds") or 30))
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    def status(self) -> dict[str, Any]:
        config = self.exporter.settings.load()
        return {"enabled": bool(config.get("decision_enabled", True)), "running": self.is_running,
                "last_run": self.last_run, "last_error": self.last_error, "last_summary": self.last_summary,
                "block_status": config.get("decision_block_status"),
                "release_status": config.get("decision_release_status")}
