import hashlib
from pathlib import Path
import subprocess
from .contracts import Fragment

SUFFIXES={".md",".txt",".rst",".cpp",".hpp",".h",".c",".py",".cmake",".json",".yaml",".yml",".pdf"}
def chunks(source,text,lines=60):
    rows=text.splitlines()
    for i in range(0,len(rows),lines):
        block="\n".join(rows[i:i+lines])
        for offset in range(0,len(block),12000):
            part=block[offset:offset+12000]
            if part.strip():
                yield Fragment(source=source,text=part,line=i+1+block[:offset].count("\n"))
def documents(root):
    root=Path(root).resolve()
    if (root/".git").exists():
        paths=[root/p for p in subprocess.check_output(["git","-C",str(root),"ls-files","-z"],text=True).split("\0") if p]
    else:
        paths=root.rglob("*")
    for path in paths:
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        if any(p.startswith(".") or p in {"build","node_modules","data"} for p in path.relative_to(root).parts):
            continue
        if path.suffix.lower() not in SUFFIXES or path.stat().st_size>5_000_000:
            continue
        if path.suffix.lower()==".pdf":
            import pymupdf
            with pymupdf.open(path) as doc:
                text="\n".join(p.get_text() for p in doc)
        else:
            text=path.read_text(errors="replace")
        source=str(path)
        yield source,hashlib.sha256(text.encode()).hexdigest(),list(chunks(source,text))
