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
    stream_id: UUID | None = None


class RemoteEvents:
    def __init__(self):
        self.events = deque(maxlen=MAX_REMOTE_EVENTS)
        self.sequence = 0
        self.stream_id = uuid4()

    def append(self, session_id, trace_id, stage, outcome, *, duration_ms=None, count=None, component=None):
        self.sequence += 1
        self.events.append(Event(producer="gateway", session_id=session_id, trace_id=trace_id,
                                 component=component or ("research" if stage=="research" else "inference"), stage=stage, outcome=outcome,
                                 duration_ms=duration_ms, count=count, sequence=self.sequence,
                                 stream_id=self.stream_id))

    def export(self, *, after=0):
        lost = self.sequence - len(self.events)
        start = max(lost, min(after, self.sequence))
        return {"stream_id": str(self.stream_id), "start": start,
                "events": [x.model_dump(mode="json") for x in self.events if x.sequence > start],
                "lost": lost}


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
        db.execute("""CREATE TABLE IF NOT EXISTS remote_cursors (
            session TEXT NOT NULL, stream TEXT NOT NULL, sequence INTEGER NOT NULL,
            PRIMARY KEY(session,stream))""")
        db.commit()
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

    @staticmethod
    def _insert(db, events):
        for event in events:
            event = Event.model_validate(event)
            # Old databases already have a uniqueness constraint on the
            # producer column. Namespace the internal key by producer instance
            # without changing the externally visible component/producer.
            producer = event.producer + (":" + str(event.stream_id) if event.stream_id else "")
            db.execute("INSERT OR IGNORE INTO events(session,component,outcome,record,producer,sequence) VALUES (?,?,?,?,?,?)",
                       (str(event.session_id), event.component, event.outcome,
                        event.model_dump_json(), producer, event.sequence))

    @staticmethod
    def _account(db, lost):
        count = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        removed = max(0, count-MAX_EVENTS)
        if removed:
            db.execute("DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY id LIMIT ?)", (removed,))
        db.execute("UPDATE gaps SET count=count+? WHERE id=1", (removed+lost,))

    def add_many(self, events, *, lost=0):
        with closing(self._open()) as db, db:
            self._insert(db, events)
            self._account(db, lost)

    def ingest_gateway(self, session, value):
        """Atomically ingest a bounded remote window and count missing spans once."""
        session = UUID(str(session))
        stream = UUID(value["stream_id"])
        records, lost = value["events"], value["lost"]
        start = value.get("start", lost)
        if (not isinstance(records, list) or len(records) > MAX_REMOTE_EVENTS or
                type(lost) is not int or type(start) is not int or
                not 0 <= lost <= start < 2**63 - MAX_REMOTE_EVENTS):
            raise ValueError("Invalid gateway trace window")
        events = [Event.model_validate(record) for record in records]
        if any(event.session_id != session or event.stream_id != stream or
               event.producer != "gateway" or event.sequence != start+i
               for i, event in enumerate(events, 1)):
            raise ValueError("Gateway project trace scope or sequence mismatch")
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT sequence FROM remote_cursors WHERE session=? AND stream=?",
                             (str(session), str(stream))).fetchone()
            seen = row[0] if row else 0
            end = start + len(events)
            if start > max(lost, seen):
                raise ValueError("Gateway response skipped unacknowledged sequences")
            if end <= seen:
                return str(stream), seen
            self._insert(db, [event for event in events if event.sequence > seen])
            self._account(db, max(0, lost-seen))
            db.execute("INSERT INTO remote_cursors VALUES(?,?,?) ON CONFLICT(session,stream) DO UPDATE SET sequence=excluded.sequence",
                       (str(session), str(stream), end))
            return str(stream), end

    def snapshot(self, *, session=None, component=None, after=0, errors=False, limit=MAX_EVENTS):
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
                              " ORDER BY id LIMIT ?", [*values, max(1,min(limit,MAX_EVENTS))]).fetchall()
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
                    "coverage": "host lifecycle, gateway/research and Knowledge API spans; internal tool operations, broker engine internals, uncollected/crashed sessions and backend queue telemetry may be missing"}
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
