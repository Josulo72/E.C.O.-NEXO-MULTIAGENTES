"""Offline acceptance. No provider or account is contacted."""
import ast
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import contextmanager, ExitStack
from io import BytesIO
from pathlib import Path
from unittest.mock import patch, MagicMock

import broker
import cli_process
import provider_api
import team_checks
import team_flow
import team_project as proj

ENG=("codex","claude","deepseek","openrouter")
def jobs():
    return [
        dict(id="autor",kind="work",slot=1,task="Corregir valor",after=[],files=["dato.txt"]),
        dict(id="lector",kind="work",slot=2,task="Buscar el valor original",after=[],files=[]),
        dict(id="rev",kind="review",slot=3,task="Contrastar evidencia",after=["autor","lector"],files=[])]
# Bound the test harness only. A WSL-mounted Windows volume can take
# minutes to persist every turn of the simulated team.
TEST_WAIT = 240 if os.name == "nt" else 900

class VolumeCapability:
    @classmethod
    def setUpClass(cls):
        # Independently check the kernel capability on the tests' own volume.
        cls.reject_only=False
        if os.name=="nt" or __import__("sys").platform=="darwin":
            return
        import ctypes,errno
        rename=getattr(ctypes.CDLL(None,use_errno=True),"renameat2",None)
        if rename is None:
            cls.reject_only=True
        else:
            with tempfile.TemporaryDirectory() as tmp:
                src,dst=Path(tmp)/"a",Path(tmp)/"b"
                src.write_bytes(b"source")
                if rename(-100,os.fsencode(src),-100,os.fsencode(dst),1):
                    code=ctypes.get_errno()
                    if code not in (errno.EINVAL,errno.ENOSYS,errno.EOPNOTSUPP):
                        raise OSError(code,os.strerror(code))
                    cls.reject_only=True
        print("RENAME_NOREPLACE:", "unsupported, testing rejection" if cls.reject_only else "supported",flush=True)

