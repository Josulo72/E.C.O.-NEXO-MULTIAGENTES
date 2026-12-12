"""Single-team settings and write-only provider credentials in the service data volume."""

import base64
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from contextlib import closing

KEYS = {
    "codex": "CODEX_API_KEY",
    "claude": "CLAUDE_CODE_OAUTH_TOKEN",
    "deepseek": "DEEPSEEK_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:./@-]{0,127}")
AUTO_ROLE = "Automática"
STANDARD_EFFORT = ("low", "medium", "high")
CLAUDE_EFFORT = (*STANDARD_EFFORT, "xhigh", "max")
CLAUDE_MODEL_NAMES = {
    "claude-opus-5-5": "Opus 5.5",
    "claude-fable-5-2": "Fable 5.2",
    "claude-sonnet-5-5": "Sonnet 5.5",
    "claude-haiku-5-5": "Haiku 5.5",
}
# The models requested for this picker, in their desktop display order.
CODEX_MODEL_NAMES = {
    "gpt-6.3-astra": "GPT-6.3 Astra",
    "gpt-6.2-sol": "GPT-6.2 Sol",
    "gpt-6.2-astra": "GPT-6.2 Astra",
    "gpt-6.1-terra": "GPT-6.1 Terra",
    "gpt-6.1-sol": "GPT-6.1 Sol",
    "gpt-6-astra": "GPT-6 Astra",
    "gpt-6-sol": "GPT-6 Sol",
    "gpt-6-luna": "GPT-6 Luna",
    "gpt-5.6-luna": "GPT-5.6 Luna",
}
CODEX_EFFORT = (*STANDARD_EFFORT, "xhigh", "max")

# A conservative catalog for the shipped adapters. Other model IDs remain usable
# with the provider's default effort. Aliases can be remapped by the provider.
EFFORT_PROFILES = {
    "codex": {
        # Levels from the bundled catalog of Codex 0.172.0.
        **{
            model: CODEX_EFFORT if model.endswith("-luna") else (*CODEX_EFFORT, "ultra")
            for model in CODEX_MODEL_NAMES
        },
        # Keep loading old explicit effort settings without advertising old models.
        **{
            model: (*STANDARD_EFFORT, "xhigh")
            for model in ("gpt-5.3-codex", "gpt-5.4", "gpt-5.4-mini")
        },
    },
    "claude": {
        **{
            model: (*STANDARD_EFFORT, "max")
            for model in ("sonnet", "opus", "claude-sonnet-4-6", "claude-opus-4-6")
        },
        **dict.fromkeys(CLAUDE_MODEL_NAMES, CLAUDE_EFFORT),
        **{
            model: CLAUDE_EFFORT
            for model in (
                "fable",
                "claude-fable-5",
                "claude-fable-5-1",
                "claude-sonnet-5",
                "claude-opus-4-7",
                "claude-opus-4-8",
                "claude-opus-5",
            )
        },
    },
    "deepseek": {
        model: ("none", "low", "high", "max")
        for model in ("", "deepseek-flash", "deepseek-v4-pro")
    },
    "openrouter": {
        "openai/gpt-5.4": ("none", *STANDARD_EFFORT, "xhigh"),
        "anthropic/claude-sonnet-4.6": STANDARD_EFFORT,
        "anthropic/claude-opus-4.6": STANDARD_EFFORT,
    },
}
MODEL_SUGGESTIONS = {
    "claude": tuple(CLAUDE_MODEL_NAMES),
    "codex": tuple(CODEX_MODEL_NAMES),
    "deepseek": ("deepseek-flash", "deepseek-v4-pro"),
}


def validate_effort(engine, model, effort):
    if not isinstance(effort, str) or (
        effort and effort not in EFFORT_PROFILES.get(engine, {}).get(model, ())
    ):
        raise ValueError(
            "El esfuerzo elegido no está disponible para ese proveedor y modelo."
        )
    return effort


def validate_role_prompt(role, prompt):
    if not isinstance(prompt, str) or len(prompt) > 2000:
        raise ValueError("El prompt de la función admite hasta 2.000 caracteres.")
    prompt = prompt.strip()
    if prompt and role in (AUTO_ROLE, "Orquestador"):
        raise ValueError(
            "Automática y Orquestador son nombres reservados para funciones sin prompt propio."
        )
    return prompt


def data_dir():
    return Path(
        os.environ.get("CONTRAPUNTO_DATA", Path.home() / ".contrapunto")
    ).expanduser()


