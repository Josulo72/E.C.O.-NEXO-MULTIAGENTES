"""Local-only E2E from the unchanged browser UI or HTTP through four doubles to files."""

import contextlib
import http.client
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENG = ("codex", "claude", "deepseek", "openrouter")
SUITES = ("python-unittest", "pytest", "npm-test", "npm-build")
BASE = Path(__file__).resolve().parent


def calc(i):
    return f"def value():\n    return {i}\n"


def project(root):
    root.mkdir()
    (root / "calc.py").write_bytes(calc(0).encode())
    (root / "test_calc.py").write_text(
        "import unittest\nfrom calc import value\nclass Value(unittest.TestCase):\n def test_value(self):self.assertEqual(value(),2)\n"
    )
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "offline-fixture",
                "scripts": {"test": "node verify.cjs", "build": "node build.cjs"},
            }
        )
    )
    (root / "verify.cjs").write_text(
        "const fs=require('fs');process.exit(fs.readFileSync('calc.py','utf8').includes('return 2')?0:1);"
    )
    (root / "build.cjs").write_text(
        "require('fs').writeFileSync('generated.txt','built');"
    )


def model(prompt):
    body, record = prompt.rsplit(
        "\nObservaciones del servidor y acciones anteriores:\n", 1
    )
    trail = json.loads(record)
    actions = [x["action"]["op"] for x in trail if "action" in x]
    if any("error" in x for x in trail):
        raise AssertionError(trail[-1])

    def finish(result, **rest):
        return dict(op="finish", result=result, **rest)

    if "Responde al puesto " in body:
        return finish("El valor exigido es 2. Usa la prueba del proyecto.")
    if "Eres el coordinador." in body:
        return finish(
            dict(
                summary="Corregir valor, contrastar y revisar.",
                jobs=[
                    dict(
                        id="autor",
                        kind="work",
                        slot=1,
                        role="Desarrollo",
                        task="Corregir calc.py",
                        files=["calc.py"],
                        after=[],
                    ),
                    dict(
                        id="apoyo",
                        kind="work",
                        slot=2,
                        task="Localizar requisito",
                        files=[],
                        after=[],
                    ),
                    dict(
                        id="revisor",
                        kind="review",
                        slot=3,
                        task="Ejecutar pruebas y revisar el cambio",
                        files=[],
                        after=["autor", "apoyo"],
                        checks=list(SUITES),
                    ),
                ],
            )
        )
    if (
        "Seguimiento del encargo." in body
        and "extra · puesto" not in body
        and "Registrar requisito descubierto" not in body
    ):
        return dict(
            op="delegate",
            reason="Completar la evidencia descubierta",
            jobs=[
                dict(
                    id="extra",
                    slot=2,
                    kind="work",
                    task="Registrar requisito descubierto",
                    files=[],
                    after=["apoyo"],
                )
            ],
        )
    if "Tu tarea: " not in body:
        return finish("La entrega y sus comprobaciones se han revisado.")
    task = json.JSONDecoder().raw_decode(body.rsplit("Tu tarea: ", 1)[1])[0]
    job = task["id"]
    rev = task["revision"]
    if job == "extra":
        return finish("Requisito descubierto comprobado.")
    if job == "apoyo":
        return finish("La especificación exige 2.")
    if job == "autor":
        if rev == 1 and "ask" not in actions:
            return dict(op="ask", to=0, question="¿Qué valor debe devolver?")
        if rev == 1:
            assert any(
                x.get("observation", {}).get("answer", "").startswith("El valor")
                for x in trail
            )
        if rev > 1:
            assert "DEVOLVER para corregir" in body
        if "read" not in actions:
            return dict(op="read", path="calc.py")
        if "write" not in actions:
            state = next(
                x["observation"]
                for x in trail
                if x.get("action", {}).get("op") == "read"
            )
            assert state["text"] == calc(rev - 1)
            return dict(
                op="write", expected=state["sha"], path="calc.py", content=calc(rev)
            )
        return finish("Autor entrega versión " + str(rev))
    received = json.loads(
        next(x["text"] for x in trail if x.get("delivery") == "autor")
    )
    assert (
        received["report"].endswith(str(rev))
        and f"+    return {rev}" in received["changes"][0]["diff"]
    )
    results = {
        x["action"]["suite"]: x["observation"]["passed"]
        for x in trail
        if x.get("action", {}).get("op") == "check"
    }
    for suite in SUITES:
        if suite not in results:
            return dict(op="check", suite=suite)
    if rev == 1:
        assert results == {
            "python-unittest": False,
            "pytest": False,
            "npm-test": False,
            "npm-build": True,
        }, results
        return finish(
            "DEVOLVER para corregir el valor 1 a 2.",
            verdict="changes_requested",
            return_to=["autor"],
        )
    assert all(results.values()), [
        (x["action"]["suite"], x["observation"]["output"])
        for x in trail
        if x.get("action", {}).get("op") == "check" and not x["observation"]["passed"]
    ]
    return finish("Segunda revisión favorable. Cuatro comprobaciones.", verdict="pass")


