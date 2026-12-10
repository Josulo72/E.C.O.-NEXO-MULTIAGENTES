"""Check the real desktop launcher with a temporary user profile and a fake browser."""

import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from urllib.parse import urlsplit


class DesktopStartup(unittest.TestCase):
    def test_clean_profile(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root / "copia limpia"
            checkout.mkdir()
            # Run the same files a desktop user needs, independently of the checkout.
            for path in source.glob("*.py"):
                if not path.name.startswith("test_"):
                    shutil.copy2(path, checkout)
            for name in ("Abrir E.C.O.-NEXO.cmd", "abrir.sh", "LICENSE"):
                shutil.copy2(source / name, checkout)
            shutil.copytree(source / "web", checkout / "web")
            home = root / "perfil"
            home.mkdir()
            signal = root / "salir"
            browser_file = root / "ventana"
            # Capture just the new browser's URL. Close the server cleanly after the check.
            (root / "sitecustomize.py").write_text(
                "import os, threading, time, webbrowser\n"
                "from pathlib import Path\n"
                "from http.server import ThreadingHTTPServer\n"
                "def open_window(url, *args, **kwargs):\n"
                "    destination = Path(os.environ['TEST_WINDOW'])\n"
                "    complete = destination.with_suffix('.tmp')\n"
                "    complete.write_text(url, encoding='ascii')\n"
                "    complete.replace(destination)\n"
                "    return True\n"
                "webbrowser.open = open_window\n"
                "serve = ThreadingHTTPServer.serve_forever\n"
                "def run(server, *args, **kwargs):\n"
                "    def watch():\n"
                "        while not Path(os.environ['TEST_STOP']).exists(): time.sleep(.1)\n"
                "        server.shutdown()\n"
                "    threading.Thread(target=watch,daemon=True).start()\n"
                "    return serve(server,*args,**kwargs)\n"
                "ThreadingHTTPServer.serve_forever = run\n",
                encoding="utf-8",
            )
            env = dict(
                os.environ,
                HOME=str(home),
                LOCALAPPDATA=str(home),
                XDG_DATA_HOME=str(home),
                PYTHONPATH=str(root),
                PYTHONDONTWRITEBYTECODE="1",
                TEST_WINDOW=str(browser_file),
                TEST_STOP=str(signal),
            )
            for key in (
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "DEEPSEEK_API_KEY",
                "OPENROUTER_API_KEY",
            ):
                env.pop(key, None)
            command = (
                ["cmd.exe", "/d", "/c", "Abrir E.C.O.-NEXO.cmd"]
                if os.name == "nt"
                else ["sh", "abrir.sh"]
            )
            with subprocess.Popen(
                command,
                cwd=checkout,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as proc:
                try:
                    deadline = time.monotonic() + 40
                    while (
                        not browser_file.exists()
                        and proc.poll() is None
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.1)
                    self.assertTrue(
                        browser_file.is_file(),
                        f"El lanzador no abrió la ventana (salida {proc.poll()}).",
                    )
                    addr = urlsplit(browser_file.read_text(encoding="ascii"))
                    self.assertEqual(addr.hostname, "127.0.0.1")
                    conn = http.client.HTTPConnection(
                        addr.hostname, addr.port, timeout=10
                    )
                    try:
                        conn.request("GET", "/api/team")
                        response = conn.getresponse()
                        self.assertEqual(response.status, 401)
                        response.read()
                        conn.request(
                            "POST",
                            "/api/session",
                            "{}",
                            {
                                "Content-Type": "application/json",
                                "X-Contrapunto-Key": addr.fragment,
                            },
                        )
                        response = conn.getresponse()
                        self.assertEqual(response.status, 200)
                        cookie = response.getheader("Set-Cookie").split(";")[0]
                        response.read()
                        conn.request("GET", "/api/team", headers={"Cookie": cookie})
                        response = conn.getresponse()
                        self.assertEqual(response.status, 200)
                        config = json.load(response)
                        self.assertIsNone(config["team"])
                        self.assertIsNone(config["selectedFolder"])
                        self.assertTrue(config["localDesktop"])
                        conn.request("GET", "/api/runs", headers={"Cookie": cookie})
                        self.assertEqual(json.load(conn.getresponse()), [])
                    finally:
                        conn.close()
                finally:
                    signal.touch()
                    proc.wait(timeout=12)