def connect():
    db = sqlite3.connect(data_dir() / "settings.sqlite3", timeout=10)
    db.execute(
        "CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    return db


def get_team():
    with closing(connect()) as db:
        row = db.execute("SELECT value FROM settings WHERE name='team'").fetchone()
        return json.loads(row[0]) if row else None


_cipher = None


def use_windows_credentials():
    from windows_credentials import WindowsCipher

    global _cipher
    _cipher = WindowsCipher()
    return _cipher


def configure_cipher(secret):
    global _cipher
    if not secret:
        _cipher = None
        return
    from cryptography.fernet import Fernet

    with closing(connect()) as db, db:
        db.execute(
            "INSERT OR IGNORE INTO settings VALUES ('encryption-salt',?)",
            (os.urandom(24).hex(),),
        )
        salt = bytes.fromhex(
            db.execute(
                "SELECT value FROM settings WHERE name='encryption-salt'"
            ).fetchone()[0]
        )
    key = hashlib.pbkdf2_hmac("sha256", secret.encode(), salt, 600000, 32)
    _cipher = Fernet(base64.urlsafe_b64encode(key))
    return _cipher


def credential(engine):
    key = KEYS[engine]
    with closing(connect()) as db:
        row = db.execute("SELECT value FROM settings WHERE name=?", (key,)).fetchone()
    if row:
        if _cipher is None:
            raise ValueError("Falta la clave de cifrado del servicio.")
        if os.name == "nt":
            from windows_credentials import WindowsCipher

            if isinstance(_cipher, WindowsCipher):
                return _cipher.decrypt(row[0].encode("ascii")).decode("ascii")
        from cryptography.fernet import InvalidToken

        try:
            return _cipher.decrypt(row[0].encode("ascii")).decode("ascii")
        except InvalidToken:
            raise ValueError(
                "No se pudo leer la credencial guardada. Comprueba la clave de cifrado."
            ) from None
    return os.environ.get(key, "").strip()


def credential_status():
    with closing(connect()) as db:
        stored = {row[0] for row in db.execute("SELECT name FROM settings")}
    return {
        engine: "saved" if name in stored else "environment" if os.environ.get(name, "").strip() else "empty"
        for engine, name in KEYS.items()
    }


def encrypted_credentials(updates):
    if not isinstance(updates, dict) or any(
        k not in KEYS
        or not isinstance(v, str)
        or not 1 <= len(v) <= 8192
        or not v.isascii()
        or not all(33 <= ord(c) <= 126 for c in v)
        for k, v in updates.items()
    ):
        raise ValueError("Credencial no válida.")
    if updates and _cipher is None:
        raise ValueError(
            "Configura la contraseña del panel antes de guardar credenciales."
        )
    return [(KEYS[k], _cipher.encrypt(v.encode("ascii")).decode("ascii")) for k, v in updates.items()]


def save_credentials(updates):
    rows = encrypted_credentials(updates)
    if not rows:
        raise ValueError("Introduce al menos una clave.")
    with closing(connect()) as db, db:
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", rows)


def save_team(payload):
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("team"), list)
        or len(payload["team"]) != 4
    ):
        raise ValueError("Se necesitan cuatro puestos.")
    team = []
    for slot, agent in enumerate(payload["team"]):
        if not isinstance(agent, dict):
            raise ValueError("Puesto no válido.")
        engine, model, role = (agent.get(k) for k in ("engine", "model", "role"))
        if (
            not isinstance(engine, str)
            or engine not in KEYS
            or not isinstance(model, str)
            or (model and not MODEL.fullmatch(model))
        ):
            raise ValueError("Proveedor o modelo no válido.")
        if not isinstance(role, str) or not 1 <= len(role.strip()) <= 60:
            raise ValueError("Función no válida.")
        normalized = dict(engine=engine, model=model, role=role.strip())
        effort = validate_effort(engine, model, agent.get("effort", ""))
        if effort:
            normalized["effort"] = effort
        role_prompt = validate_role_prompt(
            normalized["role"] if slot else "Orquestador", agent.get("rolePrompt", "")
        )
        if role_prompt:
            normalized["rolePrompt"] = role_prompt
        if slot and agent.get("autoWake") is False:
            normalized["autoWake"] = False
        team.append(normalized)
    updates = encrypted_credentials(payload.get("credentials", {}))
    with closing(connect()) as db, db:
        if payload.get("onlyIfEmpty") is True:
            if updates:
                raise ValueError("La migración no admite credenciales.")
            db.execute(
                "INSERT OR IGNORE INTO settings VALUES ('team',?)", (json.dumps(team),)
            )
        else:
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('team',?)", (json.dumps(team),)
            )
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?,?)",
            updates,
        )