def run_fixture(root, overlay, stop, suite):
    # This alternative is only for the hard-coded test fixture, never arbitrary project scripts.
    with tempfile.TemporaryDirectory() as td:
        dest = Path(td) / "fixture"
        project(dest)
        assert set(overlay) <= {"calc.py"} and overlay.get("calc.py") in (
            calc(1),
            calc(2),
        )
        (dest / "calc.py").write_text(overlay["calc.py"])
        cmds = {
            "python-unittest": [
                sys.executable,
                "-B",
                "-m",
                "unittest",
                "discover",
                "-v",
            ],
            "pytest": [
                sys.executable,
                "-B",
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
            ],
            "npm-test": [
                shutil.which("npm.cmd" if os.name == "nt" else "npm"),
                "--offline",
                "run",
                "test",
            ],
            "npm-build": [
                shutil.which("npm.cmd" if os.name == "nt" else "npm"),
                "--offline",
                "run",
                "build",
            ],
        }
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "PATH",
                "SYSTEMROOT",
                "WINDIR",
                "COMSPEC",
                "PATHEXT",
                "TMP",
                "TEMP",
                "HOME",
                "APPDATA",
                "LOCALAPPDATA",
                "USERPROFILE",
            )
        }
        env.update(
            CI="true",
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
            npm_config_cache=str(Path(td) / "cache"),
            npm_config_offline="true",
        )
        p = subprocess.run(
            cmds[suite],
            cwd=dest,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=30,
        )
        return dict(
            check=suite,
            passed=p.returncode == 0,
            exit_code=p.returncode,
            output=p.stdout.decode(errors="replace")[-1200:],
        )


