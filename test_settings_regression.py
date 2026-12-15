import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app
import cli_process as cli
import provider_api
import settings_store as store

TEAM = [
    dict(engine=k, model="", role=r)
    for k, r in zip(store.KEYS, ("Orquestador", "Análisis", "Propuesta", "Revisión"))
]
PASS = "local-regression-password-123"


class QuietHandler(app.Handler):
    def log_message(self, *args):
        pass


@contextmanager
def server(port=0):
    with app.ThreadingHTTPServer(("127.0.0.1", port), QuietHandler) as srv:
        srv.daemon_threads = True
        srv.key = "x" * 43
        srv.panel_password = PASS.encode()
        addr = "127.0.0.1:" + str(srv.server_port)
        srv.origins = {addr: "http://" + addr}
        srv.session_key = app.load_session_key(store.data_dir())
        srv.broker = app.Broker(store.data_dir() / "tasks.sqlite3")
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            yield srv.server_port
        finally:
            srv.shutdown()
            thread.join(5)
            srv.broker.close()


def request(port, path, body=None, cookie=""):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.request(
            "POST" if body is not None else "GET",
            path,
            json.dumps(body) if body is not None else None,
            {"Content-Type": "application/json", "Cookie": cookie},
        )
        r = c.getresponse()
        return r.status, dict(r.getheaders()), json.loads(r.read())
    finally:
        c.close()