class Tests(VolumeCapability,unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        base=Path(self.temp.name);self.root=base/"project";self.root.mkdir()
        self.file=self.root/"dato.txt";self.file.write_bytes(b"uno\r\n");self.db=base/"data.sqlite3"
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ,{"ECONEXO2_PROJECT_ROOT":str(self.root),"CONTRAPUNTO_DATA":str(base/"private")}))
        self.stack.enter_context(patch("socket.socket.connect",side_effect=AssertionError("Red prohibida")))
        self.b=broker.Broker(self.db);self.addCleanup(self.b.close)
        self.verdict="pass";self.calls=[];self.planjobs=jobs();self.checks=[]
        self.stack.enter_context(patch.object(cli_process,"run_cli",side_effect=self.fake))
    def fake(self,engine,model,cwd,prompt,append,stop):
        self.assertNotEqual(Path(cwd),self.root)
        log=json.loads(prompt.split("\nObservaciones del servidor y acciones anteriores:\n")[-1])
        self.assertFalse(any("error" in a for a in log),log)
        def end(r,**kv):return dict(op="finish",result=r,**kv)
        if "Eres el coordinador." in prompt:
            self.calls.append(("coord",engine))
            ans=dict(op="list") if not log else end(dict(summary="Plan real",jobs=self.planjobs))
        elif "Tu tarea: " not in prompt:
            self.calls.append(("synth",engine));self.assertIn("autor",prompt)
            ans=end("Síntesis comprobada")
        else:
            task=json.JSONDecoder().raw_decode(prompt.split("Tu tarea: ")[-1])[0];job=task["id"]
            self.calls.append((job,engine)); own=[x for x in log if "action" in x]
            if job=="autor":
                if task.get("revision",1)>1 and self.verdict=="changes_requested":ans=end("Corregido en borrador")
                elif not own:ans=dict(op="read",path="dato.txt")
                elif len(own)==1:
                    self.assertEqual(own[0]["observation"]["text"],"uno\r\n")
                    ans=dict(op="write",path="dato.txt",expected=own[0]["observation"]["sha"],content="dos\r\n")
                else:ans=end("Corregido en borrador")
            elif job=="lector":
                if not own:ans=dict(op="search",text="uno")
                else:
                    self.assertIn("dato.txt:1",str(own));ans=end("Referencia original")
            else:
                entrega=json.loads(next(x["text"] for x in log if x.get("delivery")=="autor"))
                self.assertEqual(entrega["slot"],1);self.assertEqual(entrega["report"],"Corregido en borrador")
                self.assertIn("+dos",entrega["changes"][0]["diff"]);self.assertEqual(self.file.read_bytes(),b"uno\r\n")
                if not own:ans=dict(op="read",path="dato.txt")
                else:
                    self.assertEqual(own[0]["observation"]["text"],"dos\r\n")
                    ans=end("Revisión con diferencias",verdict=("pass" if task["revision"]>=5 else self.verdict))
        return json.dumps(ans,ensure_ascii=False)
    def exchange(self,engines=ENG):
        agents=[dict(engine=e,model="",role=str(n)) for n,e in enumerate(engines)]
        rid=self.b.create("Corregir y revisar",self.root,agents)
        self.b.control.submit(lambda:None).result(timeout=TEST_WAIT)
        run=self.b.get(rid)
        self.assertIn("dato.txt",run["plan"],run["error"])
        return rid,self.b.get(rid)
    def rotation(self,n):
        order=ENG[n:]+ENG[:n];rid,r=self.exchange(order)
        self.assertEqual(r["phase"],"accepted",r["error"]+" "+r["report"])
        self.assertIn("+dos",r["report"])
        for role,i in (("coord",0),("synth",0),("autor",1),("lector",2),("rev",3)):
            self.assertIn((role,order[i]),self.calls)
        self.assertEqual(self.file.read_bytes(),b"dos\r\n")
        self.assertEqual(self.b.get(rid)["phase"],"accepted")
    def assert_publication(self,run,expected):
        if not self.reject_only:
            self.assertEqual(run["phase"],"accepted",(run["error"],run["report"]))
            for name,text in expected.items():
                self.assertEqual((self.root/name).read_bytes(),text.encode("utf-8"))
            return
        self.assertEqual(run["phase"],"partial")
        self.assertIn("renombrado atómico",run["error"])
        self.assertIn("Se ha revertido el lote",run["error"])
        self.assertEqual(self.file.read_bytes(),b"uno\r\n")
        self.assertEqual(set(self.root.iterdir()),{self.file})
        with self.b.db() as db:
            rid=run["id"]
            self.assertIsNone(db.execute("SELECT 1 FROM file_intent WHERE run_id=?",(rid,)).fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM team_apply WHERE run_id=?",(rid,)).fetchone())
            reviewed=dict(db.execute("SELECT path,content FROM team_edits WHERE run_id=?",(rid,)))
            for name,text in expected.items():
                self.assertEqual(reviewed[name],text)

    def test_failed_writer_replaced_before_review(self):
        broken = dict(
            id="longitudes",
            kind="work",
            slot=2,
            task="Preparar longitudes",
            after=[],
            files=["longitudes.py"],
        )
        substitute = dict(broken, id="reserva", slot=3, replaces="longitudes")
        self.planjobs = [
            jobs()[0],
            broken,
            dict(jobs()[2], slot=0, after=["autor", "longitudes"]),
        ]
        reviews = []

        def fixture(e, m, c, prompt, append, stop, **options):
            body, record = prompt.rsplit(
                "\nObservaciones del servidor y acciones anteriores:\n", 1
            )
            trail = json.loads(record)
            if (
                "Seguimiento del encargo." in body
                and "longitudes · puesto 2 · error" in body
            ):
                return json.dumps(
                    dict(
                        op="delegate",
                        reason="Activar la reserva para longitudes",
                        jobs=[substitute],
                    )
                )
            if "Tu tarea: " not in body:
                return self.fake(e, m, c, prompt, append, stop)
            task = json.JSONDecoder().raw_decode(body.rsplit("Tu tarea: ", 1)[1])[0]
            name = task["id"]
            actions = [item["action"] for item in trail if "action" in item]
            if name == "longitudes":
                # The failed draft must not reach the reviewer or the new writer.
                act = (
                    dict(op="check", suite="pytest")
                    if actions
                    else dict(
                        op="write",
                        path="longitudes.py",
                        expected="absent",
                        content="fallido",
                    )
                )
            elif name == "reserva":
                self.assertTrue(options.get("standby"))
                act = (
                    dict(op="finish", result="Longitudes correctas")
                    if actions
                    else dict(
                        op="write",
                        path="longitudes.py",
                        expected="absent",
                        content="valido",
                    )
                )
            elif name == "rev":
                self.assertEqual(task["after"], ["autor", "reserva"])
                self.assertIn("Longitudes correctas", str(trail))
                reviews.append(task["revision"])
                if task["revision"] == 1:
                    act = dict(
                        op="finish",
                        result="Corregir el valor",
                        verdict="changes_requested",
                        return_to=["autor"],
                    )
                else:
                    self.assertIn("tres", str(trail))
                    act = dict(op="finish", result="Entregas correctas", verdict="pass")
            elif name == "autor" and task["revision"] == 2:
                if not actions:
                    act = dict(op="read", path="dato.txt")
                elif len(actions) == 1:
                    sha = next(x["observation"]["sha"] for x in trail if "action" in x)
                    act = dict(
                        op="write", path="dato.txt", expected=sha, content="tres"
                    )
                else:
                    act = dict(op="finish", result="Valor corregido")
            else:
                return self.fake(e, m, c, prompt, append, stop)
            return json.dumps(act)

        agents = [
            dict(engine=e, model="", role=str(i), standby=i == 3)
            for i, e in enumerate(ENG)
        ]
        with patch.object(cli_process, "run_cli", side_effect=fixture):
            rid = self.b.create("Corregir y revisar", self.root, agents)
            self.b.control.submit(lambda: None).result(timeout=TEST_WAIT)
        run = self.b.get(rid)
        self.assert_publication(run,{"dato.txt":"tres","longitudes.py":"valido"})
        self.assertEqual(reviews, [1, 2])
        self.assertTrue(all(a["status"] == "done" for a in run["agents"]))
        self.assertIn("Tres operaciones no válidas", run["agents"][2]["log"])
        self.assertIn("Reasignada al puesto 3", run["agents"][2]["log"])
        with self.b.db() as db:
            states = dict(
                db.execute("SELECT job,status FROM team_jobs WHERE run_id=?", (rid,))
            )
            self.assertEqual(
                states,
                dict(autor="done", longitudes="superseded", rev="done", reserva="done"),
            )

    def test_first_failure_without_replacement_keeps_review_pending(self):
        self.planjobs = [jobs()[0], dict(jobs()[2], after=["autor"])]
        dispatches = []

        def fixture(e, m, c, prompt, append, stop):
            body = prompt.split(
                "\nObservaciones del servidor y acciones anteriores:\n"
            )[0]
            if "Seguimiento del encargo." in body:
                dispatches.append(body)
            if "Tu tarea: " in body:
                job = json.JSONDecoder().raw_decode(body.rsplit("Tu tarea: ", 1)[1])[0]
                self.assertEqual(job["id"], "autor")
                return json.dumps(dict(op="check", suite="pytest"))
            return self.fake(e, m, c, prompt, append, stop)

        with patch.object(cli_process, "run_cli", side_effect=fixture):
            rid, run = self.exchange()
        self.assertEqual(run["phase"], "partial", run["error"])
        self.assertEqual(len(dispatches), 1)
        self.assertIn("No se pueden resolver las dependencias", run["report"])
        self.assertEqual(self.file.read_bytes(), b"uno\r\n")
        with self.b.db() as db:
            states = dict(
                db.execute("SELECT job,status FROM team_jobs WHERE run_id=?", (rid,))
            )
            self.assertEqual(states, dict(autor="error", rev="queued"))

    def test_replacement_preserves_ownership_order_and_independence(self):
        original = jobs()
        proposed = dict(original[0], id="reserva", replaces="autor", slot=0)
        for changes, state in [
            ({}, "done"),
            ({"files": []}, "error"),
            ({"slot": 3}, "error"),
            ({"after": ["rev"]}, "error"),
            ({"replaces": None}, "error"),
        ]:
            with self.subTest(changes=changes, state=state), self.assertRaises(
                ValueError
            ):
                team_flow.parse_plan(
                    dict(summary="Reparto", jobs=[dict(proposed, **changes)]),
                    4,
                    original,
                    states={"autor": state},
                )

    def test_codex_coord(self):self.rotation(0)
    def test_claude_coord(self):self.rotation(1)
    def test_deepseek_coord(self):self.rotation(2)
    def test_openrouter_coord(self):self.rotation(3)
    def test_rejected_review(self):
        self.verdict="changes_requested";rid,r=self.exchange()
        self.assertEqual(r["phase"],"accepted",r)
        with self.b.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM team_history WHERE job='rev'").fetchone()[0],5)
    def test_concurrent_change(self):
        def interfere(e,m,c,p,a,stop):
            if "Sintetiza las entregas reales" in p:self.file.write_text("externo")
            return self.fake(e,m,c,p,a,stop)
        with patch.object(cli_process,"run_cli",side_effect=interfere):
            rid,r=self.exchange()
        self.assertEqual(r["phase"],"partial");self.assertIn("original ha cambiado",r["error"])
        self.assertEqual(self.file.read_text(),"externo")
    def test_persistence(self):
        rid,_=self.exchange();second=broker.Broker(self.db)
        try:
            self.assertIn("+dos",second.get(rid)["report"]);self.assertEqual(second.get(rid)["phase"],"accepted")
        finally:second.close()
        self.assertEqual(self.file.read_bytes(),b"dos\r\n")
    def test_paths_permissions_and_hash(self):
        spec=dict(id="a",after=[],kind="work",files=["dato.txt"])
        with self.b.db() as db:
            def op(**act):return proj.operations(db,1,self.root,spec,act)
            for path in ("../fuera",".git/config","/etc/passwd","C:/Users/foo","a\\b","aux.txt",".env"):
                with self.assertRaises(ValueError):op(op="read",path=path)
            for spec["kind"],path,exp in (("review","dato.txt",proj.digest("uno\r\n")),("work","otro.txt","absent"),("work","dato.txt","wrong")):
                with self.assertRaises(ValueError):op(op="write",path=path,expected=exp,content="x")
            with self.assertRaises(ValueError):op(op="delivery",id="ajena")
            with self.assertRaises(ValueError):op(op="check")
        with self.assertRaises(ValueError):proj.workspace(self.root.parent)
    def test_plan_rejects_bad_dependencies(self):
        for mutation in (lambda j:j[2].update(slot=1),lambda j:j[0].update(after=["rev"]),
                         lambda j:j[2].update(after=["lector"]),lambda j:j[2].update(files=["x"]),
                         lambda j:j[1].update(files=["dato.txt"]),lambda j:j[0].update(check="shell")):
            js=jobs();mutation(js)
            with self.assertRaises(ValueError):team_flow.parse_plan(dict(summary="a",jobs=js),4)
    def test_transport_contracts(self):
        # Desktop credentials are stored separately from project files.
        Path(os.environ["CONTRAPUNTO_DATA"]).mkdir(exist_ok=True)
        with patch("shutil.which",side_effect=lambda n:n),patch.dict(os.environ,{"DEEPSEEK_API_KEY":"fake","OPENROUTER_API_KEY":"fake"}):
            for e in ENG:
                cmd=cli_process.command(e,"fixture")
                if e=="codex":
                    self.assertIn("--ignore-user-config",cmd);self.assertIn("features.shell_tool=false",cmd)
                    raw=dict(type="item.completed",item=dict(type="agent_message",text="OK"))
                else:
                    if e=="claude":self.assertEqual(cmd[cmd.index("--tools")+1],"")
                    else:
                        self.assertEqual(cmd[-2:],[e,"fixture"]);mock=MagicMock()
                        mock.open.return_value.__enter__.return_value=BytesIO(b'{"choices":[{"message":{"content":"OK"}}]}')
                        with patch.object(provider_api,"build_opener",return_value=mock):
                            self.assertEqual(provider_api.complete(e,"fixture","turno"),"OK")
                        payload=json.loads(mock.open.call_args.args[0].data)
                        self.assertEqual(payload["messages"][0]["content"],"turno")
                    raw=dict(type="result",subtype="success",result="OK")
                self.assertEqual(cli_process.event(e,json.dumps(raw))[1],"OK")
    def test_packet_paging_and_evidence(self):
        doc="x"*9000
        with self.b.db() as db:
            db.execute("INSERT INTO team_jobs VALUES(?,?,?,?,?,?)",(5,"a",json.dumps({"slot":1}),"done",doc,""))
            s=dict(id="r",kind="review",after=["a"],files=[])
            one=proj.operations(db,5,self.root,s,dict(op="delivery",id="a"))
            two=proj.operations(db,5,self.root,s,dict(op="delivery",id="a",offset=one["next"]))
            self.assertEqual(json.loads(one["text"]+two["text"])["report"],doc)
        run=dict(id=5,workspace=str(self.root));s=dict(id="r",kind="review",after=["a"],files=[])
        def responder(e,m,c,p,a,stop):
            if "Quedan páginas" not in p:return '{"op":"finish","result":"prematuro"}'
            if '"action":' not in p:return '{"op":"delivery","id":"a","offset":8000}'
            return '{"op":"finish","result":"completo"}'
        with patch.object(cli_process,"run_cli",side_effect=responder):
            self.assertEqual(team_flow.chat(self.b,run,dict(slot=2,engine="codex",model=""),s,"",threading.Event(),lambda a:a["result"]),"completo")
    def test_check_evidence(self):
        s=dict(id="revision",slot=1,kind="review",after=[],files=[],check="python-unittest")
        with self.b.db() as db,patch.object(team_checks,"run",return_value=dict(passed=False,exit_code=1,output="prueba fallida")) as runner:
            db.execute("INSERT INTO team_jobs VALUES(?,?,?,?,?,?)",(1,"revision",json.dumps(s),"done","falló","changes_requested"))
            for _ in range(2):self.assertFalse(proj.operations(db,1,self.root,s,dict(op="check"),threading.Event())["passed"])
            runner.assert_called_once();self.assertEqual(proj.delivery(db,1,"revision")["check"]["exit_code"],1)
    def test_check_no_host_fallback(self):
        with patch.object(team_checks.shutil,"which",return_value=None),patch.object(team_checks.subprocess,"Popen") as run:
            with self.assertRaises(ValueError):team_checks.run(self.root,{},threading.Event())
            run.assert_not_called()
        tree=ast.parse(Path(team_checks.__file__).read_text("utf8"))
        wrapper=next(n.value.value for n in ast.walk(tree) if isinstance(n,ast.Assign) and getattr(n.targets[0],"id","")=="wrapper")
        compile(wrapper,"<limites>","exec")
    def test_stop_before_dispatch(self):
        stop=threading.Event();stop.set()
        with patch.object(cli_process,"run_cli",side_effect=AssertionError("Proveedor invocado")):
            with self.assertRaises(InterruptedError):
                team_flow.chat(self.b,dict(id=4,workspace=self.root),dict(slot=1,engine="codex",model=""),
                               dict(id="x",after=[],files=[],kind="work"),"Trabajo",stop,lambda a:a)
        self.assertEqual(self.file.read_bytes(),b"uno\r\n")
    def test_recover_interrupted_accept(self):
        rid,_=self.exchange()
        with self.b.db() as db:
            db.execute("UPDATE runs SET phase='delivered' WHERE id=?",(rid,))
            db.execute("INSERT OR IGNORE INTO team_apply VALUES(?)",(rid,))
        self.file.write_bytes(b"dos\r\n")
        with patch.object(cli_process,"run_cli",side_effect=AssertionError("Proveedor real")):
            resumed=broker.Broker(self.db)
            try:self.assertEqual(resumed.get(rid)["phase"],"accepted")
            finally:resumed.close()
    def test_roll_back_partial_application(self):
        second=self.root/"segundo.txt";second.write_bytes(b"old")
        rows=[dict(path="dato.txt",original="uno\r\n",content="edit"),dict(path="segundo.txt",original="old",content="new")]
        original=proj.replace_file
        def fail(root,name,old,new):
            if name=="segundo.txt":raise OSError("Temporal no disponible")
            original(root,name,old,new)
        with patch.object(proj,"replace_file",side_effect=fail):
            with self.assertRaises(OSError):proj.apply_edits(self.root,rows)
        self.assertEqual(self.file.read_bytes(),b"uno\r\n");self.assertEqual(second.read_bytes(),b"old")
    def test_coordinator_returns_to_author(self):
        real=self.fake;turns=[]
        def fixture(e,m,c,p,append,stop):
            body=p.split("\\nObservaciones del servidor y acciones anteriores:\\n")[0]
            if "Sintetiza las entregas reales" in body:
                turns.append(e)
                if len(turns)<=4:return json.dumps(dict(op="return",id="autor",reason="Justifica la corrección."))
            if "Tu tarea: " in body:
                j=json.JSONDecoder().raw_decode(body.split("Tu tarea: ")[-1])[0]
                if j["id"]=="autor" and j["revision"]>1:
                    self.assertIn("Justifica la corrección.",body)
                    return json.dumps(dict(op="finish",result="Corregido en borrador"))
            return real(e,m,c,p,append,stop)
        with patch.object(cli_process,"run_cli",side_effect=fixture):
            rid,r=self.exchange()
        self.assertEqual(turns,["codex"]*5);self.assertEqual(r["phase"],"accepted")
        with self.b.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM team_history WHERE job='rev'").fetchone()[0],5)
            v=proj.operations(db,rid,self.root,dict(id="rev",after=["autor"],files=[],kind="review"),
                              dict(op="delivery",id="autor",revision=1))
            self.assertEqual(json.loads(v["text"])["revision"],1)
            with self.assertRaises(ValueError):
                proj.operations(db,rid,self.root,dict(id="rev",after=[],files=[],kind="review"),dict(op="delivery",id="autor",revision=1))
        self.assertEqual(self.file.read_bytes(),b"dos\r\n")
    def test_resume_planning_requires_approval_to_work(self):
        with self.b.db() as db:
            db.execute("INSERT INTO runs(id,brief,workspace,phase) VALUES(7,'auditar',?,'planning')",(str(self.root),))
            db.execute("INSERT INTO team_v2 VALUES(7)")
            for i,e in enumerate(ENG):
                db.execute("INSERT INTO agents(run_id,slot,role,engine,model) VALUES(7,?,?,?,?)",(i,str(i),e,""))
        other=broker.Broker(self.db)
        try:
            self.assertEqual(self.calls,[]);self.assertIn("reanudar",other.get(7)["plan"])
            other.approve(7);other.control.submit(lambda:None).result(timeout=TEST_WAIT)
            self.assertEqual(other.get(7)["phase"],"approval")
            self.assertFalse(any(k=="autor" for k,e in self.calls))
            other.stop(7)
        finally:other.close()
        third=broker.Broker(self.db)
        try:self.assertEqual(third.get(7)["phase"],"stopped")
        finally:third.close()
    def test_amend_during_synthesis_and_review_new_work(self):
        old=[];delegate=[];author=[];review=[]
        def fixture(e,m,c,p,a,stop):
            body=p.split("\nObservaciones del servidor y acciones anteriores:\n")[0]
            if "Sintetiza las entregas reales" in body:
                if not old:
                    old.append(True)
                    self.b.instruct(1,"Añade nota.txt con la decisión.")
                    return json.dumps(dict(op="finish",result="Resultado anterior a la ampliación."))
                if not delegate:
                    self.assertIn("Añade nota.txt",body)
                    delegate.append(True)
                    return json.dumps(dict(op="delegate",reason="Incorporar la ampliación",jobs=[
                        dict(id="nota",kind="work",slot=2,task="Escribir la decisión",files=["nota.txt"],after=["rev"]),
                        dict(id="contraste",kind="review",slot=1,task="Revisar nota",files=[],after=["nota"])]))
            if "Tu tarea: " in body:
                j=json.JSONDecoder().raw_decode(body.rsplit("Tu tarea: ",1)[1])[0]
                if j["id"]=="nota":
                    if not author:
                        author.append(e)
                        return json.dumps(dict(op="write",path="nota.txt",expected="absent",content="Decisión"))
                    return json.dumps(dict(op="finish",result="Nota lista"))
                if j["id"]=="contraste":
                    review.append(e)
                    self.assertIn("Nota lista",p)
                    return json.dumps(dict(op="finish",result="Nueva entrega revisada",verdict="pass"))
            return self.fake(e,m,c,p,a,stop)
        with patch.object(cli_process,"run_cli",side_effect=fixture):
            rid,r=self.exchange()
        self.assertEqual((r["instruction_seq"],author,review),(1,["deepseek"],["claude"]),r)
        self.assertIn("Nueva entrega revisada",r["report"])
        self.assert_publication(r,{"nota.txt":"Decisión","dato.txt":"dos\r\n"})
    def test_long_task_and_four_questions(self):
        def fixture(e,m,c,p,a,stop):
            body,raw=p.rsplit("\nObservaciones del servidor y acciones anteriores:\n",1)
            if "Responde al puesto" in body:return '{"op":"finish","result":"dato"}'
            actions=[x for x in json.loads(raw) if "action" in x]
            if len(actions)<4:return json.dumps(dict(op="ask",to=0,question="Aclaración "+str(len(actions))))
            if len(actions)<19:return json.dumps(dict(op="read",path="dato.txt"))
            return json.dumps(dict(op="finish",result="Trabajo terminado"))
        agents=[dict(engine=e,model="",slot=i) for i,e in enumerate(ENG)]
        with patch.object(cli_process,"run_cli",side_effect=fixture):
            ans=team_flow.chat(self.b,dict(id=10,workspace=self.root,brief="Leer",agents=agents),agents[1],
                dict(id="largo",after=[],files=[],kind="work"),"Trabajo",threading.Event(),lambda a:a["result"])
        self.assertEqual(ans,"Trabajo terminado")
        with self.b.db() as db:self.assertEqual(db.execute("SELECT count(*) FROM team_dialogue").fetchone()[0],4)
    def test_dependent_test_returns_to_writer(self):
        self.planjobs.insert(2,dict(id="pruebas",kind="work",slot=2,task="Probar la entrega",after=["autor"],files=[],checks=["pytest"]))
        self.planjobs[-1]["after"].append("pruebas")
        def fixture(e,m,c,p,a,stop):
            if "Tu tarea: " in p:
                j=json.JSONDecoder().raw_decode(p.split("Tu tarea: ")[-1])[0]
                if j["id"]=="autor" and j["revision"]>1:
                    self.assertIn("Falló la prueba",p)
                    return json.dumps(dict(op="finish",result="Corregido en borrador"))
                if j["id"]=="pruebas":
                    if '"op": "check"' not in p.rsplit("Observaciones del servidor y acciones anteriores:",1)[1]:
                        return json.dumps(dict(op="check",suite="pytest"))
                    return json.dumps(dict(op="finish",result="Falló la prueba" if j["revision"]==1 else "Prueba correcta"))
            return self.fake(e,m,c,p,a,stop)
        with patch.object(cli_process,"run_cli",side_effect=fixture),patch.object(team_checks,"run",side_effect=[
            dict(passed=n>0,output=str(n)) for n in range(3)]):
            rid,r=self.exchange()
        self.assertEqual(r["phase"],"accepted",r)
        self.assertIn("autor v2",r["report"])
    def test_dynamic_scope_and_authority(self):
        _,existing=team_flow.parse_plan(dict(summary="plan",jobs=jobs()),4)
        run=dict(autonomous=True,brief="Auditoría de solo lectura",
                 agents=[dict(engine=engine,role="Análisis") for engine in ENG])
        new=[dict(id="extra",kind="work",slot=1,task="Crear",files=["nuevo.txt"],after=[]),
             dict(id="otra",kind="review",slot=2,task="Revisar",files=[],after=["extra"])]
        with self.assertRaisesRegex(ValueError,"solo lectura"):
            team_flow.extend(dict(result="nuevo",jobs=new),run,existing)
        new[0]["files"]=[]
        self.assertEqual(len(team_flow.extend(dict(result="nuevo",jobs=new),run,existing)),2)
        new[1]["slot"]=1
        with self.assertRaises(ValueError):team_flow.extend(dict(result="nuevo",jobs=new),run,existing)

    def test_auto_assignment_keeps_manual_settings(self):
        requested=jobs()
        requested[0]["role"]="Desarrollo"
        requested[1]["role"]="Ignorar función fija"
        agents=[dict(role=r) for r in ("Orquestador","Automática","Diagnóstico propio","Automática")]
        summary,planned=team_flow.parse_plan(dict(summary="plan",jobs=requested),4,agents=agents)
        self.assertEqual([j["role"] for j in planned],["Desarrollo","Diagnóstico propio","Revisión"])
        self.assertIn("puesto 1 · Desarrollo",team_flow.plan_text(summary,planned))

    def test_scoped_review_delivers_requested_files_and_runs_unittest(self):
        brief = ("Crea importe.py y test_importe.py. Ejecuta python-unittest.\n"
                 "Trabajador 3 — Revisión. Revisa las dos entregas en solo lectura.")
        planned = [
            dict(id="importe", slot=1, kind="work", task="Crear importe", after=[], files=["importe.py"]),
            dict(id="pruebas", slot=2, kind="work", task="Crear y probar", after=["importe"],
                 files=["test_importe.py"], checks=["python-unittest"]),
            dict(id="revision", slot=3, kind="review", task="Revisar", after=["importe", "pruebas"], files=[]),
        ]
        expected = {"importe.py": "importe = 1\n", "test_importe.py": "# Prueba ficticia\n"}
        plan_trials = []

        def replies(engine, model, cwd, message, append, stop):
            answer = dict(op="finish", result="Entrega de prueba")
            trail = json.loads(message.rsplit("\nObservaciones del servidor y acciones anteriores:\n", 1)[1])
            if "Eres el coordinador." in message:
                plan_trials.append(trail)
                selected = planned if trail else [dict(job, files=[], checks=[]) for job in planned]
                answer["result"] = dict(summary="Plan de presupuestos", jobs=selected)
            elif "Tu tarea: " in message:
                task = json.JSONDecoder().raw_decode(message.split("Tu tarea: ", 1)[1])[0]
                actions = [item["action"]["op"] for item in trail if "action" in item]
                if task["files"] and "write" not in actions:
                    path = task["files"][0]
                    answer = dict(op="write", path=path, expected="absent", content=expected[path])
                elif task["id"] == "pruebas" and "check" not in actions:
                    answer = dict(op="check", suite="python-unittest")
                elif task["kind"] == "review":
                    answer["verdict"] = "pass"
            return json.dumps(answer, ensure_ascii=False)

        def checks(root, overlay, stop, suite):
            self.assertEqual((overlay, suite), (expected, "python-unittest"))
            return dict(passed=True, exit_code=0, output="Prueba simulada superada")

        agents = [dict(engine=engine, model="", role=role) for engine, role in zip(
            ENG, ("Orquestador", "Automática", "Automática", "Automática"))]
        with patch.object(cli_process, "run_cli", side_effect=replies), \
             patch.object(team_checks, "run", side_effect=checks) as executor:
            rid = self.b.create(brief, self.root, agents)
            self.b.control.submit(lambda: None).result(timeout=TEST_WAIT)
            run = self.b.get(rid)
            self.assertFalse(run["can_accept"])
            self.assertIn("Pruebas aisladas: python-unittest", run["plan"])
            self.assertEqual(len(plan_trials), 2)
            self.assertIn("Faltan archivos pedidos", plan_trials[1][-1]["error"])
            self.assertIn("python-unittest", plan_trials[1][-1]["error"])
        self.assertEqual(executor.call_count, 2)
        self.assert_publication(run,expected)

    def test_incomplete_deliveries_cannot_be_validated(self):
        with self.b.db() as db:
            db.execute("INSERT INTO runs(id,brief,workspace,phase) VALUES(88,?,?,'partial')",
                       ("Crea importe.py. Ejecuta unittest.", str(self.root)))
        self.assertFalse(self.b.get(88)["can_accept"])
        with self.assertRaises(RuntimeError):
            self.b.accept(88)
        with self.b.db() as db:
            db.execute("UPDATE runs SET phase='delivered' WHERE id=88")
        self.assertFalse(self.b.get(88)["can_accept"])
        with self.assertRaisesRegex(ValueError, "Faltan archivos pedidos"):
            self.b.accept(88)
        with self.b.db() as db:
            db.execute("INSERT INTO team_edits VALUES(88,'impl','importe.py',NULL,'importe = 1')")
        self.assertFalse(self.b.get(88)["can_accept"])
        with self.assertRaisesRegex(ValueError, "python-unittest"):
            self.b.accept(88)
        self.assertFalse((self.root / "importe.py").exists())
        self.assertEqual(self.b.get(88)["phase"], "delivered")

    def test_worker_prompts_reach_only_the_assigned_tasks(self):
        prompt = "Entrega el diagnóstico en tres líneas.\nIndica la fuente de cada dato."
        roles = ("Orquestador", "Automática", "Diagnóstico propio", "Revisión")
        agents = [dict(engine=engine, model="", role=role) for engine, role in zip(ENG, roles)]
        agents[2]["rolePrompt"] = prompt
        self.planjobs.insert(2, dict(id="prueba", kind="work", slot=1, task="Contrastar el valor",
                                     after=["autor"], files=[], role="Pruebas"))
        self.planjobs[-1]["after"].append("prueba")
        observed = set()
        expected = {"autor": "implementación", "prueba": "pruebas", "rev": "revisión"}

        def verify(engine, model, cwd, message, append, stop):
            if "Tu tarea: " in message:
                task = json.JSONDecoder().raw_decode(message.split("Tu tarea: ")[-1])[0]
                job = task["id"]
                observed.add(job)
                self.assertEqual(prompt in message, job == "lector")
                if job in expected:
                    self.assertIn(team_flow.WORKER_ROLE_PROMPTS[expected[job]], message)
                if job == "prueba":
                    return json.dumps(dict(op="finish", result="Contraste simulado"))
            else:
                self.assertNotIn(prompt, message)
            return self.fake(engine, model, cwd, message, append, stop)

        with patch.object(cli_process, "run_cli", side_effect=verify):
            rid = self.b.create("Corregir y revisar", self.root, agents)
            self.b.control.submit(lambda: None).result(timeout=TEST_WAIT)
        run = self.b.get(rid)
        self.assertEqual(run["agents"][2]["role_prompt"], prompt)
        self.assertEqual(run["phase"], "accepted", run["error"] + run["report"])
        self.assertEqual(observed, {"autor", "lector", "prueba", "rev"})

    def test_stop_and_resume_same_job(self):
        entering=threading.Event();held=[]
        def fixture(e,m,c,p,a,stop):
            if "Tu tarea: " in p and not held:
                held.append(True);entering.set()
                if not stop.wait(TEST_WAIT):raise AssertionError("No llegó la detención.")
                raise InterruptedError()
            return self.fake(e,m,c,p,a,stop)
        with patch.object(cli_process,"run_cli",side_effect=fixture):
            rid=self.b.create("Corregir y revisar",self.root,[dict(engine=e,model="",role=str(i)) for i,e in enumerate(ENG)])
            self.assertTrue(entering.wait(TEST_WAIT));self.b.stop(rid)
            self.b.control.submit(lambda:None).result(timeout=TEST_WAIT)
            self.assertTrue(self.b.get(rid)["resumable"]);self.assertEqual(self.file.read_bytes(),b"uno\r\n")
            self.b.approve(rid);self.b.control.submit(lambda:None).result(timeout=TEST_WAIT)
        self.assertEqual(self.b.get(rid)["phase"],"accepted")
        self.assertEqual(self.calls.count(("coord","codex")),2) # list and finish, only once each
    def test_combined_regression_blocks_application(self):
        self.planjobs[-1]["checks"]=["pytest"]
        def fixture(e,m,c,p,a,stop):
            if "Tu tarea: " in p:
                j=json.JSONDecoder().raw_decode(p.split("Tu tarea: ")[-1])[0]
                if j["id"]=="rev":
                    if '"op": "check"' not in p.rsplit("Observaciones del servidor y acciones anteriores:",1)[1]:
                        return json.dumps(dict(op="check",suite="pytest"))
                    return json.dumps(dict(op="finish",result="Revisión correcta",verdict="pass"))
            return self.fake(e,m,c,p,a,stop)
        traces=[]
        def verify_running(root,overlay,stop,suite):
            current=self.b.get(1)["agents"]
            if not traces:
                self.assertIn("[rev] pytest: en ejecución",current[3]["log"])
                self.assertNotIn("pytest: aprobada",current[3]["log"])
                traces.append("individual")
                return dict(passed=True,exit_code=0,output="2 passed")
            self.assertIn("[regresión conjunta] pytest: en ejecución",current[0]["log"])
            self.assertNotIn("pytest: fallida",current[0]["log"])
            traces.append("conjunta")
            return dict(passed=False,exit_code=1,output="Fallo conjunto")
        with patch.object(cli_process,"run_cli",side_effect=fixture),patch.object(team_checks,"run",side_effect=verify_running) as checks:
            rid,r=self.exchange()
        self.assertEqual(checks.call_count,2);self.assertEqual(r["phase"],"partial")
        self.assertIn("Fallo conjunto",r["report"]);self.assertEqual(self.file.read_bytes(),b"uno\r\n")
        coord,author,reader,reviewer=[a["log"] for a in r["agents"]]
        self.assertIn("[autor] Cambio preparado dato.txt",author)
        self.assertIn("[lector] Búsqueda completada",reader)
        self.assertIn("[rev] pytest: aprobada (salida 0)\n2 passed",reviewer)
        self.assertIn("[regresión conjunta] pytest: fallida (salida 1)\nFallo conjunto",coord)
        self.assertNotIn("Fallo conjunto",reviewer)
    def test_shared_suite_whitelist(self):
        self.assertEqual(team_checks.approved_suites(dict(checks=list(team_checks.SUITES))), list(team_checks.SUITES))
        for bad in (["pytest","pytest"],["exec"],"pytest",[{}]):
            with self.assertRaises(ValueError):team_checks.approved_suites(dict(checks=bad))
        with self.assertRaises(ValueError):team_checks.command("shell")
        self.assertIn("--offline",team_checks.command("npm-build"))
        self.assertIn("test",team_checks.command("npm-test"))
        self.assertIn("-q",team_checks.command("pytest"))
    def test_legacy_history(self):
        with self.b.db() as db:
            db.execute("INSERT INTO runs(id,brief,workspace,phase,report) VALUES(88,'anterior',?,'delivered','historial')",(str(self.root),))
        self.b.accept(88);self.assertEqual(self.b.get(88)["report"],"historial")

class IntegrityStepOne(VolumeCapability,unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()/"project"
        self.root.mkdir()
        self.dbpath = self.root.parent / "state.sqlite3"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {"ECONEXO2_PROJECT_ROOT":str(self.root),
                                                         "CONTRAPUNTO_DATA":str(self.root.parent/"private")}))
        self.stack.enter_context(patch("socket.socket.connect",side_effect=AssertionError("Red prohibida")))
        self.b = broker.Broker(self.dbpath)
        self.addCleanup(self.b.close)

    @staticmethod
    def pe(wide=True):
        # Structural fixture only. No machine instructions and never executed.
        import struct
        data = bytearray(1024)
        data[:2] = b"MZ"
        struct.pack_into("<I",data,60,128)
        length = 240 if wide else 224
        struct.pack_into("<4sHHIIIHH",data,128,b"PE\0\0",0x8664 if wide else 0x14c,1,0,0,0,length,2)
        struct.pack_into("<H",data,152,0x20b if wide else 0x10b)
        struct.pack_into("<I",data,168,4096)
        struct.pack_into("<II",data,184,4096,512)
        struct.pack_into("<II",data,208,8192,512)
        struct.pack_into("<8sIIII",data,152+length,b".text",512,4096,512,512)
        struct.pack_into("<I",data,152+length+36,0x60000020)
        return bytes(data)

    @staticmethod
    def elf(wide=True, order="<"):
        import struct
        data = bytearray(256)
        data[:7] = b"\x7fELF"+bytes([2 if wide else 1,1 if order=="<" else 2,1])
        hs,ps = (64,56) if wide else (52,32)
        struct.pack_into(order+("HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"),data,16,
                         2,62 if wide else 3,1,0x400080,hs,0,0,hs,ps,1,0,0,0)
        if wide:
            struct.pack_into(order+"IIQQQQQQ",data,hs,1,5,0,0x400000,0,256,256,4096)
        else:
            struct.pack_into(order+"IIIIIIII",data,hs,1,0,0x400000,0,256,256,5,4096)
        return bytes(data)

    def check_rejected(self,folders=()):
        with self.assertRaises(proj.AtomicMoveUnsupported):
            self.b.accept(1)
        self.assertEqual(self.restart(),"partial")
        self.assertIn("renombrado atómico",self.b.get(1)["error"])
        with self.b.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM file_intent WHERE run_id=1").fetchone())
        self.assertFalse(list(self.root.rglob(".econexo2-*")))
        for folder in folders:
            self.assertFalse((self.root/folder).exists())
        if not folders:
            for name,value in (("a.txt","first"),("b.py","second"),("c.ini","third"),("d.py",None)):
                self.assertEqual(proj.read(self.root,name),value)

    def test_headers(self):
        for data,fmt in [(self.pe(),"PE"),(self.pe(False),"PE"),(self.elf(),"ELF"),
                         (self.elf(False),"ELF"),(self.elf(True,">"),"ELF")]:
            self.assertEqual(proj.classify(data),fmt)
            for size in (4,16,63,len(data)-1):
                with self.assertRaises(ValueError):
                    proj.classify(data[:size])
            path = self.root/"renamed.py"
            path.write_bytes(data)
            self.assertEqual(proj.read(self.root,path.name),data)
            with self.b.db() as db:
                spec = dict(id="job",kind="work",files=[path.name],after=[])
                obs = proj.operations(db,1,self.root,spec,dict(op="read",path=path.name))
                self.assertEqual(obs["format"],fmt)
                with self.assertRaises(ValueError):
                    proj.operations(db,1,self.root,spec,dict(op="write",path=path.name,
                                    expected=proj.digest(data),content="overwrite"))
            self.assertEqual(path.read_bytes(),data)
        for data,index in [(self.pe(),128),(self.pe(),60),(self.pe(),152),
                           (self.elf(),4),(self.elf(),6),(self.elf(),32)]:
            changed=bytearray(data)
            changed[index:index+4]=bytes(4)
            with self.assertRaises(ValueError):
                proj.classify(bytes(changed))

        import struct
        pie=bytearray(self.elf())
        struct.pack_into("<H",pie,16,3)
        struct.pack_into("<H",pie,56,2)
        struct.pack_into("<IIQQQQQQ",pie,120,2,4,176,0,0,48,48,8)
        struct.pack_into("<QQ",pie,176,0x6ffffffb,0x08000000)
        self.assertEqual(proj.classify(bytes(pie)),"ELF")
        for name in ("lib.so","lib.so.2","lib.SO.1.2"):
            with self.assertRaises(ValueError):
                proj.classify(bytes(pie),name)
        for offset,value in ((24,0),(192,14),(184,0)):
            changed=pie.copy()
            struct.pack_into("<Q",changed,offset,value)
            with self.assertRaises(ValueError):
                proj.classify(bytes(changed))

    def test_uploads(self):
        import base64
        def binary(name, data):
            return dict(name=name,base64=base64.b64encode(data).decode("ascii"))
        docs=[binary("a.data",self.pe()),binary("b",self.elf()),dict(name="texto.md",content="ñ")]
        with self.assertRaises(ValueError):
            proj.validate_attachments([binary("lib.so.1",self.elf())])
        checked=proj.validate_attachments(docs)
        with self.b.db() as db:
            db.execute("INSERT INTO runs(id,brief,workspace,phase) VALUES(1,'test',?,'accepted')",(str(self.root),))
            db.executemany("INSERT INTO team_attachments VALUES (1,?,?)",[(d["name"],d["content"]) for d in checked])
            info=proj.operations(db,1,self.root,dict(id="x",after=[]),dict(op="attachment",name="b"))
            self.assertEqual(info["format"],"ELF")
        self.assertEqual(self.b.attachments(1),docs)
        plan=team_flow.planning_documents(self.root,"",self.b.attachments(1))
        self.assertEqual(json.loads(plan["a.data"])["format"],"PE")
        for doc in (binary("bad.txt",self.elf()[:-1]),binary("bad.exe",self.pe()[:64]),
                    binary("bad.txt",b"\xff\xd8\xff"),binary("bad.md",b"PK\x03\x04"),
                    dict(name="a.jpg",content="texto"),dict(name="a.py",content="print(1)"),
                    dict(name="a.txt",content="%PDF-1.4"),dict(name="a.md",content="MZ"),
                    dict(name="a.txt",base64="***"),dict(name="a.txt",content="ok",base64="")):
            with self.assertRaises(ValueError):
                self.b.create("rechazar",self.root,[],[docs[-1],doc])
        self.assertEqual(len(self.b.recent()),1)

    def test_code_and_boundaries(self):
        for suffix in ("py","html","css","ini","json","js","yaml"):
            name = "test."+suffix
            if self.reject_only:
                with self.assertRaises(proj.AtomicMoveUnsupported):
                    proj.apply_edits(self.root,[dict(path=name,original=None,content="texto")])
                self.assertFalse((self.root/name).exists())
                (self.root/name).write_bytes(b"previous")
                proj.apply_edits(self.root,[dict(path=name,original="previous",content="ñ\r\n")])
                self.assertEqual(proj.read(self.root,name),"ñ\r\n")
                continue
            proj.apply_edits(self.root,[dict(path=name,original=None,content="ñ\r\n")])
            self.assertEqual((self.root/name).read_bytes(),"ñ\r\n".encode())
        if os.name=="nt":
            with self.assertRaises(ValueError):
                proj.workspace(self.root.parent)
        with patch.object(proj.os,"fsync",side_effect=OSError("fsync")):
            with self.assertRaises(OSError):
                proj.apply_edits(self.root,[dict(path="test.py",original="ñ\r\n",content="new")])
        self.assertEqual(proj.read(self.root,"test.py"),"ñ\r\n")

    def prepare(self):
        (self.root/"a.txt").write_bytes(b"first")
        (self.root/"b.py").write_bytes(b"second")
        (self.root/"c.ini").write_bytes(b"third")
        with self.b.db() as db:
            db.execute("INSERT INTO runs(id,brief,workspace,phase) VALUES(1,'organizar',?,'delivered')",(str(self.root),))
            db.execute("INSERT INTO team_autonomous(run_id) VALUES(1)")
            spec=dict(id="job",kind="work",files=["a.txt","b.py","c.ini","d.py"],after=[])
            def action(op,path,old,**more):
                proj.operations(db,1,self.root,spec,dict(op=op,path=path,expected=proj.digest(old),**more))
            action("write","a.txt","first",content="changed")
            action("rename","b.py","second",to="d.py")
            action("delete","c.ini","third")
            edits=list(db.execute("SELECT * FROM team_edits ORDER BY path"))
            db.execute("INSERT INTO reviewed_files VALUES(1,?)",(proj.manifest(self.root,edits),))

    def restart(self):
        b=broker.Broker(self.dbpath)
        try:
            return b.get(1)["phase"]
        finally:
            b.close()

    def test_recover_after_rename(self):
        self.prepare()
        if self.reject_only:
            return self.check_rejected()
        move=proj.atomic_move
        def interrupt(src,dst,overwrite=False):
            move(src,dst,overwrite)
            if dst.name=="d.py":
                raise SystemExit()
        with patch.object(proj,"atomic_move",side_effect=interrupt),self.assertRaises(SystemExit):
            self.b.accept(1)
        self.assertEqual(self.restart(),"accepted")
        self.assertEqual(self.restart(),"accepted")
        self.assertEqual(proj.read(self.root,"a.txt"),"changed")
        self.assertEqual(proj.read(self.root,"d.py"),"second")
        self.assertIsNone(proj.read(self.root,"b.py"))
        self.assertIsNone(proj.read(self.root,"c.ini"))

    def test_rollback_and_recovery(self):
        self.prepare()
        if self.reject_only:
            return self.check_rejected()
        operation=proj.perform
        def fail(root,item,reverse,mode):
            operation(root,item,reverse,mode)
            if reverse:
                raise SystemExit()
            if item[0]=="c.ini":
                raise OSError("Fallo tras borrado")
        with patch.object(proj,"perform",side_effect=fail),self.assertRaises(SystemExit):
            self.b.accept(1)
        self.assertEqual(self.restart(),"partial")
        self.assertEqual(self.restart(),"partial")
        self.assertEqual(proj.read(self.root,"a.txt"),"first")
        self.assertEqual(proj.read(self.root,"b.py"),"second")
        self.assertEqual(proj.read(self.root,"c.ini"),"third")
        self.assertIsNone(proj.read(self.root,"d.py"))

    def test_batch_conflict(self):
        self.prepare()
        (self.root/"d.py").write_bytes(b"external")
        self.assertEqual(self.restart(),"partial")
        self.assertEqual(proj.read(self.root,"d.py"),"external")
        self.assertEqual(proj.read(self.root,"a.txt"),"first")
        self.assertEqual(proj.read(self.root,"b.py"),"second")
        self.assertEqual(proj.read(self.root,"c.ini"),"third")

    def test_changed_review(self):
        self.prepare()
        with self.b.db() as db:
            db.execute("UPDATE team_edits SET content='other' WHERE path='a.txt'")
        self.assertEqual(self.restart(),"partial")
        self.assertEqual(proj.read(self.root,"a.txt"),"first")
        self.assertEqual(proj.read(self.root,"c.ini"),"third")


    def test_autonomous_review_and_apply(self):
        import base64
        (self.root/"from.py").write_bytes(b"x=1\n")
        (self.root/"old.ini").write_bytes(b"legacy")
        folders=["uno","uno/dos","uno/dos/tres","cuatro","cinco"]
        plan = [
            dict(id="author",kind="work",slot=1,task="Organizar",after=[],
                 files=["from.py","to.py","old.ini"]+folders),
            dict(id="review",kind="review",slot=0,task="Revisar",after=["author"],files=[])]
        actions=iter([
            *(dict(op="mkdir",path=name) for name in folders),
            dict(op="rename",path="from.py",to="to.py",expected=proj.digest("x=1\n")),
            dict(op="delete",path="old.ini",expected=proj.digest("legacy")),
            dict(op="finish",result="Preparado")])
        inspected=[]
        def respond(engine,model,cwd,prompt,append,stop,**kwargs):
            if "Eres el coordinador." in prompt:
                self.assertIn(proj.digest(self.elf()),prompt)
                return json.dumps(dict(op="finish",result=dict(summary="Organizar",jobs=plan)))
            if "Tu tarea: " in prompt:
                task=json.JSONDecoder().raw_decode(prompt.rsplit("Tu tarea: ",1)[1])[0]
                if task["id"]=="author":
                    return json.dumps(next(actions))
                for folder in folders:
                    self.assertIn("mkdir "+folder,prompt)
                    self.assertFalse((self.root/folder).exists())
                self.assertIn("rename -> to.py",prompt)
                self.assertIn("delete SHA-256",prompt)
                self.assertTrue((self.root/"old.ini").exists())
                self.assertFalse((self.root/"to.py").exists())
                inspected.append(True)
                return json.dumps(dict(op="finish",result="Revisado",verdict="pass"))
            return json.dumps(dict(op="finish",result="Listo"))
        with patch.object(cli_process,"run_cli",side_effect=respond):
            rid=self.b.create("Organizar el proyecto",self.root,
                [dict(engine="codex",model="",role=str(n)) for n in range(2)],
                [dict(name="archivo",base64=base64.b64encode(self.elf()).decode("ascii"))])
            self.b.control.submit(lambda:None).result(timeout=TEST_WAIT)
        result=self.b.get(rid)
        if self.reject_only:
            self.assertEqual(result["phase"],"partial",result["error"])
            self.assertIn("renombrado atómico",result["error"])
            self.assertEqual(inspected,[True])
            self.assertEqual((self.root/"from.py").read_bytes(),b"x=1\n")
            self.assertEqual((self.root/"old.ini").read_bytes(),b"legacy")
            self.assertFalse((self.root/"to.py").exists())
            self.assertFalse(any((self.root/name).exists() for name in folders))
            return
        self.assertEqual(result["phase"],"accepted",result["error"]+result["report"][-500:])
        self.assertEqual(inspected,[True])
        self.assertEqual((self.root/"to.py").read_bytes(),b"x=1\n")
        self.assertFalse((self.root/"from.py").exists())
        self.assertFalse((self.root/"old.ini").exists())
        self.assertTrue(all((self.root/name).is_dir() for name in folders))

    def test_reject_cross_device(self):
        import errno
        a,b=self.root/"original",self.root/"source"
        a.write_bytes(b"before")
        b.write_bytes(b"unchanged")
        edits=[dict(path=a.name,original="before",content="after"),
               dict(path=b.name,original="unchanged",content=proj.MOVE+"dest"),
               dict(path="dest",original=None,content="unchanged")]
        rename=proj._rename
        for code in (errno.EINVAL,errno.EOPNOTSUPP,errno.ENOSYS,errno.EXDEV):
            def unsupported(src,dst,overwrite):
                if src==b:
                    self.assertEqual(a.read_bytes(),b"after")
                    raise OSError(code,"unsupported")
                return rename(src,dst,overwrite)
            with patch.object(proj,"_rename",side_effect=unsupported),self.assertRaises(proj.AtomicMoveUnsupported):
                proj.apply_edits(self.root,edits)
            self.assertEqual(a.read_bytes(),b"before")
            self.assertEqual(b.read_bytes(),b"unchanged")
            self.assertFalse((self.root/"dest").exists())
            self.assertFalse(list(self.root.glob(".econexo2-*")))
        from types import SimpleNamespace
        src=MagicMock()
        dst=MagicMock()
        src.stat.return_value=SimpleNamespace(st_dev=1)
        dst.parent.stat.return_value=SimpleNamespace(st_dev=2)
        with self.assertRaises(ValueError):
            proj.atomic_move(src,dst)

    def test_reject_unreviewed_delete(self):
        self.prepare()
        with self.b.db() as db:
            db.execute("DELETE FROM reviewed_files")
        self.assertEqual(self.restart(),"partial")
        self.assertEqual(proj.read(self.root,"c.ini"),"third")

    def test_interrupted_delete(self):
        self.prepare()
        if self.reject_only:
            return self.check_rejected()
        real=proj.replace_file
        def interrupt(root,name,old,new):
            real(root,name,old,new)
            if new is None:
                raise SystemExit()
        with patch.object(proj,"replace_file",side_effect=interrupt),self.assertRaises(SystemExit):
            self.b.accept(1)
        self.assertEqual(self.restart(),"accepted")
        self.assertIsNone(proj.read(self.root,"c.ini"))
        self.assertEqual(proj.read(self.root,"d.py"),"second")

    def test_overwrite_outside_change(self):
        path=self.root/"x.py"
        path.write_bytes(b"original")
        sync=os.fsync
        def changed(fd):
            sync(fd)
            path.write_bytes(b"external")
        with patch.object(proj.os,"fsync",side_effect=changed),self.assertRaises(ValueError):
            proj.apply_edits(self.root,[dict(path="x.py",original="original",content="new")])
        self.assertEqual(path.read_bytes(),b"external")


    def test_external_change_during_batch(self):
        self.prepare()
        operation=proj.perform
        def interfere(root,item,reverse,mode):
            if not reverse and item[0]=="b.py":
                (root/"d.py").write_bytes(b"external")
            operation(root,item,reverse,mode)
        with patch.object(proj,"perform",side_effect=interfere):
            self.assertEqual(self.restart(),"partial")
        self.assertEqual(proj.read(self.root,"a.txt"),"first")
        self.assertEqual(proj.read(self.root,"b.py"),"second")
        self.assertEqual(proj.read(self.root,"c.ini"),"third")
        self.assertEqual(proj.read(self.root,"d.py"),"external")

    def test_missing_reviewed_edits(self):
        self.prepare()
        with self.b.db() as db:
            db.execute("DELETE FROM team_edits WHERE run_id=1")
        self.assertEqual(self.restart(),"partial")
        self.assertEqual(proj.read(self.root,"c.ini"),"third")

    def prepare_directories(self):
        folders=["uno","uno/dos","uno/dos/tres","cuatro","cinco"]
        file="uno/dos/tres/script.py"
        with self.b.db() as db:
            db.execute("INSERT INTO runs(id,brief,workspace,phase) VALUES(1,'crear',?,'delivered')",(str(self.root),))
            db.execute("INSERT INTO team_autonomous(run_id) VALUES(1)")
            spec=dict(id="job",kind="work",files=folders+[file],after=[])
            for name in folders:
                proj.operations(db,1,self.root,spec,dict(op="mkdir",path=name))
            for name in ("uno","sinpermiso"):
                with self.assertRaises(ValueError):
                    proj.operations(db,1,self.root,spec,dict(op="mkdir",path=name))
            proj.operations(db,1,self.root,spec,dict(op="write",path=file,expected="absent",content="x=1"))
            edits=list(db.execute("SELECT * FROM team_edits ORDER BY path"))
            db.execute("INSERT INTO reviewed_files VALUES(1,?)",(proj.manifest(self.root,edits),))
        self.assertFalse(any((self.root/f).exists() for f in folders))
        return folders,file

    def test_five_directories_restart(self):
        folders,file=self.prepare_directories()
        if self.reject_only:
            return self.check_rejected(folders)
        move=proj.atomic_move
        def interrupt(src,dst,overwrite=False):
            move(src,dst,overwrite)
            if dst.name=="dos":
                raise SystemExit()
        with patch.object(proj,"atomic_move",side_effect=interrupt),self.assertRaises(SystemExit):
            self.b.accept(1)
        for _ in range(2):
            self.assertEqual(self.restart(),"accepted")
        self.assertTrue(all((self.root/f).is_dir() for f in folders))
        self.assertEqual(proj.read(self.root,file),"x=1")

    def test_five_directories_rollback(self):
        folders,_=self.prepare_directories()
        if self.reject_only:
            return self.check_rejected(folders)
        with patch.object(proj,"replace_file",side_effect=ValueError("fallo")),self.assertRaises(ValueError):
            self.b.accept(1)
        self.assertFalse(any((self.root/f).exists() for f in folders))
        self.assertFalse(list(self.root.glob(".econexo2-*")))

    def test_directories_foreign_content(self):
        folders,_=self.prepare_directories()
        if self.reject_only:
            foreign=self.root/"ajeno.txt"
            foreign.write_bytes(b"conservar")
            self.check_rejected(folders)
            self.assertEqual(foreign.read_bytes(),b"conservar")
            return
        foreign=self.root/"cuatro"/"ajeno.txt"
        def fail(*args):
            foreign.write_bytes(b"conservar")
            raise ValueError("fallo")
        with patch.object(proj,"replace_file",side_effect=fail),self.assertRaises((OSError,ValueError)):
            self.b.accept(1)
        self.assertEqual(foreign.read_bytes(),b"conservar")
        self.assertFalse((self.root/"uno").exists())
        self.assertFalse((self.root/"cinco").exists())

    def test_large_request_and_pages(self):
        import app
        from email.message import Message
        content="á€🌍"*120000
        docs=[dict(name="grande.md",content=content),dict(name="otro.txt",content="b"*96001)]
        payload=json.dumps(dict(brief="leer",workspace=str(self.root),attachments=docs,
            agents=[dict(engine=next(iter(app.ENGINES)),role="plan")]),ensure_ascii=False).encode()
        self.assertGreater(len(payload),1000000)
        handler=MagicMock()
        handler.path="/api/runs"
        handler.headers=Message()
        handler.headers["Content-Type"]="application/json"
        handler.headers["Content-Length"]=str(len(payload))
        handler.server=type("Server",(),{"broker":self.b})()
        handler.rfile=BytesIO(payload)
        with patch.object(self.b.control,"submit"):
            app.Handler.do_POST(handler)
        handler.json.assert_called_once_with(202,{"id":1})
        self.assertEqual(self.b.attachments(1),docs)
        plan=team_flow.planning_documents(self.root,"",self.b.attachments(1,preview=True))
        self.assertIn("offset 8000",plan["grande.md"])
        with self.b.db() as db:
            offset=0
            chunks=[]
            while offset is not None:
                result=proj.operations(db,1,self.root,dict(id="x",after=[]),
                    dict(op="attachment",name="grande.md",offset=offset))
                chunks.append(result["text"])
                offset=result["next"]
            self.assertEqual("".join(chunks),content)
        with self.assertRaises(ValueError):
            app.read_run(BytesIO(payload[:-1]),len(payload))

    def test_large_project_write(self):
        content="x"*110000+"ñ"
        spec=dict(id="job",kind="work",files=["large.py"],after=[])
        with self.b.db() as db:
            db.execute("INSERT INTO runs(id,brief,workspace,phase) VALUES(1,'crear',?,'delivered')",(str(self.root),))
            proj.operations(db,1,self.root,spec,dict(op="write",path="large.py",content=content,expected="absent"))
            if self.reject_only:
                with self.assertRaises(proj.AtomicMoveUnsupported):
                    proj.apply_edits(self.root,list(db.execute("SELECT * FROM team_edits")))
                self.assertFalse((self.root/"large.py").exists())
                (self.root/"large.py").write_bytes(b"old")
                proj.apply_edits(self.root,[dict(path="large.py",original="old",content=content)])
            else:
                proj.apply_edits(self.root,list(db.execute("SELECT * FROM team_edits")))
            self.assertEqual(proj.read(self.root,"large.py"),content)

