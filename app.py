"""E.C.O.-NEXO: a local, human-supervised multi-agent console."""

import hmac
import json
import os
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import settings_store
from broker import Broker
from cli_process import ENGINES, can_wake, command, engines
from provider_api import openrouter_catalog

WEB = Path(__file__).with_name("web")
DATA = Path(
    os.environ.get("CONTRAPUNTO_DATA", Path.home() / ".contrapunto")
).expanduser()
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/gsap.min.js": ("gsap.min.js", "text/javascript"),
    "/room.webp": ("room.webp", "image/webp"),
    "/wall.webp": ("wall.webp", "image/webp"),
}
ACTION = re.compile(r"/api/runs/([1-9][0-9]{0,17})(?:/(approve|accept|stop|instruct))?")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:./@-]{0,127}")
SESSION_COOKIE = "econexo_publico_session"
SESSION_LIFETIME = 30 * 24 * 60 * 60
SESSION_VALUE = re.compile(r"([0-9]{1,12})\.([0-9a-f]{64})")


def load_session_key(directory):
    filename = directory / "browser-session-key"
    try:
        key = filename.read_bytes()
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        with NamedTemporaryFile(dir=directory, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(key)
                temporary.close()
                path.replace(filename)
            finally:
                path.unlink(missing_ok=True)
    if len(key) != 32:
        raise SystemExit("La clave de sesión del navegador no es válida.")
    return key


def configured_origin(value):
    if not value:
        return None
    try:
        url = urlsplit(value)
        hostname = url.hostname or ""
        port = url.port
        valid = (
            re.fullmatch(r"[a-z0-9][a-z0-9.-]*", hostname)
            and url.username is None
            and url.password is None
            and url.path in ("", "/")
            and not url.query
            and not url.fragment
            and (
                url.scheme == "https"
                or (url.scheme == "http" and hostname in {"127.0.0.1", "localhost"})
            )
            and (port is None or port > 0)
        )
        if valid:
            default_port = 443 if url.scheme == "https" else 80
            suffix = f":{port}" if port is not None and port != default_port else ""
            return f"{url.scheme}://{hostname}{suffix}"
    except ValueError:
        pass
    raise ValueError(
        "CONTRAPUNTO_PUBLIC_ORIGIN debe ser una URL HTTPS de E.C.O.-NEXO, sin ruta."
    )


def parse_run(data):
    if not isinstance(data, dict):
        raise ValueError("El encargo debe ser un objeto JSON.")
    brief, workspace, agents = (
        data.get(key) for key in ("brief", "workspace", "agents")
    )
    if not isinstance(brief, str) or not 1 <= len(brief.strip()) <= 12_000:
        raise ValueError("Escribe un encargo de hasta 12.000 caracteres.")
    if not isinstance(workspace, str) or len(workspace) > 1024:
        raise ValueError("La carpeta de trabajo no es válida.")
    folder = Path(workspace.strip() or ".").expanduser().resolve()
    if not folder.is_dir():
        raise ValueError("La carpeta de trabajo no existe.")
    if not isinstance(agents, list) or not 1 <= len(agents) <= 4:
        raise ValueError("Elige un orquestador y hasta tres trabajadores.")
    configured = []
    used_terminals = set()
    for slot, agent in enumerate(agents):
        if not isinstance(agent, dict):
            raise ValueError("Configuración de agente inválida.")
        terminal = agent.get("terminal", slot)
        if (
            type(terminal) is not int
            or terminal not in range(4)
            or (slot == 0) != (terminal == 0)
            or terminal in used_terminals
        ):
            raise ValueError("La selección de terminales no es válida.")
        used_terminals.add(terminal)
        engine = agent.get("engine")
        model = agent.get("model", "")
        role = agent.get("role")
        if not isinstance(engine, str) or engine not in ENGINES:
            raise ValueError(
                f"Elige un proveedor compatible para el puesto {slot + 1}."
            )
        if not isinstance(model, str) or (model and not MODEL.fullmatch(model)):
            raise ValueError(
                f"Identificador de modelo inválido en el puesto {slot + 1}."
            )
        if not isinstance(role, str) or not 1 <= len(role.strip()) <= 60:
            raise ValueError(
                f"Escribe un rol de hasta 60 caracteres para el puesto {slot + 1}."
            )
        standby = agent.get("standby", False)
        if type(standby) is not bool or (standby and slot == 0):
            raise ValueError("Reserva de trabajador inválida.")
        if standby and (
            agent.get("autoWake", True) is not True or not can_wake(engine)
        ):
            continue
        if standby and engine == "openrouter":
            model, effort = "openrouter/free", ""
        else:
            effort = settings_store.validate_effort(
                engine, model, agent.get("effort", "")
            )
        config = {
            "engine": engine,
            "model": model,
            "role": "Orquestador" if slot == 0 else role.strip(),
        }
        if standby:
            config["standby"] = True
        if terminal != len(configured):
            config["terminal"] = terminal
        if effort:
            config["effort"] = effort
        role_prompt = settings_store.validate_role_prompt(
            config["role"], agent.get("rolePrompt", "")
        )
        if role_prompt:
            config["rolePrompt"] = role_prompt
        command(engine, model, effort) if effort else command(engine, model)
        configured.append(config)
    return brief.strip(), folder, configured


class Handler(BaseHTTPRequestHandler):
    def send(self, status, data, kind="application/json", *, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def json(self, status, value, *, cookie=None):
        self.send(status, json.dumps(value, ensure_ascii=False).encode(), cookie=cookie)

    def session_signature(self, expiry):
        return hmac.new(
            self.server.session_key, expiry.encode("ascii"), "sha256"
        ).hexdigest()

    def has_browser_session(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        session = cookies.get(SESSION_COOKIE)
        match = SESSION_VALUE.fullmatch(session.value) if session else None
        if not match:
            return False
        expiry, signature = match.groups()
        return int(expiry) > time.time() and hmac.compare_digest(
            signature, self.session_signature(expiry)
        )

    def browser_cookie(self, *, clear=False):
        expiry = str(int(time.time()) + SESSION_LIFETIME)
        value = "" if clear else f"{expiry}.{self.session_signature(expiry)}"
        age = 0 if clear else SESSION_LIFETIME
        cookie = f"{SESSION_COOKIE}={value}; Path=/api; Max-Age={age}; HttpOnly; SameSite=Strict"
        if self.server.origins[self.headers["Host"].lower()].startswith("https://"):
            cookie += "; Secure"
        return cookie

    def has_access_key(self):
        token = self.headers.get("X-Contrapunto-Key", "")
        return hmac.compare_digest(token.encode(), self.server.key.encode())

    def trusted(self):
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        expected = self.server.origins.get(host)
        if not expected or (origin is not None and origin != expected):
            self.json(403, {"error": "Origen no autorizado."})
            return False
        session_login = self.command == "POST" and self.path == "/api/session"
        if self.path.startswith("/api/") and not session_login:
            if not (self.has_access_key() or self.has_browser_session()):
                self.json(401, {"error": "Inicia sesión para abrir tu equipo."})
                return False
        return True

    def do_GET(self):
        if not self.trusted():
            return
        if self.path in ASSETS:
            name, kind = ASSETS[self.path]
            self.send(200, (WEB / name).read_bytes(), kind)
        elif self.path == "/healthz":
            self.json(200, {"ok": True})
        elif self.path == "/windows-v3.zip":
            from windows_bundle import bundle

            self.send(200, bundle(WEB.parent), "application/zip")
        elif self.path == "/api/team":
            result = {"team": settings_store.get_team(), "supportsAttachments": True, "credentialStatus": settings_store.credential_status()}
            if picker := getattr(self.server, "folder_picker", None):
                result.update(localDesktop=True, selectedFolder=picker.selected)
            self.json(200, result)
        elif self.path == "/api/engines":
            self.json(200, engines())
        elif self.path == "/api/openrouter/models":
            self.json(200, openrouter_catalog())
        elif match := re.fullmatch(
            r"/api/runs/([1-9][0-9]{0,17})/attachments", self.path
        ):
            self.json(200, self.server.broker.attachments(int(match[1])))
        elif self.path == "/api/runs":
            self.json(200, self.server.broker.recent())
        else:
            route = ACTION.fullmatch(self.path)
            if not route or route[2]:
                self.json(404, {"error": "Ruta desconocida."})
                return
            try:
                self.json(200, self.server.broker.get(int(route[1])))
            except LookupError as error:
                self.json(404, {"error": str(error)})

    def do_POST(self):
        if not self.trusted():
            return
        if self.headers.get_content_type() != "application/json":
            self.json(415, {"error": "Se requiere JSON."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = 1_000_000 if self.path == "/api/runs" else 100_000
            if not 0 < size <= limit:
                raise ValueError("Tamaño de solicitud inválido.")
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/session":
                password = data.get("password", "") if isinstance(data, dict) else ""
                expected = self.server.panel_password
                matches = bool(
                    expected
                    and isinstance(password, str)
                    and hmac.compare_digest(password.encode(), expected)
                )
                if not (matches or self.has_access_key()):
                    self.json(
                        401,
                        {
                            "error": "No se pudo iniciar sesión. Comprueba la contraseña del panel."
                        },
                    )
                    return
                self.json(200, {"ok": True}, cookie=self.browser_cookie())
                return
            if self.path == "/api/session/logout":
                self.json(200, {"ok": True}, cookie=self.browser_cookie(clear=True))
                return
            if self.path == "/api/credentials":
                settings_store.save_credentials(data)
                self.json(200, {"credentialStatus": settings_store.credential_status()})
                return
            if self.path == "/api/team":
                settings_store.save_team(data)
                self.json(200, {"ok": True})
                return
            if self.path == "/api/runs":
                if picker := getattr(self.server, "folder_picker", None):
                    picker.validate(
                        data.get("workspace") if isinstance(data, dict) else None
                    )
                run_id = self.server.broker.create(
                    *parse_run(data), attachments=data.get("attachments", [])
                )
                self.json(202, {"id": run_id})
                return
            if self.path == "/api/workspace/pick" and (
                picker := getattr(self.server, "folder_picker", None)
            ):
                self.json(200, {"workspace": picker.choose()})
                return
            route = ACTION.fullmatch(self.path)
            if not route or not route[2]:
                self.json(404, {"error": "Ruta desconocida."})
                return
            if route[2] == "instruct":
                self.server.broker.instruct(int(route[1]), data.get("message"))
                self.json(200, {"ok": True})
                return
            actions = {
                "approve": self.server.broker.approve,
                "accept": self.server.broker.accept,
                "stop": self.server.broker.stop,
            }
            actions[route[2]](int(route[1]))
            self.json(200, {"ok": True})
        except (ValueError, OSError) as error:
            self.json(400, {"error": str(error)})
        except RuntimeError as error:
            self.json(409, {"error": str(error)})


def main():
    import fcntl

    os.umask(0o077)
    password = os.environ.pop("ECONEXO2_PANEL_PASSWORD", "")
    if password and len(password) < 16:
        raise SystemExit("ECONEXO2_PANEL_PASSWORD requiere al menos 16 caracteres.")
    public = configured_origin(os.environ.get("CONTRAPUNTO_PUBLIC_ORIGIN", "").strip())
    bind = os.environ.get("CONTRAPUNTO_BIND", "127.0.0.1")
    if bind not in {"127.0.0.1", "0.0.0.0"}:
        raise SystemExit("CONTRAPUNTO_BIND debe ser 127.0.0.1 o 0.0.0.0.")
    if (public or bind == "0.0.0.0") and not password:
        raise SystemExit(
            "Configura ECONEXO2_PANEL_PASSWORD antes de exponer el servicio."
        )
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (DATA / "instance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(
                "E.C.O.-NEXO ya está usando este directorio de datos."
            ) from None
        port = int(os.environ.get("CONTRAPUNTO_PORT", "8127"))
        with ThreadingHTTPServer((bind, port), Handler) as server:
            local = f"127.0.0.1:{server.server_port}"
            server.origins = {
                local: f"http://{local}",
                f"localhost:{server.server_port}": f"http://localhost:{server.server_port}",
            }
            if public:
                server.origins[urlsplit(public).netloc] = public
            server.key = secrets.token_urlsafe(32)
            server.panel_password = password.encode()
            settings_store.configure_cipher(
                os.environ.pop("ECONEXO2_CREDENTIAL_KEY", "") or password
            )
            server.session_key = load_session_key(DATA)
            server.broker = Broker(DATA / "tasks.sqlite3")
            address = public or server.origins[local]
            print(address if password else f"{address}/#{server.key}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.broker.close()


if __name__ == "__main__":
    main()
