"""Provider adapters and per-agent PTY processes."""

import errno
import json
import os
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from settings_store import (
    CLAUDE_MODEL_NAMES,
    CODEX_MODEL_NAMES,
    EFFORT_PROFILES,
    KEYS,
    MODEL,
    MODEL_SUGGESTIONS,
    credential,
    validate_effort,
)
import eco_limits
from provider_api import SPECS as API_PROVIDERS

CLIS = {"codex": "Codex", "claude": "Claude Code"}
ENGINES = CLIS | {engine: spec["name"] for engine, spec in API_PROVIDERS.items()}
TURN_TIMEOUT = eco_limits.turn_timeout()
AUTH_MESSAGES = {
    "codex": (
        "could not parse your authentication token",
        "your access token could not be refreshed",
        "not logged in",
        "missing bearer or basic authentication in header",
    ),
    "claude": ("not logged in", "authentication_failed", "invalid api key"),
}
AUTH_ACTIONS = {"codex": "codex login", "claude": "claude auth login"}


def cli_binary(engine):
    if os.name == "nt":
        native = shutil.which(engine + ".exe")
        if native:
            return native
    return shutil.which(engine)


def invocation(binary):
    if os.name == "nt" and Path(binary).suffix.lower() in (".cmd", ".bat"):
        package = {
            "codex": "@openai/codex/bin/codex.js",
            "claude": "@anthropic-ai/claude-code/cli.js",
        }
        entry = (
            Path(binary).parent / "node_modules" / package[Path(binary).stem.lower()]
        )
        node = shutil.which("node.exe")
        if not node or not entry.is_file():
            raise ValueError(
                "No se encontró el ejecutable nativo del proveedor ni su instalación de Node."
            )
        return [node, str(entry)]
    return [binary]


def turn_environment(engine, cwd, subscription=False):
    # Only use the local profile for the user's own CLI authentication.
    allowed={"PATH","SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","LANG","LC_ALL",
             "TEMP","TMP","TMPDIR","TERM","NO_COLOR","SSL_CERT_FILE","SSL_CERT_DIR"}
    if engine in CLIS:
        allowed.update({"HOME","USERPROFILE","APPDATA","LOCALAPPDATA","XDG_CONFIG_HOME",
                        "XDG_DATA_HOME","XDG_CACHE_HOME","HOMEDRIVE","HOMEPATH"})
        allowed.add("CODEX_HOME" if engine=="codex" else "CLAUDE_CONFIG_DIR")
    env={k:v for k,v in os.environ.items() if k.upper() in allowed}
    if engine not in CLIS:
        env.update(HOME=str(cwd), USERPROFILE=str(cwd))
    if not subscription:
        value=credential(engine)
        if value:
            env[KEYS[engine]]=value
    env.update(TERM="dumb",NO_COLOR="1",PYTHONIOENCODING="utf-8",PYTHONDONTWRITEBYTECODE="1")
    return env


def subscription_environment():
    env = os.environ.copy()
    for key in (
        *KEYS.values(),
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CODEX_API_BASE_URL",
    ):
        env.pop(key, None)
    return env


