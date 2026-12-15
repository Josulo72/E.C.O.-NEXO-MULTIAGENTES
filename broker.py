"""Durable coordination and human approval gates for Contrapunto."""
import eco_limits
import logging
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import team_flow
from team_project import attachment_view, validate_attachments, workspace as project_workspace

ACTIVE = ("planning", "approval", "working", "synthesis")


class Broker:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.stops = {}
        self.control = ThreadPoolExecutor(max_workers=1, thread_name_prefix="coordinator")
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY, brief TEXT NOT NULL, workspace TEXT NOT NULL,
                    phase TEXT NOT NULL, plan TEXT NOT NULL DEFAULT '',
                    report TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS agents (
                    run_id INTEGER NOT NULL REFERENCES runs(id), slot INTEGER NOT NULL,
                    role TEXT NOT NULL, engine TEXT NOT NULL, model TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued', log TEXT NOT NULL DEFAULT '',
                    result TEXT NOT NULL DEFAULT '', PRIMARY KEY(run_id, slot)
                );
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(agents)")}
            if "standby" not in columns:
                db.execute("ALTER TABLE agents ADD COLUMN standby INTEGER NOT NULL DEFAULT 0")
            if "terminal" not in columns:
                db.execute("ALTER TABLE agents ADD COLUMN terminal INTEGER")
            for name in ("effort", "model_used", "active_role", "role_prompt"):
                if name not in columns:
                    db.execute(f"ALTER TABLE agents ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")

            db.executescript(team_flow.SCHEMA)

            # Recovery only presents an existing confirmation button. Startup never invokes a model.
            db.execute("INSERT OR IGNORE INTO team_restart SELECT id,phase FROM runs WHERE phase IN ('planning','working','synthesis') AND id IN (SELECT run_id FROM team_v2)")
            db.execute("UPDATE runs SET phase='approval' WHERE id IN (SELECT run_id FROM team_restart) AND phase IN ('planning','working','synthesis')")
            db.execute("UPDATE runs SET phase='error',error='Ejecución anterior sin punto de recuperación.' WHERE phase IN ('planning','working','synthesis')")
            db.execute("UPDATE agents SET status='queued' WHERE status='running' AND run_id IN (SELECT run_id FROM team_restart)")
            db.execute("UPDATE agents SET status='stopped' WHERE status IN ('queued','running') AND run_id IN (SELECT id FROM runs WHERE phase='error')")

            # Only retry the rollback of an interrupted batch, never apply a failed proposal.
            db.execute("UPDATE runs SET phase='delivered' WHERE phase='partial' AND id IN "
                       "(SELECT run_id FROM file_intent WHERE phase='rollback')")
            pending=[r[0] for r in db.execute("SELECT id FROM runs WHERE phase='delivered' AND "
                       "(id IN (SELECT run_id FROM team_autonomous) OR id IN (SELECT run_id FROM file_intent))")]
        for rid in pending:team_flow.apply_reviewed(self,rid)

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def recent(self):
        with self.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id, brief, phase FROM runs ORDER BY id DESC LIMIT 50"
            )]

    def get(self, run_id):
        with self.db() as db:
            db.execute("BEGIN")
            run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise LookupError("El encargo no existe.")
            agents = db.execute("SELECT * FROM agents WHERE run_id=? ORDER BY slot", (run_id,))
            result=dict(run) | {"agents": [dict(agent) for agent in agents]}
            result["attachmentNames"] = [row[0] for row in db.execute(
                "SELECT name FROM team_attachments WHERE run_id=? ORDER BY rowid", (run_id,))]
            automatic=db.execute("SELECT resumable FROM team_autonomous WHERE run_id=?",(run_id,)).fetchone()
            result["autonomous"]=automatic is not None
            result["resumable"]=bool(automatic and automatic[0] and result["phase"]=="stopped")
            notes=list(db.execute("SELECT text FROM team_instructions WHERE run_id=? ORDER BY seq",(run_id,)))
            result["instruction_seq"]=len(notes)
            if notes:result["brief"]+="\n\nInstrucciones adicionales del usuario:\n"+"\n".join(r[0] for r in notes)
            result["can_accept"] = result["phase"] == "delivered" and not team_flow.completion_gaps(db, run_id, result["brief"])
            paused=db.execute("SELECT phase FROM team_restart WHERE run_id=?",(run_id,)).fetchone()
            if paused and result["phase"]=="approval":
                result["plan"]="Ejecución interrumpida. Pulsa Aprobar para reanudar desde el último paso guardado.\n\n"+result["plan"]
            return result

    def attachments(self, run_id, preview=False):
        from team_project import PAGE, resolve, Stream, text_page, binary_summary
        with self.db() as db:
            result=[]
            for name,value in db.execute(
                    "SELECT name,content FROM team_attachments WHERE run_id=? ORDER BY rowid",(run_id,)):
                data=resolve(db,value,run_id)
                if isinstance(data,Stream):
                    if preview:
                        if data.kind!="text":
                            result.append(dict(name=name,summary=binary_summary(data)))
                            continue
                        data=text_page(data,0,PAGE+1)["text"]
                    else:
                        # A lazy value must reopen the connection after this context.
                        def parts(key=value):
                            with self.db() as source:
                                yield from resolve(source,key,run_id).blocks()
                        data.source=parts
                        result.append(dict(name=name,content=data))
                        continue
                result.append(attachment_view(name,data))
            return result

    def export_attachments(self,run_id,out):
        import json,base64
        from team_project import resolve,is_binary,chunks,as_text
        with self.db() as db:
            out.write(b"[")
            first=True
            for name,value in db.execute(
                    "SELECT name,content FROM team_attachments WHERE run_id=? ORDER BY rowid",(run_id,)):
                data=resolve(db,value,run_id)
                if not first:
                    out.write(b",")
                first=False
                out.write(b'{"name":'+json.dumps(name).encode())
                if is_binary(data):
                    out.write(b',"base64":"')
                    tail=b""
                    for part in chunks(data):
                        part=tail+part
                        split=len(part)//3*3
                        out.write(base64.b64encode(part[:split]))
                        tail=part[split:]
                    out.write(base64.b64encode(tail))
                else:
                    out.write(b',"content":"')
                    for part in as_text(data):
                        out.write(json.dumps(part,ensure_ascii=False)[1:-1].encode())
                out.write(b'"}')
            out.write(b"]")

    def create(self, brief, workspace, agents, attachments=()):
        attachments = validate_attachments(attachments)
        workspace = project_workspace(workspace)
        with self.lock:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                active = db.execute(
                    "SELECT 1 FROM runs WHERE phase IN (?,?,?,?)", ACTIVE
                ).fetchone()
                if active:
                    raise RuntimeError("Resuelve o detén el encargo activo antes de crear otro.")
                cursor = db.execute(
                    "INSERT INTO runs(brief, workspace, phase) VALUES(?,?,'planning')",
                    (brief, str(workspace)),
                )
                run_id = cursor.lastrowid
                from team_project import directory_id
                db.execute("INSERT INTO team_roots VALUES(?,?,?)",
                           (run_id,str(workspace),json.dumps(directory_id(workspace))))
                from team_project import store_value
                for doc in attachments:
                    value=store_value(db,run_id,doc["content"])
                    db.execute("INSERT INTO team_attachments(run_id,name,content) VALUES(?,?,?)",
                               (run_id,doc["name"],value))
                db.execute("INSERT INTO team_autonomous(run_id) VALUES(?)",(run_id,))
                db.execute("INSERT INTO team_v2 VALUES(?)",(run_id,))
                db.executemany(
                    "INSERT INTO agents(run_id,slot,role,engine,model,effort,role_prompt,terminal,standby,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    [(run_id, slot, agent["role"], agent["engine"], agent["model"],
                      agent.get("effort", ""), agent.get("rolePrompt", ""), agent.get("terminal", slot),
                      int(bool(agent.get("standby"))), "standby" if agent.get("standby") else "queued")
                     for slot, agent in enumerate(agents)],
                )
            stop = self.stops[run_id] = threading.Event()
            self.control.submit(self.execute_phase, self.plan, run_id, stop)
        return run_id

    def approve(self, run_id):
        with self.lock:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                paused=db.execute("SELECT phase FROM team_restart WHERE run_id=?",(run_id,)).fetchone()
                saved=db.execute("SELECT resumable FROM team_autonomous WHERE run_id=?",(run_id,)).fetchone()
                phase=paused[0] if paused else (saved[0] if saved and saved[0] else "working")
                if db.execute("SELECT 1 FROM runs WHERE id!=? AND phase IN (?,?,?,?)",(run_id,*ACTIVE)).fetchone():
                    raise RuntimeError("Ya hay otro encargo en marcha.")
                changed=db.execute("UPDATE runs SET phase=? WHERE id=? AND (phase='approval' OR (phase='stopped' AND ?))",(phase,run_id,bool(saved and saved[0]))).rowcount
                if not changed:raise RuntimeError("Este encargo no está pendiente de reanudación.")
                db.execute("UPDATE team_autonomous SET resumable=NULL WHERE run_id=?",(run_id,))
                db.execute("UPDATE agents SET status='queued' WHERE run_id=? AND status='stopped'",(run_id,))
                db.execute("DELETE FROM team_restart WHERE run_id=?",(run_id,))
                db.execute("INSERT OR IGNORE INTO team_v2 VALUES(?)",(run_id,))
            stop=self.stops[run_id]=threading.Event()
            self.control.submit(self.execute_phase,self.plan if phase=="planning" else self.work,run_id,stop)

    def instruct(self,run_id,message):
        message=team_flow.label(message,eco_limits.inputs()["brief"])
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT phase FROM runs JOIN team_autonomous ON run_id=id WHERE id=?",(run_id,)).fetchone()
            if not row or row[0] not in ("planning","working","synthesis"):
                raise RuntimeError("El encargo no está en marcha.")
            db.execute("INSERT INTO team_instructions SELECT ?,count(*)+1,? FROM team_instructions WHERE run_id=?",(run_id,message,run_id))

    def accept(self, run_id):
        return team_flow.accept(self, run_id)

    def stop(self, run_id):
        with self.lock:
            if run_id in self.stops:
                self.stops[run_id].set()
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                row=db.execute("SELECT phase FROM runs WHERE id=?",(run_id,)).fetchone()
                if row and row[0] in ("planning","working","synthesis"):
                    db.execute("UPDATE team_autonomous SET resumable=? WHERE run_id=?",(row[0],run_id))
                changed = db.execute(
                    "UPDATE runs SET phase='stopped' WHERE id=? AND phase IN (?,?,?,?)", (run_id, *ACTIVE)
                ).rowcount
                if not changed:
                    raise RuntimeError("Este encargo ya ha terminado.")
                db.execute("DELETE FROM team_restart WHERE run_id=?",(run_id,))
                db.execute(
                    "UPDATE agents SET status='stopped' WHERE run_id=? AND status IN ('queued', 'running')",
                    (run_id,),
                )

    def execute_phase(self, action, run_id, stop):
        try:
            action(run_id, stop)
        except Exception as error:
            if stop.is_set():return
            logging.exception("Fallo al coordinar el encargo %s", run_id)
            with self.db() as db:
                db.execute(
                    "UPDATE runs SET phase='error', error=? WHERE id=? AND phase IN (?,?,?,?)",
                    (str(error), run_id, *ACTIVE),
                )
                db.execute(
                    "UPDATE agents SET status='stopped' WHERE run_id=? AND status IN ('queued', 'running')",
                    (run_id,),
                )
        finally:
            with self.lock:
                if self.stops.get(run_id) is stop:
                    self.stops.pop(run_id)

    def plan(self, run_id, stop):
        return team_flow.plan(self, run_id, stop)

    def work(self, run_id, stop):
        return team_flow.work(self, run_id, stop)

    def close(self):
        with self.lock:
            for stop in self.stops.values():
                stop.set()
        self.control.shutdown(wait=True, cancel_futures=True)