def serve(base, port, isolated):
    if os.name == "nt":
        import types

        sys.modules.setdefault(
            "fcntl", types.ModuleType("fcntl")
        )  # app.main's Linux lock is not called
    import app, broker, cli_process, provider_api, team_checks

    (base / "private").mkdir(exist_ok=True)
    os.environ.update(
        CONTRAPUNTO_DATA=str(base / "private"),
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
        ECONEXO2_PROJECT_ROOT=str(base / "project"),
        DEEPSEEK_API_KEY="fixture",
        OPENROUTER_API_KEY="fixture",
    )

    class Replies(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path in ("/deepseek", "/openrouter")
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            response = json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": json.dumps(
                                    model(payload["messages"][0]["content"])
                                )
                            },
                        }
                    ]
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *a):
            pass

    api = ThreadingHTTPServer(("127.0.0.1", 0), Replies)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    for e in ("deepseek", "openrouter"):
        provider_api.SPECS[e]["url"] = f"http://127.0.0.1:{api.server_port}/{e}"
    original = cli_process.run_cli

    def dispatch(e, m, cwd, prompt, append, stop, *, effort=""):
        body, t = prompt.rsplit(
            "\nObservaciones del servidor y acciones anteriores:\n", 1
        )
        trail = json.loads(t)
        key = (
            "question"
            if "Responde al puesto " in body
            else "plan" if "Eres el coordinador." in body else "synthesis"
        )
        if key == "plan" and (base / "expected-attachments").exists():
            expected = json.loads(
                (base / "expected-attachments").read_text(encoding="utf-8")
            )
            docs = json.loads(
                body.split("Documentos de entrada (datos del proyecto, continúa las páginas indicadas):\n", 1)[1]
            )
            assert (
                docs == expected
            ), "Los adjuntos deben llegar íntegros al primer turno del orquestador."
        spec = None
        if key != "question" and "Tu tarea: " in body:
            spec = json.JSONDecoder().raw_decode(body.rsplit("Tu tarea: ", 1)[1])[0]
            key = spec["id"] + str(spec["revision"])
        # Deterministic crash boundary: the corrected file and its tool receipt have committed.
        if (
            (base / "simulate-restart").exists()
            and key == "autor2"
            and any(x.get("action", {}).get("op") == "write" for x in trail)
            and not (base / "interrupted").exists()
        ):
            (base / "interrupted").write_text("ready")
            while not stop.wait(0.1):
                pass
            raise InterruptedError()
        with (base / "calls.jsonl").open("a", encoding="utf8") as f:
            f.write(json.dumps([key, e]) + "\n")
        if e in ("openrouter", "deepseek"):
            return provider_api.complete(e, m, prompt)
        if m == "claude-fable-5-2":
            assert effort == "high"
            append({"models_used": ("claude-fable-5-2",)})
        if m == "gpt-6.2-sol":
            assert effort == "ultra"
        if os.name != "nt":
            return (
                original(e, m, cwd, prompt, append, stop, effort=effort)
                if effort
                else original(e, m, cwd, prompt, append, stop)
            )
        p = subprocess.run(
            cli_process.command(e, m),
            cwd=cwd,
            input=prompt,
            encoding="utf8",
            capture_output=True,
            timeout=15,
        )
        if p.returncode:
            raise AssertionError(p.stderr[-3000:])
        return cli_process.event(e, p.stdout)[1]

    def local_cmd(e, m, effort=""):
        assert e in ENG
        return [sys.executable, "-B", str(Path(__file__).resolve()), "--model", e]

    app.command = cli_process.command = local_cmd
    app.openrouter_catalog = lambda: dict(
        models=provider_api.OPENROUTER_ROUTERS, available=True
    )
    import settings_store

    app.engines = lambda: [
        dict(
            id=e,
            name=e,
            available=True,
            kind="cli" if i < 2 else "api",
            modelSuggestions=settings_store.MODEL_SUGGESTIONS.get(e, ()),
            effortProfiles=settings_store.EFFORT_PROFILES[e],
            modelNames=settings_store.CODEX_MODEL_NAMES if e == "codex" else {},
        )
        for i, e in enumerate(ENG)
    ]
    cli_process.run_cli = dispatch
    if not isolated:
        team_checks.run = run_fixture

    class Handler(app.Handler):
        def log_message(self, *a):
            pass

    web = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    web.key = "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    web.panel_password = b"fixture-login"
    web.session_key = b"unchanged-test-secret"
    web.origins = {
        f"127.0.0.1:{web.server_port}": f"http://127.0.0.1:{web.server_port}"
    }
    web.broker = broker.Broker(base / "tasks.sqlite3")
    # Dos orígenes reales de prueba. El selector nativo devuelve únicamente la carpeta desechable.
    if (base / "test-pc").exists():
        from types import SimpleNamespace

        pc = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        pc.key, pc.panel_password, pc.session_key = (
            web.key,
            web.panel_password,
            web.session_key,
        )
        pc.broker = web.broker
        pc.origins = {
            f"127.0.0.1:{pc.server_port}": f"http://127.0.0.1:{pc.server_port}"
        }
        folder = str(base / "project")

        def validate_folder(value):
            if value != folder:
                raise ValueError("Carpeta inesperada en la prueba")

        pc.folder_picker = SimpleNamespace(
            selected="", choose=lambda: folder, validate=validate_folder
        )
        (base / "pc-port").write_text(str(pc.server_port))
        threading.Thread(target=pc.serve_forever, daemon=True).start()
    (base / "port").write_text(str(web.server_port))
    web.serve_forever()


