"""Text-only API providers. Runs as a child so a stopped turn cancels its request."""

import json
import os
import sys
from decimal import Decimal, InvalidOperation
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
import eco_limits
from settings_store import MODEL, validate_effort

SPECS = {
    "deepseek": {
        "name": "DeepSeek API",
        "key": "DEEPSEEK_API_KEY",
        "url": "https://api.deepseek.com/chat/completions",
        "model": "deepseek-flash",
        "default_request": {"max_tokens": 8192, "thinking": {"type": "disabled"}},
    },
    "openrouter": {
        "name": "OpenRouter API",
        "key": "OPENROUTER_API_KEY",
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "model": "openrouter/auto",
        "default_request": {
            "max_tokens": 8192,
            "reasoning": {"effort": "low", "exclude": True},
        },
    },
}


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENROUTER_CATALOG_URL = "https://openrouter.ai/api/v1/models"
OPENROUTER_ROUTERS = (
    {"id": "openrouter/auto", "name": "OpenRouter Auto", "free": False},
    {"id": "openrouter/free", "name": "OpenRouter Gratis", "free": True},
)
_catalog = {"models": OPENROUTER_ROUTERS, "available": False}
_catalog_expires = 0
_catalog_lock = Lock()


def openrouter_catalog():
    """Fetch public model metadata without forwarding service credentials."""
    global _catalog, _catalog_expires
    with _catalog_lock:
        if monotonic() < _catalog_expires:
            return _catalog
        try:
            req = Request(
                OPENROUTER_CATALOG_URL, headers={"Accept": "application/json"}
            )
            with build_opener(RejectRedirects()).open(req, timeout=5) as response:
                rows = json.loads(response.read(5_000_000))["data"]
            if not isinstance(rows, list) or not rows:
                raise ValueError("El catálogo no contiene modelos.")
            routers = {router["id"] for router in OPENROUTER_ROUTERS}
            models = {}
            for row in rows:
                model_id = row.get("id")
                if (
                    not isinstance(model_id, str)
                    or not MODEL.fullmatch(model_id)
                    or model_id in routers
                ):
                    continue
                name = row.get("name")
                models[model_id] = {
                    "id": model_id,
                    "name": name[:150] if isinstance(name, str) else model_id,
                    "free": model_id.endswith(":free")
                    and _free_pricing(row.get("pricing")),
                }
                eco_limits.remember(model_id,row)
            if not models:
                raise ValueError("El catálogo no contiene identificadores válidos.")
            ordered = sorted(
                models.values(), key=lambda item: (item["name"].casefold(), item["id"])
            )
            _catalog = {"models": [*OPENROUTER_ROUTERS, *ordered], "available": True}
            _catalog_expires = monotonic() + 600
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            _catalog = {"models": OPENROUTER_ROUTERS, "available": False}
            _catalog_expires = monotonic() + 60
        return _catalog


def _free_pricing(pricing):
    if not isinstance(pricing, dict) or not {"prompt", "completion"} <= pricing.keys():
        return False
    try:
        return all(Decimal(value) == 0 for value in pricing.values())
    except (InvalidOperation, TypeError, ValueError):
        return False


def error_message(spec, status):
    if status in {401, 403}:
        return f"{spec['name']} rechazó la clave. Revisa {spec['key']} en el entorno del servidor."
    if status == 402:
        return f"{spec['name']} indica que falta saldo o crédito."
    if status == 429:
        return f"{spec['name']} alcanzó su límite de solicitudes. Inténtalo más tarde."
    if status in {400, 404, 422}:
        return f"{spec['name']} rechazó la solicitud ({status}). Revisa el identificador del modelo."
    return f"{spec['name']} respondió con un error ({status})."


class ModelUnavailable(ValueError):
    pass


