"""Small bounded metadata-only event contract and project-local export.

No raw request/response data, reasoning, paths, command lines or credentials.
Producers are host-owned. Missing remote events are explicit export gaps.
"""
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import sqlite3
from uuid import UUID, uuid4
import zipfile

from pydantic import BaseModel, ConfigDict, Field

from .project_namespace import ProjectGeneration

MAX_EVENTS = 50_000
MAX_REMOTE_EVENTS = 2048
CODE = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$"


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: int = 1
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    producer: str = Field(pattern=CODE)
    session_id: UUID
    trace_id: UUID
    component: str = Field(pattern=CODE)
    stage: str = Field(pattern=CODE)
    outcome: str = Field(pattern=CODE)
    duration_ms: int | None = Field(default=None, ge=0, le=7*24*3600*1000)
    count: int | None = Field(default=None, ge=0, le=10**9)
    sequence: int | None = Field(default=None, ge=1)


class RemoteEvents:
    def __init__(self):
        self.events = deque(maxlen=MAX_REMOTE_EVENTS)
        self.sequence = 0

    def append(self, session_id, trace_id, stage, outcome, *, duration_ms=None, count=None):
        self.sequence += 1
        self.events.append(Event(producer="gateway", session_id=session_id, trace_id=trace_id,
                                 component="research" if stage=="research" else "inference", stage=stage, outcome=outcome,
                                 duration_ms=duration_ms, count=count, sequence=self.sequence))

    def export(self):
        return {"events": [x.model_dump(mode="json") for x in self.events],
                "lost": self.sequence - len(self.events)}


class EventStore:
    def __init__(self, path, generation: ProjectGeneration):
        self.path = Path(path)
        self.generation = generation

    def _open(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL,
            component TEXT NOT NULL, outcome TEXT NOT NULL, record TEXT NOT NULL,
            producer TEXT NOT NULL, sequence INTEGER,
            UNIQUE(session,producer,sequence))""")
        db.execute("CREATE TABLE IF NOT EXISTS gaps (id INTEGER PRIMARY KEY CHECK(id=1), count INTEGER NOT NULL)")
        db.execute("INSERT OR IGNORE INTO gaps VALUES(1,0)")
        db.execute("CREATE TABLE IF NOT EXISTS session_info (session TEXT PRIMARY KEY, record TEXT NOT NULL)")
        return db

    def record_session(self, session, *, revision, model, backend, context, output, harness):
        if not isinstance(model, str) or not re_model(model) or not re_model(backend) or not re_model(harness):
            raise ValueError("Invalid public session version metadata")
        record = {"session_id": str(UUID(str(session))), "configuration_revision": revision,
                  "model_alias": model, "backend": backend, "configured_context": context,
                  "configured_output": output, "harness_version": harness, "runtime_version": None}
        with closing(self._open()) as db, db:
            db.execute("INSERT INTO session_info VALUES(?,?)", (str(session), json.dumps(record)))

    def summarize_audit(self, session, audit):
        from .outcomes import GatewayAudit
        validated = GatewayAudit.model_validate(audit)
        summary = {"decisions": validated.decisions, "live_research": validated.live_research,
                   "injected_items": validated.injected_items, "completed_2xx": validated.completed_2xx,
                   "transport_failures": validated.transport_failures,
                   "deep_report_statuses": [r.status for r in validated.deep_reports],
                   "deep_reports_truncated": validated.deep_reports_truncated}
        with closing(self._open()) as db, db:
            item = db.execute("SELECT record FROM session_info WHERE session=?", (str(session),)).fetchone()
            if item:
                record = json.loads(item[0])
                record["gateway_audit"] = summary
                db.execute("UPDATE session_info SET record=? WHERE session=?", (json.dumps(record), str(session)))

    def sessions(self, session=None):
        if not self.path.exists():
            return []
        with closing(self._open()) as db, db:
            sql = "SELECT record FROM session_info"
            return [json.loads(row[0]) for row in db.execute(sql+(" WHERE session=?" if session else ""),
                    (str(UUID(str(session))),) if session else ())]

    def add(self, event):
        self.add_many([event])

    def add_many(self, events, *, lost=0):
        with closing(self._open()) as db, db:
            for event in events:
                event = Event.model_validate(event)
                db.execute("INSERT OR IGNORE INTO events(session,component,outcome,record,producer,sequence) VALUES (?,?,?,?,?,?)",
                           (str(event.session_id), event.component, event.outcome,
                            event.model_dump_json(), event.producer, event.sequence))
            count = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            removed = max(0, count-MAX_EVENTS)
            if removed:
                db.execute("DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY id LIMIT ?)", (removed,))
            db.execute("UPDATE gaps SET count=count+? WHERE id=1", (removed+lost,))

    def snapshot(self, *, session=None, component=None, after=0, errors=False):
        if not self.path.exists():
            return [], 0
        with closing(self._open()) as db, db:
            clauses, values = ["id>?"], [after]
            if session:
                clauses.append("session=?")
                values.append(str(UUID(str(session))))
            if component:
                clauses.append("component=?")
                values.append(component)
            if errors:
                clauses.append("outcome IN ('failed','error','timeout','unavailable','interrupted','retrieval_error','incomplete','unqualified')")
            rows = db.execute("SELECT id,record FROM events WHERE " + " AND ".join(clauses) +
                              " ORDER BY id", values).fetchall()
            lost = db.execute("SELECT count FROM gaps WHERE id=1").fetchone()[0]
            return [{"id": n, **self.generation.model_dump(mode="json"),
                     **Event.model_validate_json(value).model_dump(mode="json")} for n, value in rows], lost

    def bundle(self, output, *, session=None, component=None):
        rows, lost = self.snapshot(session=session, component=component)
        raw = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":"))+"\n" for row in rows).encode()
        manifest = {"schema": 1, **self.generation.model_dump(mode="json"), "session": session,
                    "sessions": self.sessions(session),
                    "component": component, "events": len(rows), "known_lost": lost,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "coverage": "host events and collected gateway spans; uncollected/crashed sessions and backend queue telemetry may be missing"}
        # Exclusive output creation; no existing user artifact gets replaced.
        with Path(output).open("xb") as file, zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("events.jsonl", raw)
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        return manifest


def host_event(session, stage, outcome, *, component="project", trace=None, duration_ms=None, count=None):
    return Event(producer="worker", session_id=session, trace_id=trace or uuid4(),
                 component=component, stage=stage, outcome=outcome,
                 duration_ms=duration_ms, count=count)


def re_model(value):
    import re
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,199}", value) is not None