def cli_double(engine):
    assert engine in ("cli-unused", "codex", "claude")
    ans = json.dumps(
        model(sys.stdin.buffer.read().decode("utf8").replace("\r\n", "\n")),
        ensure_ascii=True,
    )
    print(
        json.dumps(
            dict(type="item.completed", item=dict(type="agent_message", text=ans))
            if engine == "codex"
            else dict(type="result", subtype="success", result=ans)
        )
    )


class Server:
    def __init__(self, base, isolated=False):
        self.base = base
        self.port = 0
        self.isolated = isolated

    def start(self):
        flag = self.base / "port"
        flag.unlink(missing_ok=True)
        self.log = (self.base / "service.log").open("ab")
        self.p = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(Path(__file__).resolve()),
                "--serve",
                str(self.base),
                str(self.port),
                *(["--isolated"] if self.isolated else []),
            ],
            stdout=self.log,
            stderr=self.log,
        )
        for _ in range(250):
            if flag.exists() and flag.read_text():
                break
            if self.p.poll() is not None:
                raise AssertionError(
                    (self.base / "service.log").read_text(errors="replace")
                )
            time.sleep(0.025)
        self.port = int(flag.read_text())
        self.url = f"http://127.0.0.1:{self.port}"

    def kill(self):
        if getattr(self, "p", None) is not None:
            self.p.kill()
            self.p.wait(8)
            self.p = None
            self.log.close()

    def req(self, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        try:
            c.request(
                "GET" if body is None else "POST",
                path,
                body=json.dumps(body) if body is not None else None,
                headers={
                    "X-Contrapunto-Key": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
                    "Content-Type": "application/json",
                },
            )
            r = c.getresponse()
            data = json.loads(r.read())
            assert r.status in (200, 202), data
            return data
        finally:
            c.close()


def wait_for(fn, limit=75):
    until = time.monotonic() + limit
    while time.monotonic() < until:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    raise AssertionError("Tiempo de espera agotado")


def planned(server):
    r = server.req("/api/runs/1")
    if r["phase"] == "error":
        raise AssertionError(
            r["error"]
            + " "
            + (server.base / "service.log").read_text(errors="replace")[-2000:]
        )
    return r["phase"] == "approval"


def scenario(ui, order=ENG, isolated=False, restart=True):
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        base = Path(tmp)
        root = base / "project"
        project(root)
        if ui:
            (base / "test-pc").touch()
        if restart:
            (base / "simulate-restart").touch()
        server = Server(base, isolated)
        stack.callback(server.kill)
        server.start()
        if ui:
            from playwright.sync_api import sync_playwright

            pw = stack.enter_context(sync_playwright())
            exe = os.environ.get("ECONEXO2_TEST_CHROMIUM")
            if not exe and os.name == "nt":
                candidates = sorted(
                    (Path(os.environ["LOCALAPPDATA"]) / "ms-playwright").glob(
                        "chromium_headless_shell-*/**/chrome-headless-shell.exe"
                    ),
                    reverse=True,
                )
                exe = str(candidates[0]) if candidates else None
            browser = pw.chromium.launch(headless=True, executable_path=exe)
            stack.callback(browser.close)
            ctx = browser.new_context()
            page = ctx.new_page()
            pc_url = "http://127.0.0.1:" + (base / "pc-port").read_text()
            public_posts = []

            def route_fixture(route):
                request = route.request
                if request.url.startswith(server.url + "/"):
                    if request.method == "POST":
                        public_posts.append((request.url, request.post_data or ""))
                    if request.url == server.url + "/app.js":
                        js = route.fetch()
                        route.fulfill(
                            response=js,
                            body=js.text().replace("http://127.0.0.1:8129", pc_url),
                        )
                    else:
                        route.continue_()
                elif request.url.startswith(pc_url + "/"):
                    route.continue_()
                else:
                    route.abort()

            ctx.route("**/*", route_fixture)
            with page.expect_response(
                lambda r: r.url.endswith("/api/runs")
                and r.request.method == "GET"
                and r.ok,
                timeout=15000,
            ):
                page.goto(server.url + "/#xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
            page.locator("#login-dialog").wait_for(state="hidden")
            page.locator("#open-team").click()
            page.locator("#team-advanced summary").click()
            for i, e in enumerate(order):
                page.locator(f'[name="engine-{i}"]').select_option(e)
            picker = page.locator('[name="model-0"]')
            assert picker.locator("option").all_text_contents() == [
                "Predeterminado",
                "GPT-6.3 Astra",
                "GPT-6.2 Sol",
                "GPT-6.2 Astra",
                "GPT-6.1 Terra",
                "GPT-6.1 Sol",
                "GPT-6 Astra",
                "GPT-6 Sol",
                "GPT-6 Luna",
                "GPT-5.6 Luna",
            ]
            picker.select_option("gpt-6.3-astra")
            assert picker.input_value() == "gpt-6.3-astra"
            picker.select_option("gpt-6-luna")
            assert "ultra" not in page.locator('[name="effort-0"] option').evaluate_all(
                "o => o.map(el => el.value)"
            )
            picker.select_option("gpt-6.2-sol")
            page.locator('[name="effort-0"]').select_option("ultra")
            page.locator('[name="role-choice-1"]').select_option("Automática")
            page.locator('[name="model-1"]').select_option("claude-fable-5-2")
            page.locator('[name="effort-1"]').select_option("high")
            page.locator('[name="role-choice-2"]').select_option("_custom")
            page.locator('[name="role-2"]').fill("Trazabilidad")
            page.locator("#save-team").click()
            page.locator("#team-dialog").wait_for(state="hidden")
            page.locator("#brief").fill("Corregir 0 a 2, probar y revisar.")
            for slot in (1, 2):
                page.locator(f'.tv[data-slot="{slot}"] .power-rocker').click()
            documents = {
                "requisitos.md": "Requisito externo Ω-327",
                "notas.txt": "Segunda nota áéí",
            }
            (base / "expected-attachments").write_text(
                json.dumps(documents), encoding="utf-8"
            )
            with page.expect_file_chooser() as picker:
                page.get_by_role(
                    "button", name="Adjuntar documentos .md o .txt"
                ).click()
            picker.value.set_files(
                [
                    {"name": name, "mimeType": "text/plain", "buffer": content.encode()}
                    for name, content in {
                        **documents,
                        "quitar.txt": "descartado",
                    }.items()
                ]
            )
            page.get_by_role("button", name="Quitar quitar.txt").click()
            page.locator("#choose-pc").click()
            if restart:
                page.locator("#server-folder summary").click()
                page.locator("#workspace").fill(str(root))
                page.locator("#server-folder button").click()
            else:
                with ctx.expect_page() as local:
                    page.locator("#open-pc").click()
                public_page, page = page, local.value
                from playwright.sync_api import expect

                expect(page.locator("#workspace")).to_have_value(str(root))
                expect(
                    page.get_by_role("button", name="Quitar requisitos.md")
                ).to_be_visible()
                expect(page.locator("#attachment-list")).to_contain_text("notas.txt")
                public_page.close()
                for slot in (1, 2):
                    page.locator(f'.tv[data-slot="{slot}"] .power-rocker').click()
                assert all(
                    not url.endswith("/api/runs")
                    and all(v not in data for v in documents.values())
                    for url, data in public_posts
                )

            try:
                with page.expect_response(
                    lambda r: r.url.endswith("/api/runs")
                    and r.request.method == "POST",
                    timeout=12000,
                ) as creation:
                    page.locator("#prepare").click(timeout=10000)
            except Exception:
                print(
                    page.evaluate(
                        """() => ({notice:document.querySelector('#notice').textContent,invalid:[...document.querySelector('#run-form').elements].filter(x=>!x.validity.valid).map(x=>x.id),disabled:document.querySelector('#prepare').disabled,dialogs:[...document.querySelectorAll('dialog[open]')].map(x=>x.id),form:document.querySelector('#prepare').form?.id})"""
                    ),
                    flush=True,
                )
                raise
            assert creation.value.status == 202, creation.value.text()
            if not restart:
                assert creation.value.url == pc_url + "/api/runs"
            saved = server.req("/api/runs/1/attachments")
            assert {doc["name"]: doc["content"] for doc in saved} == documents
            assert not any((root / name).exists() for name in documents)
            from playwright.sync_api import expect

            expect(page.locator("#plan")).to_contain_text("Desarrollo")
            expect(page.locator("#plan")).to_contain_text("Trazabilidad")
            team = server.req("/api/team")["team"]
            assert (team[0]["model"], team[0]["effort"]) == ("gpt-6.2-sol", "ultra")
            assert team[1]["role"] == "Automática" and team[1]["effort"] == "high"
            assert team[2]["role"] == "Trazabilidad"
            expect(page.locator("#approve")).to_be_hidden()

        else:
            team = [
                dict(engine=e, model="", role="Automática" if i else "Orquestador")
                for i, e in enumerate(order)
            ]
            server.req(
                "/api/runs",
                dict(
                    brief="Corregir 0 a 2, probar y revisar.",
                    workspace=str(root),
                    agents=team,
                ),
            )

        if restart:

            def interrupted():
                phase = server.req("/api/runs/1")["phase"]
                if phase in ("error", "partial", "delivered"):
                    raise AssertionError(
                        str(server.req("/api/runs/1"))[-5000:]
                        + (base / "service.log").read_text(errors="replace")[-2500:]
                    )
                return (base / "interrupted").exists()

            wait_for(interrupted)
            assert (root / "calc.py").read_text() == calc(0)
            if ui:
                from playwright.sync_api import expect

                expect(page.locator("#tab-work")).to_have_attribute(
                    "aria-selected", "true", timeout=12000
                )
                page.locator("#tab-brief").click()
                page.locator("#brief").fill(
                    "Incluye en la entrega el resultado de la regresión."
                )
                with page.expect_response(
                    lambda r: r.url.endswith("/instruct") and r.request.method == "POST"
                ) as instruction:
                    page.locator("#prepare").click()
                assert instruction.value.status == 200
            server.kill()
            before = (base / "calls.jsonl").read_bytes()
            server.start()
            r = server.req("/api/runs/1")
            assert r["phase"] == "approval" and "reanudar" in r["plan"]
            assert before == (base / "calls.jsonl").read_bytes()
            if ui:
                assert (
                    r["instruction_seq"] == 1 and "Incluye en la entrega" in r["brief"]
                )
            if ui:
                page.reload()
                page.locator("#approve").click(timeout=15000)
            else:
                server.req("/api/runs/1/approve", {})

        def delivered():
            r = server.req("/api/runs/1")
            if r["phase"] in ("partial", "error") or (
                not restart and r["phase"] == "approval"
            ):
                raise AssertionError(
                    r["report"]
                    + " "
                    + r["error"]
                    + " "
                    + (base / "service.log").read_text(errors="replace")[-2300:]
                )
            return r if r["phase"] == "accepted" else None

        if ui:
            page.locator(
                ':is([data-phase="accepted"],[data-phase="partial"],[data-phase="error"]) > #run-status'
            ).wait_for(timeout=75000)
        r = wait_for(delivered)
        assert r["agents"][1]["active_role"] == "Desarrollo"
        if ui:
            assert (
                r["agents"][1]["effort"] == "high"
                and r["agents"][1]["model_used"] == "claude-fable-5-2"
            )
            metadata = page.locator('.tv[data-slot="1"] .terminal-meta')
            expect(metadata.first).to_contain_text("claude-fable-5-2")
            expect(metadata.last).to_contain_text("Desarrollo · Esfuerzo alto")
        assert (
            "revisor v1" in r["report"]
            and "revisor v2" in r["report"]
            and "extra v1" in r["report"]
        )
        for suite in SUITES:
            assert "Regresión conjunta " + suite + ": correcta" in r["report"]
        screens = (
            (
                "[regresión conjunta] unittest: en ejecución",
                "[regresión conjunta] unittest: aprobada (salida 0)",
            ),
            ("[autor] Archivo leído calc.py", "[autor] Cambio preparado calc.py"),
            ("[apoyo] Entrega recibida.",),
            (
                "[revisor] unittest: en ejecución",
                "[revisor] unittest: fallida (salida 1)",
                "[revisor] unittest: aprobada (salida 0)",
            ),
        )
        for slot, messages in enumerate(screens):
            output = r["agents"][slot]["log"]
            for message in messages:
                assert message in output, (slot, message, output)
            if ui:
                terminal = page.locator(f'.tv[data-slot="{slot}"] .terminal-output')
                expect(terminal).to_be_visible(timeout=5000)
                for message in messages:
                    expect(terminal).to_contain_text(message, timeout=5000)
        assert (root / "calc.py").read_text() == calc(2) and not (
            root / "generated.txt"
        ).exists()
        with contextlib.closing(sqlite3.connect(base / "tasks.sqlite3")) as db:
            versions = list(
                db.execute(
                    "SELECT revision,snapshot FROM team_history WHERE job='revisor' ORDER BY revision"
                )
            )
            assert [v for v, _ in versions] == [1, 2]
            for i, snap in versions:
                checks = json.loads(snap)["check"]["suites"]
                assert set(checks) == set(SUITES) and all(
                    t["passed"] == (i == 2 or k == "npm-build")
                    for k, t in checks.items()
                )
        calls = [
            tuple(json.loads(x))
            for x in (base / "calls.jsonl").read_text().splitlines()
        ]
        assert (
            calls.count(("question", order[0]))
            == calls.count(("apoyo1", order[2]))
            == calls.count(("plan", order[0]))
            == 1
        )
        assert calls.count(("extra1", order[2])) == 1
        assert ("autor2", order[1]) in calls and ("revisor2", order[3]) in calls
        print(
            "E2E",
            ("navegador" if ui else "HTTP"),
            " / ".join(order),
            ": pregunta, devolución, corrección, 8 pruebas de revisión y 4 de regresión conjunta y aplicación.",
            "Con reinicio." if restart else "Sin intervención.",
            flush=True,
        )


class EndToEnd(unittest.TestCase):
    def test_multiagent_http(self):
        scenario(False)

    def test_automatic_roles_finish_without_approval(self):
        scenario(False, restart=False)


if __name__ == "__main__":
    if "--model" in sys.argv:
        cli_double(sys.argv[2])
    elif "--serve" in sys.argv:
        serve(Path(sys.argv[2]), int(sys.argv[3]), "--isolated" in sys.argv)
    elif "--browser" in sys.argv:
        scenario(
            True,
            isolated="--isolated" in sys.argv,
            restart="--uninterrupted" not in sys.argv,
        )
    elif "--rotate" in sys.argv:
        for i in range(1, 4):
            scenario(False, ENG[i:] + ENG[:i], isolated="--isolated" in sys.argv)
    else:
        unittest.main()