def complete(engine, model, prompt, effort="", on_model=None):
    if engine != "openrouter" or model != "openrouter/free":
        return request_completion(engine, model, prompt, effort, on_model)
    try:
        return request_completion(
            engine, model, prompt, effort, on_model, free_only=True
        )
    except ModelUnavailable as error:
        last_error = error
    alternatives = [
        m["id"]
        for m in openrouter_catalog()["models"]
        if m["free"] and m["id"].endswith(":free")
    ]
    for candidate in alternatives[:3]:
        try:
            return request_completion(
                engine, candidate, prompt, "", on_model, free_only=True
            )
        except ModelUnavailable as error:
            last_error = error
    raise ValueError(
        f"No hay otro modelo gratuito disponible en este intento. {last_error}"
    )


def request_completion(engine, model, prompt, effort, on_model, free_only=False):
    spec = SPECS[engine]
    key = os.environ.get(spec["key"], "").strip()
    if not key:
        raise ValueError(f"Configura {spec['key']} en el entorno del servidor.")
    if any(not 33 <= ord(char) <= 126 for char in key):
        raise ValueError(
            f"Revisa {spec['key']}. La clave debe estar en una sola línea y sin espacios."
        )
    model_id = model or spec["model"]
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 4096,
        "stream": False,
    }
    if model_id == spec["model"]:
        payload.update(spec["default_request"])
    validate_effort(engine, model, effort)
    payload["max_tokens"]=eco_limits.output_tokens(engine,model_id,prompt,payload["max_tokens"])
    if effort and engine == "deepseek":
        payload["thinking"] = {"type": "disabled" if effort == "none" else "enabled"}
        if effort != "none":
            payload["reasoning_effort"] = effort
    elif effort and engine == "openrouter":
        payload["reasoning"] = {"effort": effort, "exclude": True}
        payload["provider"] = {"require_parameters": True}
    if free_only:
        payload.setdefault("provider", {})["max_price"] = {
            "prompt": 0,
            "completion": 0,
            "request": 0,
        }
    request = Request(
        spec["url"],
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with build_opener(RejectRedirects()).open(request, timeout=eco_limits.api_timeout()) as response:
            data = json.loads(response.read(2_000_000))
    except HTTPError as error:
        if error.code in {404, 408, 422, 429} or error.code >= 500:
            raise ModelUnavailable(error_message(spec, error.code)) from None
        raise ValueError(error_message(spec, error.code)) from None
    except TimeoutError:
        raise ModelUnavailable(
            f"{spec['name']} agotó el tiempo de respuesta."
        ) from None
    except (URLError, OSError):
        raise ValueError(
            f"No se pudo completar la conexión con {spec['name']}."
        ) from None
    except (UnicodeError, json.JSONDecodeError):
        raise ModelUnavailable(
            f"{spec['name']} devolvió una respuesta ilegible."
        ) from None

    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        code = data["error"].get("code")
        if type(code) is int:
            if code in {404, 408, 422, 429} or code >= 500:
                raise ModelUnavailable(error_message(spec, code))
            raise ValueError(error_message(spec, code))
        raise ValueError(f"{spec['name']} indicó un error al generar la respuesta.")

    try:
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ModelUnavailable(
                f"{spec['name']} agotó el límite de respuesta. Acorta el encargo o elige otro modelo."
            )
        content = choice["message"]["content"]
    except (IndexError, KeyError, TypeError, AttributeError):
        raise ModelUnavailable(
            f"{spec['name']} no devolvió un informe de texto."
        ) from None
    if not isinstance(content, str) or not content.strip():
        raise ModelUnavailable(f"{spec['name']} no devolvió un informe de texto.")
    reported = data.get("model")
    if on_model is not None and isinstance(reported, str) and MODEL.fullmatch(reported):
        on_model(reported)
    return content


def main():
    reported = []
    try:
        result = complete(
            sys.argv[1],
            sys.argv[2],
            sys.stdin.read(),
            effort=sys.argv[3] if len(sys.argv) > 3 else "",
            on_model=reported.append,
        )
    except ValueError as error:
        print(json.dumps({"type": "result", "subtype": "error", "result": str(error)}))
        return 1
    print(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "result": result,
                "model": reported[0] if reported else None,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