def native_login(engine, binary, subscription=False):
    args = ["login", "status"] if engine == "codex" else ["auth", "status", "--json"]
    try:
        proc = subprocess.run(
            [*invocation(binary), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=6,
            check=False,
            env=subscription_environment() if subscription else None,
        )
        if proc.returncode:
            return False
        if engine == "codex":
            return (
                not subscription
                or b"logged in using chatgpt" in (proc.stdout + proc.stderr).lower()
            )
        info = json.loads(proc.stdout)
        return info.get("loggedIn") is True and (
            not subscription or info.get("authMethod") == "claude.ai"
        )
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        return False


def can_wake(engine):
    if engine == "openrouter":
        return bool(credential(engine))
    if engine not in CLIS:
        return False
    binary = cli_binary(engine)
    if not binary:
        return False
    if engine == "claude" and any(
        os.environ.get(k)
        for k in (
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX",
            "CLAUDE_CODE_USE_FOUNDRY",
        )
    ):
        return False
    return native_login(engine, binary, subscription=True)


def engines():
    result = []
    for engine, name in CLIS.items():
        binary = cli_binary(engine)
        ready = bool(binary and (credential(engine) or native_login(engine, binary)))
        result.append(
            dict(
                id=engine,
                name=name,
                available=ready,
                kind="cli",
                reason="" if ready else ("sin sesión" if binary else "sin instalar"),
            )
        )
    for engine, spec in API_PROVIDERS.items():
        result.append(
            dict(
                id=engine,
                name=spec["name"],
                available=bool(credential(engine)),
                kind="api",
                defaultModel=spec["model"],
                reason="falta la clave",
            )
        )
    for engine in result:
        engine_id = engine["id"]
        engine.update(
            effortProfiles=EFFORT_PROFILES.get(engine_id, {}),
            modelSuggestions=MODEL_SUGGESTIONS.get(engine_id, ()),
        )
        model_names = {"codex": CODEX_MODEL_NAMES, "claude": CLAUDE_MODEL_NAMES}.get(
            engine_id
        )
        if model_names:
            engine["modelNames"] = model_names
    return result


def command(engine, model, effort=""):
    if (not isinstance(engine,str) or engine not in ENGINES or not isinstance(model,str)
            or (model and (not MODEL.fullmatch(model) or ".." in model.split("/")))):
        raise ValueError("Proveedor o modelo no válido.")
    validate_effort(engine, model, effort)
    if engine in API_PROVIDERS:
        spec = API_PROVIDERS[engine]
        if not credential(engine):
            raise ValueError(f"Configura {spec['key']} en el entorno del servidor.")
        args = [
            sys.executable,
            "-u",
            str(Path(__file__).with_name("provider_api.py").resolve()),
            engine,
            model,
        ]
        return [*args, effort] if effort else args
    binary = cli_binary(engine)
    if not binary:
        raise ValueError(f"{ENGINES[engine]} no está instalado o no figura en PATH.")
    if engine == "codex":
        args = [
            binary,
            "-a",
            "never",
            "-c",
            "features.shell_tool=false",
            "-c",
            "features.unified_exec=false",
            "-c",
            'web_search="disabled"',
            "exec",
            "--json",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
        ]
    else:
        args = [
            binary,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--no-session-persistence",
            "--tools",
            "",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--strict-mcp-config",
            "--setting-sources",
            "",
        ]
    if model:
        args.extend(["--model", model])
    if effort:
        args.extend(
            ["-c", f'model_reasoning_effort="{effort}"']
            if engine == "codex"
            else ["--effort", effort]
        )
    if engine == "codex":
        args.append("-")
    return [*invocation(binary), *args[1:]]


def event(engine, line):
    """Return display text, a final answer, and a provider failure, when present."""
    try:
        data = json.loads(line)
    except ValueError:
        return line, "", ""
    if not isinstance(data, dict):
        return "", "", ""
    kind = data.get("type")
    if engine == "codex":
        if kind == "item.completed":
            item = data.get("item", {})
            if item.get("type") == "agent_message":
                text = item["text"]
                return text, text, ""
            if item.get("type") == "command_execution":
                return (
                    f"$ {item.get('command', '')}\n{item.get('aggregated_output', '')}",
                    "",
                    "",
                )
        if kind == "turn.failed":
            error = data.get("error", {}).get("message", "Codex no completó el turno.")
            return error, "", error
        if kind == "error":
            return data.get("message", ""), "", ""
    elif kind == "result":
        if data.get("is_error") or data.get("subtype") != "success":
            error = data.get("result") or f"{ENGINES[engine]} no completó el turno."
            return error, "", error
        text = data.get("result", "")
        return text, text, ""
    return "", "", ""


def reported_models(engine, line):
    """Only trust model metadata in adapter envelopes, never text written by a model."""
    try:
        data = json.loads(line)
    except ValueError:
        return ()
    if not isinstance(data, dict):
        return ()
    kind, values = data.get("type"), ()
    if (
        engine == "claude"
        and kind == "assistant"
        and isinstance(data.get("message"), dict)
    ):
        values = (data["message"].get("model"),)
    elif (
        engine == "claude"
        and kind == "result"
        and isinstance(data.get("modelUsage"), dict)
    ):
        values = tuple(data["modelUsage"])
    elif (engine in API_PROVIDERS and kind == "result") or (
        engine == "codex" and kind == "turn.completed"
    ):
        values = (data.get("model"),)
    return tuple(
        value
        for value in values
        if isinstance(value, str)
        and MODEL.fullmatch(value)
        and value
        not in {"auto", "default", "unknown", "openrouter/auto", "openrouter/free"}
    )[:4]


def failure_message(engine, failure, code):
    if any(
        fragment in failure.casefold() for fragment in AUTH_MESSAGES.get(engine, ())
    ):
        return f"{ENGINES[engine]} necesita iniciar sesión. Ejecuta {AUTH_ACTIONS[engine]} y vuelve a intentarlo."
    return (
        failure or f"{ENGINES[engine]} terminó con código {code}. Consulta su terminal."
    )


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def windows_turn(args, cwd, environment, instructions, stop, handle_line):
    # Separate handles let us poll output without blocking on Windows pipe selectors.
    deadline = time.monotonic() + TURN_TIMEOUT
    with tempfile.TemporaryDirectory(prefix="econexo2-cli-") as tmp:
        output = Path(tmp) / "events"
        with output.open("wb") as writer, output.open("rb") as reader:
            process = subprocess.Popen(
                args,
                cwd=cwd,
                stdin=instructions,
                stdout=writer,
                stderr=subprocess.STDOUT,
                env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            pending = b""
            try:
                while True:
                    if stop.is_set():
                        raise InterruptedError("Ejecución detenida.")
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Se agotó el límite de {TURN_TIMEOUT} segundos."
                        )
                    code = process.poll()
                    chunk = reader.read(65536)
                    if chunk:
                        *lines, pending = (pending + chunk).split(b"\n")
                        for line in lines:
                            handle_line(line)
                        if len(pending) > 2_000_000 or reader.tell() > 64_000_000:
                            raise ValueError("La salida del CLI supera el límite.")
                    elif code is not None:
                        handle_line(pending)
                        return code
                    else:
                        stop.wait(0.1)
            finally:
                if process.poll() is None:
                    taskkill = (
                        Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                    )
                    subprocess.run(
                        [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                        capture_output=True,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    process.kill()
                process.wait()


def run_cli(engine, model, cwd, prompt, append, stop, *, effort="", standby=False):
    """Run a provider in a cancellable PTY and supply its prompt through stdin."""
    if stop.is_set():
        raise InterruptedError("Ejecución detenida.")
    if standby and not can_wake(engine):
        raise ValueError(
            "Reserva no disponible por suscripción o ruta gratuita. Revisa el equipo."
        )
    if standby and engine == "openrouter":
        model, effort = "openrouter/free", ""
    args = command(engine, model, effort) if effort else command(engine, model)
    if standby and engine == "codex":
        position = args.index("exec")
        args[position:position] = ["-c", 'forced_login_method="chatgpt"']
    subscription = standby and engine in CLIS
    environment=turn_environment(engine,cwd,subscription)
    if engine in API_PROVIDERS:
        environment.update(eco_limits.provider_env(engine,model))
    with tempfile.TemporaryFile() as instructions:
        instructions.write(prompt.encode())
        instructions.seek(0)
        master = None
        process = None
        try:
            deadline = time.monotonic() + TURN_TIMEOUT
            answer, failure = "", ""
            models = []

            def handle_line(raw):
                nonlocal answer, failure
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    return
                new = [m for m in reported_models(engine, line) if m not in models][
                    : 4 - len(models)
                ]
                if new:
                    models.extend(new)
                    append({"models_used": tuple(models)})
                display, result, error = event(engine, line)
                if display:
                    append(display[-16000:] + "\n")
                if result:
                    answer = result
                if error:
                    failure = error

            if os.name == "nt":
                code = windows_turn(
                    args, cwd, environment, instructions, stop, handle_line
                )
            else:
                import pty
                import tty

                master, slave = pty.openpty()
                try:
                    tty.setraw(slave)
                    process = subprocess.Popen(
                        args,
                        cwd=cwd,
                        stdin=instructions,
                        stdout=slave,
                        stderr=slave,
                        env=environment,
                        start_new_session=True,
                    )
                finally:
                    os.close(slave)
                code = read_pty(process, master, deadline, stop, handle_line)
            if code or failure:
                raise RuntimeError(failure_message(engine, failure, code))
            if not isinstance(answer, str) or not answer.strip():
                raise RuntimeError(
                    f"{ENGINES[engine]} no entregó un informe. Consulta su terminal."
                )
            return answer
        finally:
            if master is not None:
                os.close(master)
            if process is not None:
                kill_group(process)


def read_pty(process, master, deadline, stop, handle_line):
    pending = b""
    with selectors.DefaultSelector() as selector:
        selector.register(master, selectors.EVENT_READ)
        while True:
            if stop.is_set():
                raise InterruptedError("Ejecución detenida.")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Se agotó el límite de {TURN_TIMEOUT} segundos.")
            if not selector.select(timeout=0.25):
                continue
            try:
                chunk = os.read(master, 65536)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                chunk = b""
            if not chunk:
                handle_line(pending)
                break
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                handle_line(line)
            if len(pending) > 2_000_000:
                raise ValueError("El CLI produjo un evento demasiado grande.")
    remaining = max(0.1, deadline - time.monotonic())
    try:
        code = process.wait(timeout=remaining)
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"Se agotó el límite de {TURN_TIMEOUT} segundos.") from error
    return code
