"""Read only project-local nono audit event metadata.

Upstream alpha NDJSON envelope: sequence (zero-based), event.type, event
payload. Do not export commands, arguments, URLs, paths, credentials,
decision reasons, raw hashes or file contents. Native audit signatures/ledger
are not verified by this adapter. In the writable project runtime records are
observations, not trusted evidence.
"""
from datetime import datetime,timezone
from pathlib import Path
import hashlib
from uuid import uuid5,UUID
import json
import os
import re
import stat
import time

from .project_events import Event,host_event

# nono 0.83 stores sessions directly under the audit root. Retain the
# previously supported nested layout, but never discover host-global audit logs.
ROOTS=(("agent","state","nono","audit"),
       ("agent","state","nono","audit","sessions"),
       ("agent","home",".nono","audit"),
       ("agent","home",".nono","audit","sessions"))
DIR_FLAGS=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
FILE_FLAGS=os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC
MAX_STREAMS=64
MAX_DIR_ENTRIES=4096
MAX_TOTAL=16*1024*1024
MAX_LINE=128*1024
PAGE=128*1024
TYPES={"session_started":"started","session_ended":"completed",
       "capability_decision":"observed","url_open":"observed","network":"observed",
       "sandbox_runtime":"observed","command_policy":"observed",
       "decision_acknowledgement":"observed","decision_outcome":"observed"}
DECISIONS={"allow":"allowed","allowed":"allowed","deny":"denied","denied":"denied",
           "approve_requested":"pending","approve_granted":"allowed","approve_denied":"denied",
           "approve_timeout":"timeout","Granted":"allowed","GrantedForSession":"allowed",
           "Denied":"denied","DeniedForSession":"denied"}

COMMAND_DECISIONS={**{name:"allowed" for name in ("allowed","respond","capture","exec","capture_credential","capture_credential_cached")},
                   **{name:"denied" for name in ("denied","invocation_denied","invocation_approve_denied","approve_denied")},
                   **{name:"pending" for name in ("approve_granted","invocation_allowed","invocation_approve_granted")}}
SAFE_COMMANDS=frozenset("bash sh zsh git python python3 node npm npx bun cmake ctest ninja make gcc g++ clang clang++ clangd rg grep sed awk find cat ls mkdir cp mv rm curl wget java javac cargo rustc go docker podman chromium google-chrome opencode nono".split())

def command_name(value,stream):
    if not isinstance(value,str) or not 1<=len(value)<=4096:return None
    if value in SAFE_COMMANDS:return value
    return "unknown_"+hashlib.sha256((str(stream)+value).encode(errors="replace")).hexdigest()[:16]


def nested(value):
    return value if isinstance(value,dict) else {}

def timestamp(payload):
    item=nested(payload.get("event")) or nested(payload.get("entry"))
    value=payload.get("started",payload.get("ended",item.get("timestamp")))
    try:
        if isinstance(value,str) and len(value)<=64:
            result=datetime.fromisoformat(value.replace("Z","+00:00"))
            if result.tzinfo is None: raise ValueError
        elif isinstance(value,dict) and type(value.get("secs_since_epoch")) is int:
            ns=value.get("nanos_since_epoch",0)
            if type(ns) is not int or not 0<=ns<10**9: raise ValueError
            result=datetime.fromtimestamp(value["secs_since_epoch"]+ns/1e9,timezone.utc)
        elif type(item.get("timestamp_unix_ms")) is int:
            result=datetime.fromtimestamp(item["timestamp_unix_ms"]/1000,timezone.utc)
        else:
            raise ValueError
        if not 0<=result.timestamp()<=time.time()+300: raise ValueError
        return result,"source"
    except (ValueError,TypeError,OverflowError,OSError):
        return datetime.now(timezone.utc),"ingested"


def parse_event(raw,session,stream,expected):
    value=json.loads(raw)
    if not isinstance(value,dict) or type(value.get("sequence")) is not int:
        raise ValueError("Malformed nono audit record")
    seq=value["sequence"]
    if not expected<=seq<10**9: raise ValueError("Nono audit sequence mismatch")
    payload=value.get("event")
    if not isinstance(payload,dict) or not isinstance(payload.get("type"),str):
        raise ValueError("Malformed nono audit payload")
    kind=payload["type"]
    outcome=TYPES.get(kind,"unclassified")
    stage="audit_"+kind if kind in TYPES else "audit_other"
    item=nested(payload.get("event")) or nested(payload.get("entry"))
    decision=item.get("decision")
    if isinstance(decision,dict) and len(decision)==1:
        decision=next(iter(decision))
    if kind in ("network","command_policy","capability_decision"):
        mapping=COMMAND_DECISIONS if kind=="command_policy" else DECISIONS
        outcome=mapping.get(decision,"unclassified") if isinstance(decision,str) else "unclassified"
    if kind=="sandbox_runtime":
        mediated=item.get("tool_sandbox_active")
        outcome="mediated" if mediated is True else "unmediated" if mediated is False else "observed"
    if kind=="session_ended":
        code=payload.get("exit_code")
        outcome="completed" if type(code) is int and code==0 else "failed" if type(code) is int else "incomplete"
    if kind=="url_open":
        outcome="completed" if payload.get("success") is True else "failed" if payload.get("success") is False else "incomplete"
    if kind=="decision_acknowledgement":
        outcome="observed" if payload.get("acknowledged") is True else "incomplete"
    when,basis=timestamp(payload)
    duration=item.get("duration_ms")
    duration=duration if type(duration) is int and 0<=duration<=7*24*3600*1000 else None
    return Event(producer="nono_audit_observed",component="nono",stage=stage,outcome=outcome,
                 session_id=session,trace_id=stream,stream_id=stream,sequence=seq+1,
                 span_id=uuid5(stream,str(seq)),timestamp=when,timestamp_basis=basis,duration_ms=duration,
                 operation=command_name(item.get("command"),stream) if kind=="command_policy" else None),seq+1,seq-expected


