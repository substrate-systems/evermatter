#!/usr/bin/env bash
# Measures how long short SQLite calls wait for the interpreter beside busy Python threads.
set -uo pipefail
nproc; pip install -q uv 2>&1 | tail -1; mkdir -p /tmp/h
cat > /tmp/h/handover.py <<'PY'
import json,os,sqlite3,statistics as S,sys,tempfile,threading,time
N=2000
db=sqlite3.connect(os.path.join(tempfile.mkdtemp(),"t.db"),check_same_thread=False,isolation_level=None)
db.execute("pragma journal_mode=wal")
for t in "tw": db.execute(f"create table {t}(id integer primary key,a text,b text,c text)")
data=[(i,f"claimed path {i}",f"page {i}","key "*60) for i in range(N)]
db.execute("begin"); db.executemany("insert into t values(?,?,?,?)",data); db.execute("commit")
def rows(): return list(db.execute("select a,b,c from t order by id"))
def packed(): return json.loads(db.execute("select json_group_array(json_array(a,b,c)) from (select a,b,c from t order by id)").fetchone()[0])
def statements():
    for i in range(N): db.execute("select a,b,c from t where id=?",(i,)).fetchone()
def statements_with_work():
    for i in range(N):
        db.execute("select a,b,c from t where id=?",(i,)).fetchone(); s=0
        for q in range(300): s+=q
def write_rows():
    db.execute("begin"); db.execute("delete from w"); db.executemany("insert into w values(?,?,?,?)",data); db.execute("commit")
def write_packed():
    db.execute("begin"); db.execute("delete from w")
    db.execute("insert into w select value->>0,value->>1,value->>2,value->>3 from json_each(?)",(json.dumps(data),)); db.execute("commit")
F=(rows,packed,statements,statements_with_work,write_rows,write_packed)
def spin():
    v=0
    while not stop[0]:
        for s in range(2000): v=(v*31+s)&0xFFFF
print(sys.version.split()[0],"sqlite",sqlite3.sqlite_version,N,"rows or statements, median of 7: wall seconds / own CPU seconds")
for ms in (1.0,0.1):
    sys.setswitchinterval(ms/1000)
    for k in (0,1,2):
        stop=[False]; T=[threading.Thread(target=spin) for _ in range(k)]; [t.start() for t in T]
        out={f.__name__:[] for f in F}
        for _ in range(7):
            for f in F:
                t=time.perf_counter(); c=time.thread_time(); f(); out[f.__name__].append((time.perf_counter()-t,time.thread_time()-c))
        stop[0]=True; [t.join() for t in T]
        print(f"{ms} ms, {k} busy:"," ".join(f"{n} {S.median(x[0] for x in v):.3f}/{S.median(x[1] for x in v):.3f}" for n,v in out.items()),flush=True)
PY
for v in 3.13 3.14; do uv run --no-project --python $v python -I /tmp/h/handover.py; done
