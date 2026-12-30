"""Owner-only reader for the sandbox metadata journal.

Keep the descriptor opened before launch. The untrusted sandbox cannot redirect
host reads through a symlink or elect a different project/session. Collection
is bounded, replay is idempotent and coverage gaps are explicit.
"""
from contextlib import contextmanager
from pathlib import Path
from threading import Event as StopEvent, Thread
from uuid import UUID, uuid4
import os
import sqlite3
import stat
import sys
import time

from .project_events import host_event
from .tool_telemetry import Observation,JOURNAL_ENV,MAX_LINE,MAX_JOURNAL,WRITER_LIMIT,MAX_STREAMS

READ_BYTES=256*1024

class ToolCollector:
    def __init__(self,store,session,runtime,*,interval=1,expect_opencode=True):
        self.store,self.session=store,UUID(str(session))
        self.runtime=Path(runtime)
        self.folder=self.runtime/"agent"
        self.name="tool-events-"+str(self.session)+".jsonl"
        self.path=self.folder/self.name
        self.interval=interval
        self.expect_opencode=expect_opencode
        self.offset=0
        self.partial=b""
        self.discard=False
        self.sequences={}
        self.pending={}
        self.ready=False
        self.stopped=StopEvent()
        self.thread=None
        self.capacity=False
        self.failed=False
        self.fd=None
        self.parent_fd=None
        self.nono=None
        self.recovering=False

    def _marker(self,stage,outcome,count=None):
        self.store.add(host_event(self.session,stage,outcome,component="observability",count=count))

    def _open(self,recover=False):
        self.parent_fd=os.open(self.folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC
            if not recover: flags|=os.O_CREAT|os.O_EXCL
            self.fd=os.open(self.name,flags,0o600,dir_fd=self.parent_fd)
            info=os.fstat(self.fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
                raise ValueError("Unsafe tool journal")
        except BaseException:
            self._close()
            raise

    def _close(self):
        for name in ("fd","parent_fd"):
            value=getattr(self,name)
            if value is not None:
                os.close(value)
                setattr(self,name,None)

    def _read(self):
        info=os.fstat(self.fd)
        if info.st_size<self.offset or info.st_nlink!=1:
            if not self.capacity:
                self._marker("tool_journal_changed","incomplete")
                self.capacity=True
            return False
        if info.st_size>=WRITER_LIMIT-MAX_LINE and not self.capacity:
            self._marker("tool_journal_capacity","incomplete")
            self.capacity=True
        if self.offset>=MAX_JOURNAL:
            return False
        data=os.pread(self.fd,min(READ_BYTES,MAX_JOURNAL-self.offset),self.offset)
        if not data:
            return False
        # A partial write is retried until the newline arrives. A huge malformed
        # line is discarded across chunks, never retained in memory or exported.
        lines=data.split(b"\n")
        rows=[]
        bad=lost=0
        # Keep state transactional with the committed database write: if it
        # fails the collector reports a persistence gap, never replays garbage.
        for i,line in enumerate(lines):
            final=i==len(lines)-1
            if self.discard:
                if not final: self.discard=False
                continue
            line=self.partial+line
            self.partial=b""
            if len(line)>MAX_LINE:
                bad+=1
                self.discard=final
                continue
            if final:
                self.partial=line
                continue
            try:
                observation=Observation.model_validate_json(line)
                event=observation.event(self.session)
                key=(event.producer,event.stream_id)
                if key not in self.sequences and len(self.sequences)>=MAX_STREAMS:
                    raise ValueError("Too many tool journal producers")
                previous=self.sequences.get(key,0)
                if event.sequence<=previous:
                    raise ValueError("Tool sequence replay or reordering")
                lost+=event.sequence-previous-1
                self.sequences[key]=event.sequence
                if event.producer=="opencode_hook" and event.stage=="hook_registration" and event.outcome=="ready":
                    self.ready=True
                span=(event.producer,event.stream_id,event.span_id)
                if event.outcome=="started":
                    if len(self.pending)<4096: self.pending[span]=event
                    else: bad+=1
                elif event.outcome in ("completed","failed","interrupted","incomplete","timeout"):
                    self.pending.pop(span,None)
                rows.append(event)
            except (ValueError,TypeError,OverflowError):
                bad+=1
        self.offset+=len(data)
        committed_lost=self.store.ingest_tool_observations(self.session,rows,invalid=bad if not self.recovering else 0)
        if bad:
            self._marker("tool_journal_invalid","incomplete",count=min(bad,10**9))
        if committed_lost:
            self._marker("tool_journal_sequence_gap","incomplete",count=min(committed_lost,10**9))
        return True

    def _run(self):
        while not self.stopped.is_set():
            try:
                self._read()
                if self.nono: self.nono.poll()
            except (OSError,ValueError,sqlite3.Error):
                if not self.failed:
                    print("Warning: tool observation collection unavailable.",file=sys.stderr)
                self.failed=True
            if self.stopped.wait(self.interval):
                return

    def __enter__(self):
        self._open()
        from .nono_audit_observer import NonoAuditObserver
        try:
            self.nono=NonoAuditObserver(self.store,self.session,self.runtime)
        except (OSError,ValueError,sqlite3.Error):
            self._close()
            raise
        self.thread=Thread(target=self._run,name="project-tool-collector",daemon=True)
        self.thread.start()
        return self

    def finish(self):
        try:
            # At most MAX_JOURNAL/READ_BYTES passes; no dependence on child exit.
            for _ in range(MAX_JOURNAL//READ_BYTES+1):
                if not self._read(): break
            if self.partial or self.discard:
                self._marker("tool_journal_partial","incomplete")
            if self.failed:
                self._marker("tool_journal_persistence","incomplete")
            if self.expect_opencode and not self.ready:
                self._marker("opencode_hook_coverage","unavailable")
            # Mark unclosed starts as interrupted, not as successful or failed
            # tool results. The actual last state may have been lost.
            from .project_events import Event
            closed=set()
            if self.recovering:
                closed={row["span_id"] for row in self.store.snapshot(session=self.session,producer="worker")[0]
                        if row["outcome"]=="interrupted" and row["span_id"]}
            remaining=[Event(producer="worker",component=e.component,stage=e.stage,
                             outcome="interrupted",session_id=self.session,trace_id=e.trace_id,
                             span_id=e.span_id,parent_span_id=e.parent_span_id,
                             agent_conversation_id=e.agent_conversation_id,agent_message_id=e.agent_message_id,
                             tool_call_id=e.tool_call_id) for e in self.pending.values() if str(e.span_id) not in closed]
            if remaining:
                self.store.add_many(remaining)
                self._marker("tool_journal_unclosed","incomplete",count=len(remaining))
        finally:
            try:
                if self.nono: self.nono.finish()
            finally:
                self._close()

    def __exit__(self,*exc):
        self.stopped.set()
        if self.thread: self.thread.join()
        try:
            self.finish()
        except (OSError,ValueError,sqlite3.Error):
            print("Warning: final tool observation collection unavailable.",file=sys.stderr)

@contextmanager
def collect_tools(store,session,runtime,*,expect_opencode=True):
    """Do not fail the workload if the journal cannot be opened."""
    collector=ToolCollector(store,session,runtime,expect_opencode=expect_opencode)
    try:
        collector.__enter__()
    except (OSError,ValueError,sqlite3.Error):
        try:collector._marker("tool_journal_open","unavailable")
        except (OSError,sqlite3.Error):print("Warning: tool journal unavailable.",file=sys.stderr)
        yield
        return
    old=os.environ.get(JOURNAL_ENV)
    os.environ[JOURNAL_ENV]=str(collector.path)
    try:
        yield
    finally:
        if old is None: os.environ.pop(JOURNAL_ENV,None)
        else: os.environ[JOURNAL_ENV]=old
        collector.__exit__(None,None,None)


def recover_tools(store,session,runtime):
    collector=ToolCollector(store,session,runtime)
    collector.recovering=True
    try:
        collector._open(recover=True)
        collector.finish()
        collector._marker("tool_journal_recovered","completed")
    except (OSError,ValueError,sqlite3.Error):
        collector._close()
        try:
            collector._marker("tool_journal_recovery","unavailable")
        except (OSError,sqlite3.Error):
            print("Warning: tool journal recovery unavailable.",file=sys.stderr)