def open_dir(root,parts):
    fd=os.open(root,DIR_FLAGS)
    try:
        for part in parts:
            child=os.open(part,DIR_FLAGS,dir_fd=fd)
            os.close(fd);fd=child
        return fd
    except BaseException:
        os.close(fd);raise


class AuditStream:
    def __init__(self,fd,stream):
        self.fd=fd
        self.stream=stream
        self.offset=0
        self.expected=0
        self.partial=b""
        self.discard=False
        self.ended=False
        self.failed=False

    def read(self,session,limit):
        info=os.fstat(self.fd)
        if info.st_nlink!=1 or info.st_size<self.offset:
            self.failed=True;return [],0,1,0
        data=os.pread(self.fd,min(PAGE,limit),self.offset)
        if not data:return [],0,0,0
        self.offset+=len(data)
        rows=[];bad=lost=0
        lines=data.split(b"\n")
        for i,line in enumerate(lines):
            final=i==len(lines)-1
            if self.discard:
                if not final:self.discard=False
                continue
            line=self.partial+line;self.partial=b""
            if len(line)>MAX_LINE:
                bad+=1;self.discard=final;continue
            if final:
                self.partial=line;continue
            try:
                event,self.expected,missing=parse_event(line,session,self.stream,self.expected)
                lost+=missing
                if event.stage=="audit_session_ended":self.ended=True
                rows.append(event)
            except (ValueError,TypeError,OverflowError,RecursionError):
                bad+=1
        return rows,lost,bad,len(data)


class NonoAuditObserver:
    def __init__(self,store,session,runtime):
        self.store,self.session,self.runtime=store,UUID(str(session)),Path(runtime)
        self.streams={}
        self.baseline=set()
        self.total=0
        self.warned=set()
        self.seen=0
        self._scan(initial=True)

    def marker(self,stage,outcome,count=None):
        if stage in self.warned:return
        self.warned.add(stage)
        self.store.add(host_event(self.session,stage,outcome,component="observability",count=count))

    def _scan(self,initial=False):
        for parts in ROOTS:
            try: folder=open_dir(self.runtime,parts)
            except FileNotFoundError:continue
            except OSError:
                self.marker("nono_audit_directory","incomplete");continue
            try:
                with os.scandir(folder) as names:
                    for idx,item in enumerate(names):
                        if idx>=MAX_DIR_ENTRIES:
                            self.marker("nono_audit_inventory_limit","incomplete")
                            # A truncated baseline cannot safely assign later sessions.
                            if initial:self.total=MAX_TOTAL
                            break
                        name=item.name
                        if name in (".","..") or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}",name):continue
                        # The nested layout is scanned separately; ledger and
                        # other regular files are not per-session directories.
                        if parts[-1]=="audit" and name=="sessions":continue
                        try:
                            if not item.is_dir(follow_symlinks=False) and not item.is_symlink():continue
                        except OSError:
                            self.marker("nono_audit_unreadable","incomplete");continue
                        key=(parts,name)
                        if initial:
                            self.baseline.add(key);continue
                        if key in self.baseline or key in self.streams:continue
                        if len(self.streams)>=MAX_STREAMS:
                            self.marker("nono_audit_stream_limit","incomplete");return
                        try:
                            directory=os.open(name,DIR_FLAGS,dir_fd=folder)
                            try:fd=os.open("audit-events.ndjson",FILE_FLAGS,dir_fd=directory)
                            finally:os.close(directory)
                            info=os.fstat(fd)
                            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_nlink!=1:
                                os.close(fd);raise ValueError("Unsafe nono audit record")
                            stream=uuid5(self.session,"nono:"+"/".join(parts)+":"+name)
                            self.streams[key]=AuditStream(fd,stream)
                        except FileNotFoundError:continue # a new session may still be starting
                        except (OSError,ValueError):
                            self.marker("nono_audit_unreadable","incomplete")
            finally:os.close(folder)

    def poll(self,final=False):
        self._scan()
        for stream in self.streams.values():
            if stream.failed:continue
            for _ in range(MAX_TOTAL//PAGE+1 if final else 1):
                if self.total>=MAX_TOTAL:
                    self.marker("nono_audit_byte_limit","incomplete");return
                rows,lost,bad,size=stream.read(self.session,MAX_TOTAL-self.total)
                self.total+=size
                self.seen+=len(rows)
                if rows or lost or bad:self.store.ingest_tool_observations(self.session,rows,invalid=bad)
                if bad or lost:self.marker("nono_audit_gap","incomplete")
                if not size:break

    def finish(self):
        try:
            self.poll(final=True)
            if not self.seen:self.marker("nono_audit_coverage","unavailable")
            elif any(s.failed or s.partial or s.discard or not s.ended for s in self.streams.values()):
                self.marker("nono_audit_unclosed","incomplete")
        finally:
            for stream in self.streams.values():os.close(stream.fd)
            self.streams.clear()