class Checks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(
            os.environ,
            {"CONTRAPUNTO_DATA": tmp.name, "OPENROUTER_API_KEY": "existing-router"},
        )
        env.start()
        self.addCleanup(env.stop)
        store.configure_cipher(PASS)

    def test_domain_login_and_persistence_across_restart(self):
        with server() as port:
            self.assertEqual(request(port, "/api/team")[0], 401)
            self.assertEqual(
                request(port, "/api/session", {"password": "wrong"})[0], 401
            )
            status, h, _ = request(port, "/api/session", {"password": PASS})
            self.assertEqual(status, 200)
            cookie = h["Set-Cookie"].split(";")[0]
            self.assertIn("HttpOnly", h["Set-Cookie"])
            self.assertEqual(
                request(
                    port,
                    "/api/team",
                    {"team": TEAM, "credentials": {"claude": "demo-subscription"}},
                    cookie,
                )[0],
                200,
            )
        store.configure_cipher(PASS)
        with server() as port:
            status, _, data = request(port, "/api/team", cookie=cookie)
            flags = data.pop("credentialStatus")
            self.assertEqual(set(data.pop("limits")), {"brief", "count", "bytes"})
            self.assertEqual(flags["claude"], "saved")
            self.assertEqual(flags["openrouter"], "environment")
            self.assertEqual(
                (status, data), (200, {"team": TEAM, "supportsAttachments": True})
            )
        self.assertEqual(store.credential("claude"), "demo-subscription")
        self.assertEqual(store.credential("openrouter"), "existing-router")
        self.assertNotIn(
            b"demo-subscription", (store.data_dir() / "settings.sqlite3").read_bytes()
        )

    def test_save_key_before_configuring_team_and_restart(self):
        dummy = "offline-demo-key"
        with server() as port:
            self.assertEqual(request(port, "/api/credentials", {"deepseek": dummy})[0], 401)
            _, headers, _ = request(port, "/api/session", {"password": PASS})
            cookie = headers["Set-Cookie"].split(";")[0]
            status, _, reply = request(port, "/api/credentials", {"deepseek": dummy}, cookie)
            self.assertEqual(status, 200)
            self.assertEqual(reply["credentialStatus"]["deepseek"], "saved")
            self.assertNotIn(dummy, str(reply))
            self.assertEqual(request(port, "/api/credentials", {}, cookie)[0], 400)
        store.configure_cipher(PASS)
        with server() as port:
            status, _, reply = request(port, "/api/team", cookie=cookie)
            self.assertEqual(status, 200)
            self.assertIsNone(reply["team"])
            self.assertEqual(reply["credentialStatus"]["deepseek"], "saved")
            self.assertEqual(store.credential("deepseek"), dummy)
            self.assertEqual(store.credential("openrouter"), "existing-router")
            self.assertNotIn(dummy.encode(), (store.data_dir() / "settings.sqlite3").read_bytes())

    def test_atomic_save_and_legacy_migration(self):
        store.save_team({"team": TEAM, "credentials": {"deepseek": "example-deepseek"}})
        other = [dict(a, model="other") for a in TEAM]
        store.save_team({"team": other, "onlyIfEmpty": True})
        self.assertEqual(store.get_team(), TEAM)
        with self.assertRaises(ValueError):
            store.save_team({"team": other, "credentials": {"missing": "invalid"}})
        self.assertEqual(store.get_team(), TEAM)
        store.save_team({"team": other, "credentials": {}})
        self.assertEqual(store.credential("deepseek"), "example-deepseek")

    def test_role_and_multimodel_effort_round_trip(self):
        team = [dict(a) for a in TEAM]
        models = (
            ("gpt-5.4", "low"),
            ("fable", "max"),
            ("deepseek-flash", "high"),
            ("openai/gpt-5.4", "medium"),
        )
        for agent, (model, effort) in zip(team, models):
            agent.update(model=model, effort=effort)
        team[1]["role"] = store.AUTO_ROLE
        store.save_team({"team": team})
        self.assertEqual(store.get_team(), team)
        with patch.object(app, "command", return_value=[]) as command:
            _, _, parsed = app.parse_run(
                {"brief": "Encargo", "workspace": str(store.data_dir()), "agents": team}
            )
            self.assertEqual(parsed, team)
            self.assertEqual(
                [call.args for call in command.call_args_list],
                [(a["engine"], a["model"], a["effort"]) for a in team],
            )
        invalid = [dict(a) for a in team]
        invalid[3]["model"] = "openrouter/auto"
        with self.assertRaises(ValueError):
            store.save_team({"team": invalid})
        self.assertEqual(store.get_team(), team)

    def test_effort_flags_and_response_model_metadata(self):
        with patch.object(cli.shutil, "which", return_value="/mock/cli"):
            self.assertIn(
                'model_reasoning_effort="high"', cli.command("codex", "gpt-5.4", "high")
            )
            self.assertIn(
                'model_reasoning_effort="ultra"',
                cli.command("codex", "gpt-6.2-sol", "ultra"),
            )
            with self.assertRaises(ValueError):
                cli.command("codex", "gpt-6-luna", "ultra")
            self.assertIn("--effort", cli.command("claude", "fable", "max"))
        self.assertEqual(
            cli.reported_models("codex", '{"type":"thread.started","thread_id":"a"}'),
            (),
        )
        self.assertEqual(
            cli.reported_models(
                "claude", '{"type":"assistant","message":{"model":"claude-fable-5-2"}}'
            ),
            ("claude-fable-5-2",),
        )
        self.assertEqual(
            cli.reported_models(
                "openrouter", '{"type":"result","model":"openai/gpt-5.4"}'
            ),
            ("openai/gpt-5.4",),
        )
        self.assertEqual(
            cli.reported_models(
                "openrouter", '{"type":"result","model":"openrouter/auto"}'
            ),
            (),
        )
        self.assertEqual(
            cli.reported_models(
                "claude", '{"type":"result","result":"model: not-reported"}'
            ),
            (),
        )
        for engine, model, effort in (
            ("deepseek", "deepseek-flash", "max"),
            ("openrouter", "openai/gpt-5.4", "medium"),
        ):
            response = Mock()
            response.read.return_value = json.dumps(
                {
                    "model": "provider/actual",
                    "choices": [{"message": {"content": "ok"}}],
                }
            ).encode()
            opener = Mock()
            opener.open.return_value = nullcontext(response)
            observed = []
            with patch.dict(
                os.environ, {store.KEYS[engine]: "fixture-key"}
            ), patch.object(provider_api, "build_opener", return_value=opener):
                self.assertEqual(
                    provider_api.complete(
                        engine, model, "fixture", effort, on_model=observed.append
                    ),
                    "ok",
                )
            sent = json.loads(opener.open.call_args.args[0].data)
            self.assertEqual(observed, ["provider/actual"])
            if engine == "deepseek":
                self.assertEqual(sent["thinking"], {"type": "enabled"})
                self.assertEqual(sent["reasoning_effort"], effort)
            else:
                self.assertEqual(sent["reasoning"], {"effort": effort, "exclude": True})
                self.assertTrue(sent["provider"]["require_parameters"])

    def test_custom_role_prompt_round_trips_and_rejects_reserved_slots(self):
        prompt = "Primera instrucción.\nSegunda instrucción."
        team = [dict(agent) for agent in TEAM]
        team[1].update(role="Diagnóstico", rolePrompt=prompt)
        store.save_team({"team": team})
        self.assertEqual(store.get_team(), team)
        with patch.object(app, "command", return_value=[]):
            data = {
                "brief": "Encargo ficticio",
                "workspace": str(store.data_dir()),
                "agents": team,
            }
            self.assertEqual(app.parse_run(data)[2], team)
            for slot, role, value in (
                (0, "Diagnóstico", prompt),
                (1, store.AUTO_ROLE, prompt),
                (1, "Diagnóstico", "x" * 2001),
            ):
                invalid = [dict(agent) for agent in team]
                invalid[slot].update(role=role, rolePrompt=value)
                with self.assertRaises(ValueError):
                    store.save_team({"team": invalid})
                with self.assertRaises(ValueError):
                    app.parse_run(dict(data, agents=invalid))
        self.assertEqual(store.get_team(), team)

    def test_claude_picker_and_exact_effort(self):
        expected = [
            "claude-opus-5-5",
            "claude-fable-5-2",
            "claude-sonnet-5-5",
            "claude-haiku-5-5",
        ]
        with patch.object(
            cli.shutil, "which", return_value="/mock/claude"
        ), patch.object(cli, "native_login", return_value=False):
            engine = next(row for row in cli.engines() if row["id"] == "claude")
            self.assertEqual(list(engine["modelSuggestions"]), expected)
            for model in expected:
                self.assertEqual(
                    engine["effortProfiles"][model],
                    ("low", "medium", "high", "xhigh", "max"),
                )
                self.assertEqual(
                    cli.command("claude", model, "xhigh")[-4:],
                    ["--model", model, "--effort", "xhigh"],
                )
            self.assertEqual(
                cli.command("claude", "fable", "max")[-4:],
                ["--model", "fable", "--effort", "max"],
            )

    def test_openrouter_catalog_is_public_metadata_and_filters_prices(self):
        response = Mock()
        response.read.return_value = json.dumps(
            {
                "data": [
                    {
                        "id": "example/free:free",
                        "name": "Free",
                        "pricing": {"prompt": "0", "completion": "0.00"},
                    },
                    {
                        "id": "example/paid:free",
                        "pricing": {
                            "prompt": "0",
                            "completion": "0",
                            "request": "0.01",
                        },
                    },
                    {"id": "example/unknown:free", "pricing": {"prompt": "0"}},
                    {
                        "id": "example/paid",
                        "pricing": {"prompt": "0.01", "completion": "0.05"},
                    },
                ]
            }
        ).encode()
        with patch.object(provider_api, "_catalog_expires", 0), patch.object(
            provider_api, "_catalog"
        ), patch.object(provider_api, "build_opener") as make_opener, server() as port:
            opener = make_opener.return_value
            opener.open.return_value = nullcontext(response)
            self.assertEqual(request(port, "/api/openrouter/models")[0], 401)
            opener.open.assert_not_called()
            _, headers, _ = request(port, "/api/session", {"password": PASS})
            cookie = headers["Set-Cookie"].split(";")[0]
            status, _, catalog = request(port, "/api/openrouter/models", cookie=cookie)
            self.assertEqual(status, 200)
            self.assertTrue(catalog["available"])
            self.assertEqual(
                {row["id"] for row in catalog["models"] if row["free"]},
                {"openrouter/free", "example/free:free"},
            )
            self.assertEqual(
                request(port, "/api/openrouter/models", cookie=cookie)[2], catalog
            )
            opener.open.assert_called_once()
            sent = opener.open.call_args.args[0]
            self.assertEqual(
                (sent.get_method(), sent.full_url),
                ("GET", provider_api.OPENROUTER_CATALOG_URL),
            )
            self.assertFalse(sent.has_header("Authorization"))

    def test_openrouter_catalog_fails_without_exposing_unverified_free_models(self):
        with patch.object(provider_api, "_catalog_expires", 0), patch.object(
            provider_api, "_catalog"
        ), patch.object(provider_api, "build_opener") as make_opener:
            make_opener.return_value.open.side_effect = TimeoutError
            catalog = provider_api.openrouter_catalog()
            self.assertFalse(catalog["available"])
            self.assertEqual(
                [row["id"] for row in catalog["models"] if row["free"]],
                ["openrouter/free"],
            )

    def test_cli_and_api_diagnostics(self):
        store.save_team(
            {
                "team": TEAM,
                "credentials": {"claude": "example-claude", "deepseek": "example-ds"},
            }
        )
        with patch.object(cli.shutil, "which", return_value="/mock/cli"), patch.object(
            cli, "native_login", return_value=False
        ):
            states = {r["id"]: r["available"] for r in cli.engines()}
            self.assertEqual(
                states,
                {"codex": False, "claude": True, "deepseek": True, "openrouter": True},
            )
        with patch.object(
            cli.subprocess,
            "run",
            return_value=Mock(returncode=0, stdout=b'{"loggedIn":true}'),
        ):
            self.assertTrue(cli.native_login("claude", "/mock/cli"))
            self.assertTrue(cli.native_login("codex", "/mock/cli"))

    def test_providers_remain_interchangeable_in_slots(self):
        with patch.object(app, "command", return_value=[]):
            for i in range(4):
                team = TEAM[i:] + TEAM[:i]
                _, _, result = app.parse_run(
                    {
                        "brief": "Encargo",
                        "workspace": str(store.data_dir()),
                        "agents": team,
                    }
                )
                self.assertEqual(
                    [x["engine"] for x in result], [x["engine"] for x in team]
                )


if __name__ == "__main__":
    unittest.main()