class StreamingStepTwo(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.db=sqlite3.connect(self.root/"db.sqlite3")
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript(proj.SCHEMA+"CREATE TABLE runs(id,phase,error); CREATE TABLE team_apply(run_id);")
        self.spec=dict(id="author",kind="work",files=["test.txt"],after=[])

    def act(self,op,**args):
        return proj.operations(self.db,1,self.root,self.spec,dict(op=op,path="test.txt",**args))

    def test_roundtrip(self):
        text="línea\r\nÁrbol 🐎 e\u0301\n"*9000
        path=self.root/"test.txt"
        for bom,codec in ((b"","utf-8"),*proj.BOMS):
            with self.subTest(codec=codec,marker=bool(bom)):
                self.db.execute("DELETE FROM team_edits")
                path.write_bytes(bom+text.encode(codec))
                before=self.act("read",offset=7999)
                self.assertEqual(before["text"],text[7999:15999])
                proposed=text+"última\r\n"
                edit=self.act("write",content=proposed,expected=before["sha"])
                self.assertEqual(self.act("read")["sha"],edit["sha"])
                edits=list(self.db.execute("SELECT * FROM team_edits"))
                self.assertTrue(proj.reference(edits[0]["original"]))
                self.assertTrue(proj.reference(edits[0]["content"]))
                self.db.executescript("CREATE TABLE IF NOT EXISTS runs(id,phase,error);")
                proj.apply_edits(self.root,edits,self.db,1)
                self.db.execute("DELETE FROM file_intent")
                self.assertEqual(path.read_bytes(),bom+proposed.encode(codec))

    def test_invalid_encoding_and_corrupt_spool(self):
        path=self.root/"test.txt"
        for data in (b"abc\x80",b"bad\xe2\x82",b"\xff\xfea",b"\xfe\xff\xd8\x00",
                     b"x"*proj.BLOCK*3+b"\xf0\x9f"):
            path.write_bytes(data)
            with self.assertRaises((UnicodeError,ValueError)):
                self.act("read")
            self.assertEqual(path.read_bytes(),data)
        path.write_bytes(b"old")
        self.act("write",content="nuevo"*50000,expected=proj.digest("old"))
        self.db.execute("UPDATE team_blocks SET data=? WHERE part=1",(b"altered",))
        edits=list(self.db.execute("SELECT * FROM team_edits"))
        with self.assertRaises(ValueError):
            proj.apply_edits(self.root,edits,self.db,1)
        self.assertEqual(path.read_bytes(),b"old")
        self.assertFalse(list(self.root.glob(".econexo2-*")))

    def test_byte_failure_reverts_prior_edit(self):
        for name in ("a","b"):
            (self.root/name).write_bytes(b"original")
        edits=[dict(path=name,original="original",content="nuevo") for name in ("a","b")]
        verify=proj.verify_path
        def tamper(path,value):
            if path.name.startswith(".econexo2-") and (self.root/"a").read_bytes()==b"nuevo" and value=="nuevo":
                path.write_bytes(b"nuevO")
            verify(path,value)
        with patch.object(proj,"verify_path",side_effect=tamper),self.assertRaisesRegex(ValueError,"byte"):
            proj.apply_edits(self.root,edits)
        for name in ("a","b"):
            self.assertEqual((self.root/name).read_bytes(),b"original")
        self.assertFalse(list(self.root.glob(".econexo2-*")))

    def test_mid_directory_failure(self):
        parent=self.root/"existing"
        parent.mkdir()
        (parent/"saved").write_bytes(b"saved")
        names=["existing/a","existing/a/b","existing/a/b/c","existing/a/b/c/d"]
        edits=[dict(path=name,original=None,content=proj.DIRECTORY) for name in reversed(names)]
        move=proj.atomic_move
        perform=proj.perform
        undone=[]
        def record(root,item,reverse,mode):
            if reverse:
                undone.append(item[0])
            return perform(root,item,reverse,mode)
        def fail(src,dst,overwrite=False):
            if dst.name=="c":
                raise OSError("interrumpido")
            move(src,dst,overwrite)
        with patch.object(proj,"atomic_move",side_effect=fail),patch.object(proj,"perform",side_effect=record):
            with self.assertRaises(OSError) as exc:
                proj.apply_edits(self.root,edits)
        if isinstance(exc.exception,proj.AtomicMoveUnsupported):
            self.assertEqual(undone,[])
        else:
            self.assertEqual(str(exc.exception),"interrumpido")
            self.assertEqual(undone,names[1::-1])
        self.assertEqual(list(parent.iterdir()),[parent/"saved"])
        self.assertEqual((parent/"saved").read_bytes(),b"saved")

    def test_streamed_json_and_export(self):
        import app,base64
        docs=[dict(name="nota.txt",content="\ufeff"+("á😀\r\n\\\"\t"*12000)),
              dict(name="linux",base64=base64.b64encode(IntegrityStepOne.elf()+bytes(350000)).decode())]
        payload=json.dumps(dict(attachments=docs)).encode()
        with ExitStack() as stack:
            parsed=app.read_run(BytesIO(payload),len(payload),stack,self.root)
            checked=proj.validate_attachments(parsed["attachments"])
            for item in checked:
                value=proj.store_value(self.db,1,item["content"])
                self.db.execute("INSERT INTO team_attachments VALUES(1,?,?)",(item["name"],value))
            self.db.commit()
        db=self.db
        class Local:
            @contextmanager
            def db(self):
                yield db
        out=BytesIO()
        broker.Broker.export_attachments(Local(),1,out)
        self.assertEqual(json.loads(out.getvalue()),docs)
        self.assertEqual(self.act("attachment",name="linux")["format"],"ELF")

    def test_search_crossing_blocks(self):
        path=self.root/"test.txt"
        path.write_bytes(b"."*(proj.BLOCK-2)+b"abcd"+b"!"*proj.BLOCK*3)
        result=self.act("search",text="abcd")
        self.assertTrue(any(hit.startswith("test.txt:1 ") for hit in result["matches"]))

    def test_bounded_memory(self):
        import app,tracemalloc,gc
        def measure(mib):
            data=self.root/"test.txt"
            wire=self.root/"run.json"
            with data.open("wb") as file,wire.open("wb") as request:
                request.write(b'{"attachments":[{"name":"a.txt","content":"')
                block=b"a"*proj.BLOCK
                for _ in range(mib*1024*1024//len(block)):
                    file.write(block)
                    request.write(block)
                request.write(b'"}]}')
            gc.collect()
            tracemalloc.start()
            try:
                result=self.act("read",offset=data.stat().st_size-2)
                self.assertEqual(result["text"],"aa")
                with wire.open("rb") as stream,ExitStack() as stack:
                    parsed=app.read_run(stream,wire.stat().st_size,stack,self.root)
                    value=proj.validate_attachments(parsed["attachments"])[0]["content"]
                    self.assertEqual(value.size,data.stat().st_size)
                    stored=proj.store_value(self.db,1,value)
                    self.assertEqual(proj.resolve(self.db,stored).sha,result["sha"])
                return tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        small=measure(1)
        large=measure(16)
        print("Python peak bytes, 1 MiB / 16 MiB:",small,large,flush=True)
        self.assertLess(large,small+4*proj.BLOCK)
        self.assertLess(large,3*1024*1024)


class SecurityBoundary(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        base=Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.root=base/"project"
        self.root.mkdir()
        self.private=base/"private"
        self.private.mkdir()
        (self.root/"dato.txt").write_bytes(b"original")
        stack.enter_context(patch.dict(os.environ,{"ECONEXO2_PROJECT_ROOT":str(self.root),
                                                   "CONTRAPUNTO_DATA":str(self.private)}))
        b=self.b=broker.Broker(self.private/"state.sqlite3")
        stack.callback(b.close)
        with patch.object(b.control,"submit"):
            self.rid=b.create("Control",self.root,[dict(engine=e,model="",role=str(n)) for n,e in enumerate(ENG)])
        self.db=stack.enter_context(b.db())
        self.job=jobs()[0]
        self.db.execute("INSERT INTO team_jobs(run_id,job,spec) VALUES(?,?,?)",
                        (self.rid,self.job["id"],json.dumps(self.job)))

    def action(self,op,path,**args):
        return proj.operations(self.db,self.rid,self.root,self.job,dict(op=op,path=path,**args))

    def test_config_excluded_from_listing_and_read(self):
        for name in ("AGENTS.md",".env","agent-2.json","orchestrator.yaml","settings.json","session.key"):
            (self.root/name).write_bytes(b"private")
            with self.assertRaises(ValueError):self.action("read",name)
        self.assertEqual(list(proj.paths(self.root)),["dato.txt"])
        for path in ("../private/state.sqlite3","/etc/hosts","D:/x",r"..\file","a/../b","x:stream","nul.txt","AGENTS~1.MD"):
            with self.assertRaises(ValueError):self.action("read",path)
        with self.assertRaises(ValueError):proj.workspace(self.root/".."/"project")
        with patch.object(proj,"local_desktop",True):
            for path in (self.private,self.root.parent,proj.ENGINE_HOME):
                with self.assertRaises(ValueError):proj.workspace(path)

    def test_no_grant_escalation(self):
        for op in ("write","delete","rename","mkdir"):
            with self.assertRaises(ValueError):
                self.action(op,"other.txt",files=["other.txt"],to="dato.txt",content="changed")
        with self.assertRaises(ValueError):self.action("rename","dato.txt",to="../private/new.txt")
        self.job["files"].append("other.txt")
        with self.assertRaises(ValueError):self.action("write","other.txt",content="changed")
        self.assertFalse(self.db.execute("SELECT 1 FROM team_edits").fetchone())
        self.assertEqual((self.root/"dato.txt").read_bytes(),b"original")

    def test_directory_replaced_before_publication(self):
        self.action("write","dato.txt",content="changed",expected=proj.digest("original"))
        edits=self.db.execute("SELECT * FROM team_edits").fetchall()
        self.assertEqual(len(edits),1)
        old=self.root.parent/"old"
        self.root.rename(old)
        self.root.mkdir()
        (self.root/"dato.txt").write_bytes(b"original")
        with self.assertRaises(ValueError):self.action("read","dato.txt")
        with self.assertRaises(ValueError):proj.apply_edits(self.root,edits,self.db,self.rid)
        for folder in (old,self.root):self.assertEqual((folder/"dato.txt").read_bytes(),b"original")

    def test_external_link_blocked(self):
        private=self.private/"private.txt"
        private.write_bytes(b"unchanged")
        os.link(private,self.root/"linked.txt")
        with self.assertRaises(ValueError):self.action("read","linked.txt")
        if os.name!="nt":
            (self.root/"alias").symlink_to(self.private,target_is_directory=True)
            with self.assertRaises(ValueError):self.action("read","alias/private.txt")
        self.assertEqual(list(proj.paths(self.root)),["dato.txt"])
        self.assertEqual(private.read_bytes(),b"unchanged")

    def test_stream_cannot_cross_runs(self):
        value=proj.stream_info(lambda:iter([b"separate"]))
        token=proj.store_value(self.db,self.rid+1,value)
        self.db.execute("INSERT INTO team_attachments VALUES(?,?,?)",(self.rid,"private.txt",token))
        with self.assertRaisesRegex(ValueError,"otro encargo"):
            self.action("attachment","",name="private.txt")
        self.db.commit()
        for preview in (True,False):
            with self.assertRaisesRegex(ValueError,"otro encargo"):
                self.b.attachments(self.rid,preview=preview)
        with self.assertRaisesRegex(ValueError,"otro encargo"):
            self.b.export_attachments(self.rid,BytesIO())

    def test_credentials_and_commands(self):
        import secrets
        key=secrets.token_urlsafe()
        with patch.dict(os.environ,{"DEEPSEEK_API_KEY":key,"CODEX_API_KEY":secrets.token_urlsafe(),
                                    "NODE_OPTIONS":"ignored","PYTHONPATH":"ignored","ECONEXO2_PANEL_PASSWORD":secrets.token_urlsafe()}):
            env=cli_process.turn_environment("deepseek",self.root)
            self.assertEqual(env["DEEPSEEK_API_KEY"],key)
            self.assertFalse({"NODE_OPTIONS","PYTHONPATH","CODEX_API_KEY","ECONEXO2_PANEL_PASSWORD"} & env.keys())
            for value in ("--option","a; b","x/../y","a\nb"):
                with self.assertRaises(ValueError):cli_process.command("codex",value)
                with self.assertRaises(ValueError):team_checks.run(self.root,{},threading.Event(),value)


if __name__=="__main__":unittest.main()
