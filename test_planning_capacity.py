"""Pruebas locales de planificación y reservas con proveedores simulados."""

import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import app
import broker
import cli_process
import provider_api
import team_flow
import team_project


class PlanningCapacity(unittest.TestCase):
    def test_adjuntos_de_texto(self):
        def doc(name, content="texto"):
            return dict(name=name, content=content)

        team_project.validate_attachments([doc("relevo.md"), doc("notas.TXT", "")])
        for invalid in [
            None,
            [doc("../nota.md")],
            [doc("nota.pdf")],
            [doc("bin.txt", "a\0b")],
            [doc("rep.md"), doc("REP.MD")],
        ]:
            with self.subTest(case=type(invalid)), self.assertRaises(ValueError):
                team_project.validate_attachments(invalid)
        for valid in ([doc("a.md", "a"*96001)], [doc("a.md","ñ"*48000),doc("b.txt","x"*4001)]):
            self.assertEqual(team_project.validate_attachments(valid), valid)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "nota.md").write_text("contenido del proyecto", encoding="utf-8")
            docs = team_flow.planning_documents(
                root,
                "Lee nota.md y nuevo.txt",
                [doc("nota.md", "adjunto"), doc("nuevo.txt")],
            )
            self.assertEqual(docs, {"nota.md": "adjunto", "nuevo.txt": "texto"})

    def test_api_reserves_and_manual_activation(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            app, "command"
        ), patch.object(cli_process, "credential", return_value="simulada"):
            agents = [
                dict(engine="codex", role="Orquestador"),
                dict(engine="deepseek", role="Análisis", standby=True),
                dict(
                    engine="openrouter",
                    model="empresa/pago",
                    role="Revisión",
                    standby=True,
                ),
            ]
            data = dict(brief="Revisa el proyecto", workspace=folder, agents=agents)
            team = app.parse_run(data)[2]
            self.assertEqual([x["engine"] for x in team], ["codex", "openrouter"])
            self.assertEqual(team[1]["terminal"], 2)
            self.assertEqual(team[1]["model"], "openrouter/free")
            agents[2]["autoWake"] = False
            self.assertEqual(len(app.parse_run(data)[2]), 1)
            agents[1]["standby"] = False
            self.assertEqual(app.parse_run(data)[2][1]["engine"], "deepseek")

    def test_free_rotation(self):
        models = [dict(id="p/pago", free=False), dict(id="p/otro:free", free=True)]
        calls = []

        def respond(request, timeout):
            payload = json.loads(request.data)
            calls.append(payload["model"])
            self.assertEqual(
                payload["provider"]["max_price"],
                dict(prompt=0, completion=0, request=0),
            )
            if len(calls) == 1:
                raise HTTPError(request.full_url, 429, "límite simulado", {}, None)
            return io.BytesIO(
                b'{"choices":[{"message":{"content":"listo"}}],"model":"p/otro:free"}'
            )

        with patch.dict(os.environ, OPENROUTER_API_KEY="simulada"), patch.object(
            provider_api, "build_opener"
        ) as opener, patch.object(
            provider_api, "openrouter_catalog", return_value=dict(models=models)
        ):
            opener.return_value.open.side_effect = respond
            self.assertEqual(
                provider_api.complete("openrouter", "openrouter/free", "prueba"),
                "listo",
            )
        self.assertEqual(calls, ["openrouter/free", "p/otro:free"])

    def test_forbidden_transport_never_starts(self):
        with patch.object(cli_process, "command") as command:
            with self.assertRaisesRegex(ValueError, "Reserva"):
                cli_process.run_cli(
                    "deepseek",
                    "",
                    ".",
                    "prueba",
                    print,
                    threading.Event(),
                    standby=True,
                )
            command.assert_not_called()
        with patch.object(cli_process.subprocess, "run") as process:
            process.return_value.returncode = 0
            process.return_value.stderr = b""
            process.return_value.stdout = b"Logged in using an API key"
            self.assertFalse(
                cli_process.native_login("codex", "codex.exe", subscription=True)
            )
            process.return_value.stdout = b"Logged in using ChatGPT"
            self.assertTrue(
                cli_process.native_login("codex", "codex.exe", subscription=True)
            )
            process.return_value.stdout = b'{"loggedIn":true,"authMethod":"api_key"}'
            self.assertFalse(
                cli_process.native_login("claude", "claude.exe", subscription=True)
            )

    def test_documents_and_selective_plan(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            team_project, "local_desktop", True
        ):
            root = Path(temp).resolve()
            project = root / "proyecto"
            project.mkdir()
            (project / "relevo.md").write_text(
                "Pendiente comprobar cálculo de viga", encoding="utf-8"
            )
            b = broker.Broker(root / "test.db")
            self.addCleanup(b.control.shutdown)
            jobs = [
                dict(
                    id="autor",
                    slot=1,
                    kind="work",
                    after=[],
                    files=["calc.py"],
                    task="Corregir cálculo",
                ),
                dict(
                    id="control",
                    slot=0,
                    kind="review",
                    after=["autor"],
                    files=[],
                    task="Verificar",
                ),
            ]
            with self.assertRaisesRegex(ValueError, "revisión independiente"):
                team_flow.parse_plan(dict(summary="Plan", jobs=jobs[:1]), 3)
            agents = [
                dict(engine="codex", role="Orquestador", model=""),
                dict(
                    engine="openrouter",
                    role="Automática",
                    model="openrouter/free",
                    standby=True,
                ),
                dict(engine="claude", role="Revisión", model="", standby=True),
            ]
            with patch.object(b.control, "submit"):
                rid = b.create("Lee relevo.md y continúa.", project, agents)
            response = json.dumps(
                dict(op="finish", result=dict(summary="Plan", jobs=jobs))
            )
            with patch.object(
                cli_process, "run_cli", return_value=response
            ) as model, patch.object(team_flow, "work") as execute:
                team_flow.plan(b, rid, threading.Event())
            self.assertIn(
                "Pendiente comprobar cálculo de viga", model.call_args.args[3]
            )
            run = b.get(rid)
            self.assertEqual(run["phase"], "working")
            execute.assert_called_once()
            self.assertEqual(
                [a["status"] for a in run["agents"]], ["done", "queued", "standby"]
            )
            self.assertIn("Corregir cálculo", run["agents"][1]["log"])
            with self.assertRaisesRegex(ValueError, "No se encuentra"):
                team_flow.planning_documents(project, "Lee ausente.md")

    def test_lone_orchestrator_can_ask_for_reviewer(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            team_project, "local_desktop", True
        ):
            root = Path(temp).resolve()
            b = broker.Broker(root / "test.db")
            self.addCleanup(b.control.shutdown)
            with patch.object(b.control, "submit"):
                rid = b.create(
                    "Corrige el código",
                    root,
                    [dict(engine="codex", role="Orquestador", model="")],
                )
            response = json.dumps(
                dict(
                    op="finish",
                    result=dict(
                        necesita_trabajador="Hace falta revisión independiente."
                    ),
                )
            )
            with patch.object(cli_process, "run_cli", return_value=response):
                team_flow.plan(b, rid, threading.Event())
            self.assertEqual(b.get(rid)["phase"], "staffing")
