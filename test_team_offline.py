"""Offline acceptance. No provider or account is contacted."""

import ast
import json
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from unittest.mock import patch, MagicMock

import broker
import cli_process
import provider_api
import team_checks
import team_flow
import team_project as proj

ENG = ("codex", "claude", "deepseek", "openrouter")


def jobs():
    return [
        dict(
            id="autor",
            kind="work",
            slot=1,
            task="Corregir valor",
            after=[],
            files=["dato.txt"],
        ),
        dict(
            id="lector",
            kind="work",
            slot=2,
            task="Buscar el valor original",
            after=[],
            files=[],
        ),
        dict(
            id="rev",
            kind="review",
            slot=3,
            task="Contrastar evidencia",
            after=["autor", "lector"],
            files=[],
        ),
    ]


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "project"
        self.root.mkdir()
        self.file = self.root / "dato.txt"
        self.file.write_bytes(b"uno\r\n")
        self.db = base / "data.sqlite3"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "ECONEXO2_PROJECT_ROOT": str(self.root),
                    "CONTRAPUNTO_DATA": str(base),
                },
            )
        )
        self.stack.enter_context(
            patch("socket.socket.connect", side_effect=AssertionError("Red prohibida"))
        )
        self.b = broker.Broker(self.db)
        self.addCleanup(self.b.close)
        self.verdict = "pass"
        self.calls = []
        self.planjobs = jobs()
        self.checks = []
        self.stack.enter_context(
            patch.object(cli_process, "run_cli", side_effect=self.fake)
        )

    def fake(self, engine, model, cwd, prompt, append, stop):
        self.assertNotEqual(Path(cwd), self.root)
        log = json.loads(
            prompt.split("\nObservaciones del servidor y acciones anteriores:\n")[-1]
        )
        self.assertFalse(any("error" in a for a in log), log)

        def end(r, **kv):
            return dict(op="finish", result=r, **kv)

        if "Eres el coordinador." in prompt:
            self.calls.append(("coord", engine))
            ans = (
                dict(op="list")
                if not log
                else end(dict(summary="Plan real", jobs=self.planjobs))
            )
        elif "Tu tarea: " not in prompt:
            self.calls.append(("synth", engine))
            self.assertIn("autor", prompt)
            ans = end("Síntesis comprobada")
        else:
            task = json.JSONDecoder().raw_decode(prompt.split("Tu tarea: ")[-1])[0]
            job = task["id"]
            self.calls.append((job, engine))
            own = [x for x in log if "action" in x]
            if job == "autor":
                if task.get("revision", 1) > 1 and self.verdict == "changes_requested":
                    ans = end("Corregido en borrador")
                elif not own:
                    ans = dict(op="read", path="dato.txt")
                elif len(own) == 1:
                    self.assertEqual(own[0]["observation"]["text"], "uno\r\n")
                    ans = dict(
                        op="write",
                        path="dato.txt",
                        expected=own[0]["observation"]["sha"],
                        content="dos\r\n",
                    )
                else:
                    ans = end("Corregido en borrador")
            elif job == "lector":
                if not own:
                    ans = dict(op="search", text="uno")
                else:
                    self.assertIn("dato.txt:1", str(own))
                    ans = end("Referencia original")
            else:
                entrega = json.loads(
                    next(x["text"] for x in log if x.get("delivery") == "autor")
                )
                self.assertEqual(entrega["slot"], 1)
                self.assertEqual(entrega["report"], "Corregido en borrador")
                self.assertIn("+dos", entrega["changes"][0]["diff"])
                self.assertEqual(self.file.read_bytes(), b"uno\r\n")
                if not own:
                    ans = dict(op="read", path="dato.txt")
                else:
                    self.assertEqual(own[0]["observation"]["text"], "dos\r\n")
                    ans = end(
                        "Revisión con diferencias",
                        verdict=("pass" if task["revision"] >= 5 else self.verdict),
                    )
        return json.dumps(ans, ensure_ascii=False)

    def exchange(self, engines=ENG):
        agents = [dict(engine=e, model="", role=str(n)) for n, e in enumerate(engines)]
        rid = self.b.create("Corregir y revisar", self.root, agents)
        self.b.control.submit(lambda: None).result(timeout=8)
        run = self.b.get(rid)
        self.assertIn("dato.txt", run["plan"], run["error"])
        return rid, self.b.get(rid)

    def rotation(self, n):
        order = ENG[n:] + ENG[:n]
        rid, r = self.exchange(order)
        self.assertEqual(r["phase"], "accepted", r["error"] + " " + r["report"])
        self.assertIn("+dos", r["report"])
        for role, i in (
            ("coord", 0),
            ("synth", 0),
            ("autor", 1),
            ("lector", 2),
            ("rev", 3),
        ):
            self.assertIn((role, order[i]), self.calls)
        self.assertEqual(self.file.read_bytes(), b"dos\r\n")
        self.assertEqual(self.b.get(rid)["phase"], "accepted")

    def test_codex_coord(self):
        self.rotation(0)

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
            self.b.control.submit(lambda: None).result(timeout=30)
        run = self.b.get(rid)
        self.assertEqual(run["phase"], "accepted", (run["error"], run["report"]))
        self.assertEqual(reviews, [1, 2])
        self.assertEqual(self.file.read_text(), "tres")
        self.assertEqual((self.root / "longitudes.py").read_text(), "valido")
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

    def test_claude_coord(self):
        self.rotation(1)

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

    def test_deepseek_coord(self):
        self.rotation(2)

    def test_openrouter_coord(self):
        self.rotation(3)

    def test_rejected_review(self):
        self.verdict = "changes_requested"
        rid, r = self.exchange()
        self.assertEqual(r["phase"], "accepted", r)
        with self.b.db() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM team_history WHERE job='rev'"
                ).fetchone()[0],
                5,
            )

    def test_concurrent_change(self):
        def interfere(e, m, c, p, a, stop):
            if "Sintetiza las entregas reales" in p:
                self.file.write_text("externo")
            return self.fake(e, m, c, p, a, stop)

        with patch.object(cli_process, "run_cli", side_effect=interfere):
            rid, r = self.exchange()
        self.assertEqual(r["phase"], "partial")
        self.assertIn("original ha cambiado", r["error"])
        self.assertEqual(self.file.read_text(), "externo")

    def test_persistence(self):
        rid, _ = self.exchange()
        second = broker.Broker(self.db)
        try:
            self.assertIn("+dos", second.get(rid)["report"])
            self.assertEqual(second.get(rid)["phase"], "accepted")
        finally:
            second.close()
        self.assertEqual(self.file.read_bytes(), b"dos\r\n")

    def test_paths_permissions_and_hash(self):
        spec = dict(id="a", after=[], kind="work", files=["dato.txt"])
        with self.b.db() as db:

            def op(**act):
                return proj.operations(db, 1, self.root, spec, act)

            for path in (
                "../fuera",
                ".git/config",
                "/etc/passwd",
                "C:/Users/foo",
                "a\\b",
                "aux.txt",
                ".env",
            ):
                with self.assertRaises(ValueError):
                    op(op="read", path=path)
            for spec["kind"], path, exp in (
                ("review", "dato.txt", proj.digest("uno\r\n")),
                ("work", "otro.txt", "absent"),
                ("work", "dato.txt", "wrong"),
            ):
                with self.assertRaises(ValueError):
                    op(op="write", path=path, expected=exp, content="x")
            with self.assertRaises(ValueError):
                op(op="delivery", id="ajena")
            with self.assertRaises(ValueError):
                op(op="check")
        with self.assertRaises(ValueError):
            proj.workspace(self.root.parent)

    def test_plan_rejects_bad_dependencies(self):
        for mutation in (
            lambda j: j[2].update(slot=1),
            lambda j: j[0].update(after=["rev"]),
            lambda j: j[2].update(after=["lector"]),
            lambda j: j[2].update(files=["x"]),
            lambda j: j[1].update(files=["dato.txt"]),
            lambda j: j[0].update(check="shell"),
        ):
            js = jobs()
            mutation(js)
            with self.assertRaises(ValueError):
                team_flow.parse_plan(dict(summary="a", jobs=js), 4)

    def test_transport_contracts(self):
        with patch("shutil.which", side_effect=lambda n: n), patch.dict(
            os.environ, {"DEEPSEEK_API_KEY": "fake", "OPENROUTER_API_KEY": "fake"}
        ):
            for e in ENG:
                cmd = cli_process.command(e, "fixture")
                if e == "codex":
                    self.assertIn("--ignore-user-config", cmd)
                    self.assertIn("features.shell_tool=false", cmd)
                    raw = dict(
                        type="item.completed",
                        item=dict(type="agent_message", text="OK"),
                    )
                else:
                    if e == "claude":
                        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
                    else:
                        self.assertEqual(cmd[-2:], [e, "fixture"])
                        mock = MagicMock()
                        mock.open.return_value.__enter__.return_value = BytesIO(
                            b'{"choices":[{"message":{"content":"OK"}}]}'
                        )
                        with patch.object(
                            provider_api, "build_opener", return_value=mock
                        ):
                            self.assertEqual(
                                provider_api.complete(e, "fixture", "turno"), "OK"
                            )
                        payload = json.loads(mock.open.call_args.args[0].data)
                        self.assertEqual(payload["messages"][0]["content"], "turno")
                    raw = dict(type="result", subtype="success", result="OK")
                self.assertEqual(cli_process.event(e, json.dumps(raw))[1], "OK")

    def test_packet_paging_and_evidence(self):
        doc = "x" * 9000
        with self.b.db() as db:
            db.execute(
                "INSERT INTO team_jobs VALUES(?,?,?,?,?,?)",
                (5, "a", json.dumps({"slot": 1}), "done", doc, ""),
            )
            s = dict(id="r", kind="review", after=["a"], files=[])
            one = proj.operations(db, 5, self.root, s, dict(op="delivery", id="a"))
            two = proj.operations(
                db, 5, self.root, s, dict(op="delivery", id="a", offset=one["next"])
            )
            self.assertEqual(json.loads(one["text"] + two["text"])["report"], doc)
        run = dict(id=5, workspace=str(self.root))
        s = dict(id="r", kind="review", after=["a"], files=[])

        def responder(e, m, c, p, a, stop):
            if "Quedan páginas" not in p:
                return '{"op":"finish","result":"prematuro"}'
            if '"action":' not in p:
                return '{"op":"delivery","id":"a","offset":8000}'
            return '{"op":"finish","result":"completo"}'

        with patch.object(cli_process, "run_cli", side_effect=responder):
            self.assertEqual(
                team_flow.chat(
                    self.b,
                    run,
                    dict(slot=2, engine="codex", model=""),
                    s,
                    "",
                    threading.Event(),
                    lambda a: a["result"],
                ),
                "completo",
            )

    def test_check_evidence(self):
        s = dict(
            id="revision",
            slot=1,
            kind="review",
            after=[],
            files=[],
            check="python-unittest",
        )
        with self.b.db() as db, patch.object(
            team_checks,
            "run",
            return_value=dict(passed=False, exit_code=1, output="prueba fallida"),
        ) as runner:
            db.execute(
                "INSERT INTO team_jobs VALUES(?,?,?,?,?,?)",
                (1, "revision", json.dumps(s), "done", "falló", "changes_requested"),
            )
            for _ in range(2):
                self.assertFalse(
                    proj.operations(
                        db, 1, self.root, s, dict(op="check"), threading.Event()
                    )["passed"]
                )
            runner.assert_called_once()
            self.assertEqual(proj.delivery(db, 1, "revision")["check"]["exit_code"], 1)

    def test_check_no_host_fallback(self):
        with patch.object(team_checks.shutil, "which", return_value=None), patch.object(
            team_checks.subprocess, "Popen"
        ) as run:
            with self.assertRaises(ValueError):
                team_checks.run(self.root, {}, threading.Event())
            run.assert_not_called()
        tree = ast.parse(Path(team_checks.__file__).read_text("utf8"))
        wrapper = next(
            n.value.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Assign)
            and getattr(n.targets[0], "id", "") == "wrapper"
        )
        compile(wrapper, "<limites>", "exec")

    def test_stop_before_dispatch(self):
        stop = threading.Event()
        stop.set()
        with patch.object(
            cli_process, "run_cli", side_effect=AssertionError("Proveedor invocado")
        ):
            with self.assertRaises(InterruptedError):
                team_flow.chat(
                    self.b,
                    dict(id=4, workspace=self.root),
                    dict(slot=1, engine="codex", model=""),
                    dict(id="x", after=[], files=[], kind="work"),
                    "Trabajo",
                    stop,
                    lambda a: a,
                )
        self.assertEqual(self.file.read_bytes(), b"uno\r\n")

    def test_recover_interrupted_accept(self):
        rid, _ = self.exchange()
        with self.b.db() as db:
            db.execute("UPDATE runs SET phase='delivered' WHERE id=?", (rid,))
            db.execute("INSERT OR IGNORE INTO team_apply VALUES(?)", (rid,))
        self.file.write_bytes(b"dos\r\n")
        with patch.object(
            cli_process, "run_cli", side_effect=AssertionError("Proveedor real")
        ):
            resumed = broker.Broker(self.db)
            try:
                self.assertEqual(resumed.get(rid)["phase"], "accepted")
            finally:
                resumed.close()

    def test_roll_back_partial_application(self):
        second = self.root / "segundo.txt"
        second.write_bytes(b"old")
        rows = [
            dict(path="dato.txt", original="uno\r\n", content="edit"),
            dict(path="segundo.txt", original="old", content="new"),
        ]
        original = proj.replace_file

        def fail(root, name, old, new):
            if name == "segundo.txt":
                raise OSError("Temporal no disponible")
            original(root, name, old, new)

        with patch.object(proj, "replace_file", side_effect=fail):
            with self.assertRaises(OSError):
                proj.apply_edits(self.root, rows)
        self.assertEqual(self.file.read_bytes(), b"uno\r\n")
        self.assertEqual(second.read_bytes(), b"old")

    def test_coordinator_returns_to_author(self):
        real = self.fake
        turns = []

        def fixture(e, m, c, p, append, stop):
            body = p.split("\\nObservaciones del servidor y acciones anteriores:\\n")[0]
            if "Sintetiza las entregas reales" in body:
                turns.append(e)
                if len(turns) <= 4:
                    return json.dumps(
                        dict(op="return", id="autor", reason="Justifica la corrección.")
                    )
            if "Tu tarea: " in body:
                j = json.JSONDecoder().raw_decode(body.split("Tu tarea: ")[-1])[0]
                if j["id"] == "autor" and j["revision"] > 1:
                    self.assertIn("Justifica la corrección.", body)
                    return json.dumps(dict(op="finish", result="Corregido en borrador"))
            return real(e, m, c, p, append, stop)

        with patch.object(cli_process, "run_cli", side_effect=fixture):
            rid, r = self.exchange()
        self.assertEqual(turns, ["codex"] * 5)
        self.assertEqual(r["phase"], "accepted")
        with self.b.db() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM team_history WHERE job='rev'"
                ).fetchone()[0],
                5,
            )
            v = proj.operations(
                db,
                rid,
                self.root,
                dict(id="rev", after=["autor"], files=[], kind="review"),
                dict(op="delivery", id="autor", revision=1),
            )
            self.assertEqual(json.loads(v["text"])["revision"], 1)
            with self.assertRaises(ValueError):
                proj.operations(
                    db,
                    rid,
                    self.root,
                    dict(id="rev", after=[], files=[], kind="review"),
                    dict(op="delivery", id="autor", revision=1),
                )
        self.assertEqual(self.file.read_bytes(), b"dos\r\n")

    def test_resume_planning_requires_approval_to_work(self):
        with self.b.db() as db:
            db.execute(
                "INSERT INTO runs(id,brief,workspace,phase) VALUES(7,'auditar',?,'planning')",
                (str(self.root),),
            )
            db.execute("INSERT INTO team_v2 VALUES(7)")
            for i, e in enumerate(ENG):
                db.execute(
                    "INSERT INTO agents(run_id,slot,role,engine,model) VALUES(7,?,?,?,?)",
                    (i, str(i), e, ""),
                )
        other = broker.Broker(self.db)
        try:
            self.assertEqual(self.calls, [])
            self.assertIn("reanudar", other.get(7)["plan"])
            other.approve(7)
            other.control.submit(lambda: None).result(5)
            self.assertEqual(other.get(7)["phase"], "approval")
            self.assertFalse(any(k == "autor" for k, e in self.calls))
            other.stop(7)
        finally:
            other.close()
        third = broker.Broker(self.db)
        try:
            self.assertEqual(third.get(7)["phase"], "stopped")
        finally:
            third.close()

    def test_amend_during_synthesis_and_review_new_work(self):
        old = []
        delegate = []
        author = []
        review = []

        def fixture(e, m, c, p, a, stop):
            body = p.split("\nObservaciones del servidor y acciones anteriores:\n")[0]
            if "Sintetiza las entregas reales" in body:
                if not old:
                    old.append(True)
                    self.b.instruct(1, "Añade nota.txt con la decisión.")
                    return json.dumps(
                        dict(op="finish", result="Resultado anterior a la ampliación.")
                    )
                if not delegate:
                    self.assertIn("Añade nota.txt", body)
                    delegate.append(True)
                    return json.dumps(
                        dict(
                            op="delegate",
                            reason="Incorporar la ampliación",
                            jobs=[
                                dict(
                                    id="nota",
                                    kind="work",
                                    slot=2,
                                    task="Escribir la decisión",
                                    files=["nota.txt"],
                                    after=["rev"],
                                ),
                                dict(
                                    id="contraste",
                                    kind="review",
                                    slot=1,
                                    task="Revisar nota",
                                    files=[],
                                    after=["nota"],
                                ),
                            ],
                        )
                    )
            if "Tu tarea: " in body:
                j = json.JSONDecoder().raw_decode(body.rsplit("Tu tarea: ", 1)[1])[0]
                if j["id"] == "nota":
                    if not author:
                        author.append(e)
                        return json.dumps(
                            dict(
                                op="write",
                                path="nota.txt",
                                expected="absent",
                                content="Decisión",
                            )
                        )
                    return json.dumps(dict(op="finish", result="Nota lista"))
                if j["id"] == "contraste":
                    review.append(e)
                    self.assertIn("Nota lista", p)
                    return json.dumps(
                        dict(
                            op="finish", result="Nueva entrega revisada", verdict="pass"
                        )
                    )
            return self.fake(e, m, c, p, a, stop)

        with patch.object(cli_process, "run_cli", side_effect=fixture):
            rid, r = self.exchange()
        self.assertEqual(
            (r["phase"], r["instruction_seq"], author, review),
            ("accepted", 1, ["deepseek"], ["claude"]),
            r,
        )
        self.assertIn("Nueva entrega revisada", r["report"])
        self.assertEqual((self.root / "nota.txt").read_text("utf8"), "Decisión")

    def test_long_task_and_four_questions(self):
        def fixture(e, m, c, p, a, stop):
            body, raw = p.rsplit(
                "\nObservaciones del servidor y acciones anteriores:\n", 1
            )
            if "Responde al puesto" in body:
                return '{"op":"finish","result":"dato"}'
            actions = [x for x in json.loads(raw) if "action" in x]
            if len(actions) < 4:
                return json.dumps(
                    dict(op="ask", to=0, question="Aclaración " + str(len(actions)))
                )
            if len(actions) < 19:
                return json.dumps(dict(op="read", path="dato.txt"))
            return json.dumps(dict(op="finish", result="Trabajo terminado"))

        agents = [dict(engine=e, model="", slot=i) for i, e in enumerate(ENG)]
        with patch.object(cli_process, "run_cli", side_effect=fixture):
            ans = team_flow.chat(
                self.b,
                dict(id=10, workspace=self.root, brief="Leer", agents=agents),
                agents[1],
                dict(id="largo", after=[], files=[], kind="work"),
                "Trabajo",
                threading.Event(),
                lambda a: a["result"],
            )
        self.assertEqual(ans, "Trabajo terminado")
        with self.b.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM team_dialogue").fetchone()[0], 4
            )

    def test_dependent_test_returns_to_writer(self):
        self.planjobs.insert(
            2,
            dict(
                id="pruebas",
                kind="work",
                slot=2,
                task="Probar la entrega",
                after=["autor"],
                files=[],
                checks=["pytest"],
            ),
        )
        self.planjobs[-1]["after"].append("pruebas")

        def fixture(e, m, c, p, a, stop):
            if "Tu tarea: " in p:
                j = json.JSONDecoder().raw_decode(p.split("Tu tarea: ")[-1])[0]
                if j["id"] == "autor" and j["revision"] > 1:
                    self.assertIn("Falló la prueba", p)
                    return json.dumps(dict(op="finish", result="Corregido en borrador"))
                if j["id"] == "pruebas":
                    if (
                        '"op": "check"'
                        not in p.rsplit(
                            "Observaciones del servidor y acciones anteriores:", 1
                        )[1]
                    ):
                        return json.dumps(dict(op="check", suite="pytest"))
                    return json.dumps(
                        dict(
                            op="finish",
                            result=(
                                "Falló la prueba"
                                if j["revision"] == 1
                                else "Prueba correcta"
                            ),
                        )
                    )
            return self.fake(e, m, c, p, a, stop)

        with patch.object(cli_process, "run_cli", side_effect=fixture), patch.object(
            team_checks,
            "run",
            side_effect=[dict(passed=n > 0, output=str(n)) for n in range(3)],
        ):
            rid, r = self.exchange()
        self.assertEqual(r["phase"], "accepted", r)
        self.assertIn("autor v2", r["report"])

    def test_dynamic_scope_and_authority(self):
        _, existing = team_flow.parse_plan(dict(summary="plan", jobs=jobs()), 4)
        run = dict(
            autonomous=True,
            brief="Auditoría de solo lectura",
            agents=[dict(engine=engine, role="Análisis") for engine in ENG],
        )
        new = [
            dict(
                id="extra",
                kind="work",
                slot=1,
                task="Crear",
                files=["nuevo.txt"],
                after=[],
            ),
            dict(
                id="otra",
                kind="review",
                slot=2,
                task="Revisar",
                files=[],
                after=["extra"],
            ),
        ]
        with self.assertRaisesRegex(ValueError, "solo lectura"):
            team_flow.extend(dict(result="nuevo", jobs=new), run, existing)
        new[0]["files"] = []
        self.assertEqual(
            len(team_flow.extend(dict(result="nuevo", jobs=new), run, existing)), 2
        )
        new[1]["slot"] = 1
        with self.assertRaises(ValueError):
            team_flow.extend(dict(result="nuevo", jobs=new), run, existing)

    def test_auto_assignment_keeps_manual_settings(self):
        requested = jobs()
        requested[0]["role"] = "Desarrollo"
        requested[1]["role"] = "Ignorar función fija"
        agents = [
            dict(role=r)
            for r in ("Orquestador", "Automática", "Diagnóstico propio", "Automática")
        ]
        summary, planned = team_flow.parse_plan(
            dict(summary="plan", jobs=requested), 4, agents=agents
        )
        self.assertEqual(
            [j["role"] for j in planned],
            ["Desarrollo", "Diagnóstico propio", "Revisión"],
        )
        self.assertIn("puesto 1 · Desarrollo", team_flow.plan_text(summary, planned))

    def test_scoped_review_delivers_requested_files_and_runs_unittest(self):
        brief = (
            "Crea importe.py y test_importe.py. Ejecuta python-unittest.\n"
            "Trabajador 3 — Revisión. Revisa las dos entregas en solo lectura."
        )
        planned = [
            dict(
                id="importe",
                slot=1,
                kind="work",
                task="Crear importe",
                after=[],
                files=["importe.py"],
            ),
            dict(
                id="pruebas",
                slot=2,
                kind="work",
                task="Crear y probar",
                after=["importe"],
                files=["test_importe.py"],
                checks=["python-unittest"],
            ),
            dict(
                id="revision",
                slot=3,
                kind="review",
                task="Revisar",
                after=["importe", "pruebas"],
                files=[],
            ),
        ]
        expected = {
            "importe.py": "importe = 1\n",
            "test_importe.py": "# Prueba ficticia\n",
        }
        plan_trials = []

        def replies(engine, model, cwd, message, append, stop):
            answer = dict(op="finish", result="Entrega de prueba")
            trail = json.loads(
                message.rsplit(
                    "\nObservaciones del servidor y acciones anteriores:\n", 1
                )[1]
            )
            if "Eres el coordinador." in message:
                plan_trials.append(trail)
                selected = (
                    planned
                    if trail
                    else [dict(job, files=[], checks=[]) for job in planned]
                )
                answer["result"] = dict(summary="Plan de presupuestos", jobs=selected)
            elif "Tu tarea: " in message:
                task = json.JSONDecoder().raw_decode(message.split("Tu tarea: ", 1)[1])[
                    0
                ]
                actions = [item["action"]["op"] for item in trail if "action" in item]
                if task["files"] and "write" not in actions:
                    path = task["files"][0]
                    answer = dict(
                        op="write", path=path, expected="absent", content=expected[path]
                    )
                elif task["id"] == "pruebas" and "check" not in actions:
                    answer = dict(op="check", suite="python-unittest")
                elif task["kind"] == "review":
                    answer["verdict"] = "pass"
            return json.dumps(answer, ensure_ascii=False)

        def checks(root, overlay, stop, suite):
            self.assertEqual((overlay, suite), (expected, "python-unittest"))
            return dict(passed=True, exit_code=0, output="Prueba simulada superada")

        agents = [
            dict(engine=engine, model="", role=role)
            for engine, role in zip(
                ENG, ("Orquestador", "Automática", "Automática", "Automática")
            )
        ]
        with patch.object(cli_process, "run_cli", side_effect=replies), patch.object(
            team_checks, "run", side_effect=checks
        ) as executor:
            rid = self.b.create(brief, self.root, agents)
            self.b.control.submit(lambda: None).result(timeout=8)
            run = self.b.get(rid)
            self.assertFalse(run["can_accept"])
            self.assertIn("Pruebas aisladas: python-unittest", run["plan"])
            self.assertEqual(len(plan_trials), 2)
            self.assertIn("Faltan archivos pedidos", plan_trials[1][-1]["error"])
            self.assertIn("python-unittest", plan_trials[1][-1]["error"])
        self.assertEqual(run["phase"], "accepted", run["error"] + run["report"])
        self.assertEqual(executor.call_count, 2)
        self.assertEqual(
            {name: (self.root / name).read_text() for name in expected}, expected
        )

    def test_incomplete_deliveries_cannot_be_validated(self):
        with self.b.db() as db:
            db.execute(
                "INSERT INTO runs(id,brief,workspace,phase) VALUES(88,?,?,'partial')",
                ("Crea importe.py. Ejecuta unittest.", str(self.root)),
            )
        self.assertFalse(self.b.get(88)["can_accept"])
        with self.assertRaises(RuntimeError):
            self.b.accept(88)
        with self.b.db() as db:
            db.execute("UPDATE runs SET phase='delivered' WHERE id=88")
        self.assertFalse(self.b.get(88)["can_accept"])
        with self.assertRaisesRegex(ValueError, "Faltan archivos pedidos"):
            self.b.accept(88)
        with self.b.db() as db:
            db.execute(
                "INSERT INTO team_edits VALUES(88,'impl','importe.py',NULL,'importe = 1')"
            )
        self.assertFalse(self.b.get(88)["can_accept"])
        with self.assertRaisesRegex(ValueError, "python-unittest"):
            self.b.accept(88)
        self.assertFalse((self.root / "importe.py").exists())
        self.assertEqual(self.b.get(88)["phase"], "delivered")

    def test_worker_prompts_reach_only_the_assigned_tasks(self):
        prompt = (
            "Entrega el diagnóstico en tres líneas.\nIndica la fuente de cada dato."
        )
        roles = ("Orquestador", "Automática", "Diagnóstico propio", "Revisión")
        agents = [
            dict(engine=engine, model="", role=role) for engine, role in zip(ENG, roles)
        ]
        agents[2]["rolePrompt"] = prompt
        self.planjobs.insert(
            2,
            dict(
                id="prueba",
                kind="work",
                slot=1,
                task="Contrastar el valor",
                after=["autor"],
                files=[],
                role="Pruebas",
            ),
        )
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
            self.b.control.submit(lambda: None).result(timeout=8)
        run = self.b.get(rid)
        self.assertEqual(run["agents"][2]["role_prompt"], prompt)
        self.assertEqual(run["phase"], "accepted", run["error"] + run["report"])
        self.assertEqual(observed, {"autor", "lector", "prueba", "rev"})

    def test_stop_and_resume_same_job(self):
        entering = threading.Event()
        held = []

        def fixture(e, m, c, p, a, stop):
            if "Tu tarea: " in p and not held:
                held.append(True)
                entering.set()
                if not stop.wait(5):
                    raise AssertionError("No llegó la detención.")
                raise InterruptedError()
            return self.fake(e, m, c, p, a, stop)

        with patch.object(cli_process, "run_cli", side_effect=fixture):
            rid = self.b.create(
                "Corregir y revisar",
                self.root,
                [dict(engine=e, model="", role=str(i)) for i, e in enumerate(ENG)],
            )
            self.assertTrue(entering.wait(5))
            self.b.stop(rid)
            self.b.control.submit(lambda: None).result(5)
            self.assertTrue(self.b.get(rid)["resumable"])
            self.assertEqual(self.file.read_bytes(), b"uno\r\n")
            self.b.approve(rid)
            self.b.control.submit(lambda: None).result(8)
        self.assertEqual(self.b.get(rid)["phase"], "accepted")
        self.assertEqual(
            self.calls.count(("coord", "codex")), 2
        )  # list and finish, only once each

    def test_combined_regression_blocks_application(self):
        self.planjobs[-1]["checks"] = ["pytest"]

        def fixture(e, m, c, p, a, stop):
            if "Tu tarea: " in p:
                j = json.JSONDecoder().raw_decode(p.split("Tu tarea: ")[-1])[0]
                if j["id"] == "rev":
                    if (
                        '"op": "check"'
                        not in p.rsplit(
                            "Observaciones del servidor y acciones anteriores:", 1
                        )[1]
                    ):
                        return json.dumps(dict(op="check", suite="pytest"))
                    return json.dumps(
                        dict(op="finish", result="Revisión correcta", verdict="pass")
                    )
            return self.fake(e, m, c, p, a, stop)

        traces = []

        def verify_running(root, overlay, stop, suite):
            current = self.b.get(1)["agents"]
            if not traces:
                self.assertIn("[rev] pytest: en ejecución", current[3]["log"])
                self.assertNotIn("pytest: aprobada", current[3]["log"])
                traces.append("individual")
                return dict(passed=True, exit_code=0, output="2 passed")
            self.assertIn(
                "[regresión conjunta] pytest: en ejecución", current[0]["log"]
            )
            self.assertNotIn("pytest: fallida", current[0]["log"])
            traces.append("conjunta")
            return dict(passed=False, exit_code=1, output="Fallo conjunto")

        with patch.object(cli_process, "run_cli", side_effect=fixture), patch.object(
            team_checks, "run", side_effect=verify_running
        ) as checks:
            rid, r = self.exchange()
        self.assertEqual(checks.call_count, 2)
        self.assertEqual(r["phase"], "partial")
        self.assertIn("Fallo conjunto", r["report"])
        self.assertEqual(self.file.read_bytes(), b"uno\r\n")
        coord, author, reader, reviewer = [a["log"] for a in r["agents"]]
        self.assertIn("[autor] Cambio preparado dato.txt", author)
        self.assertIn("[lector] Búsqueda completada", reader)
        self.assertIn("[rev] pytest: aprobada (salida 0)\n2 passed", reviewer)
        self.assertIn(
            "[regresión conjunta] pytest: fallida (salida 1)\nFallo conjunto", coord
        )
        self.assertNotIn("Fallo conjunto", reviewer)

    def test_shared_suite_whitelist(self):
        self.assertEqual(
            team_checks.approved_suites(dict(checks=list(team_checks.SUITES))),
            list(team_checks.SUITES),
        )
        for bad in (["pytest", "pytest"], ["exec"], "pytest", [{}]):
            with self.assertRaises(ValueError):
                team_checks.approved_suites(dict(checks=bad))
        with self.assertRaises(ValueError):
            team_checks.command("shell")
        self.assertIn("--offline", team_checks.command("npm-build"))
        self.assertIn("test", team_checks.command("npm-test"))
        self.assertIn("-q", team_checks.command("pytest"))

    def test_legacy_history(self):
        with self.b.db() as db:
            db.execute(
                "INSERT INTO runs(id,brief,workspace,phase,report) VALUES(88,'anterior',?,'delivered','historial')",
                (str(self.root),),
            )
        self.b.accept(88)
        self.assertEqual(self.b.get(88)["report"], "historial")


if __name__ == "__main__":
    unittest.main()
