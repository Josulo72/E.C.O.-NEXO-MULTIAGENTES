"""Resource budgets for the local process. No network calls or project settings."""
import json
import os
from pathlib import Path
import shutil
import tempfile

MIB = 1024 * 1024


def number(name, default, low, high):
    raw = os.environ.get("ECONEXO2_" + name)
    if raw is None or raw == "":
        return default
    if not raw.isascii() or not raw.isdecimal() or len(raw)>10 or not low <= int(raw) <= high:
        raise ValueError(f"ECONEXO2_{name} debe estar entre {low} y {high}.")
    return int(raw)


def available_memory():
    try:
        if os.name == "nt":
            import ctypes
            status = (ctypes.c_ulonglong * 8)()
            status[0] = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status[2]
        else:
            free = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            limit = Path("/sys/fs/cgroup/memory.max")
            if limit.is_file():
                value = limit.read_text().strip()
                if value != "max":
                    free = min(free, max(0, int(value)-int(limit.with_name("memory.current").read_text())))
            if free >= 0:
                return free
    except (OSError, ValueError, AttributeError):
        pass
    return 512 * MIB


def disk_free(directory):
    path = Path(directory).expanduser().absolute()
    while not path.exists() and path.parent != path:
        path = path.parent
    return shutil.disk_usage(path).free


def inputs(directory=None):
    if directory is None:
        directory = os.getenv("CONTRAPUNTO_DATA") or tempfile.gettempdir()
    budget = min(available_memory() // 32, disk_free(directory) // 8,
                 number("ATTACHMENTS_MIB",64,1,256) * MIB)
    return {
        "brief": number("BRIEF_CHARS", 60000, 1, 250000),
        "count": min(number("ATTACHMENTS",128,1,256), max(1,budget // (128*1024))),
        "bytes": budget,
    }


def plan():
    scale = max(1, min(16, available_memory() // (128*MIB)))
    return (min(10*scale,number("PLAN_JOBS",100,1,256)),
            min(12*scale,number("JOB_PATHS",192,1,512)),
            min(10*scale,number("JOB_DEPS",100,1,256)))


def project_bytes(vm=False):
    # Reserve room for dependencies and extraction in the 768 MiB QEMU guest.
    return min(number("CHECK_MIB",256,1,512)*MIB, available_memory()//4,
               disk_free(tempfile.gettempdir())//4, (128 if vm else 512)*MIB)


def turn_timeout():
    return number("TURN_SECONDS",240,10,3600)


def api_timeout():
    return min(number("API_SECONDS",180,1,3600), turn_timeout())


# Values advertised by the model catalogue already fetched by the panel.
_catalogue = {}


def remember(model, row):
    provider = row.get("top_provider")
    if not isinstance(provider, dict):
        provider = {}
    profile = {}
    for key, value in (("context",provider.get("context_length") or row.get("context_length")),
                       ("output",provider.get("max_completion_tokens"))):
        if type(value) is int and 0 < value <= 100_000_000:
            profile[key] = value
    if profile:
        _catalogue[model] = profile
    else:
        _catalogue.pop(model,None)


def profile(engine, model):
    if not model:
        model = {"openrouter":"openrouter/auto","deepseek":"deepseek-flash"}.get(engine,"")
    result = dict(_catalogue.get(model,{})) if engine == "openrouter" else {}
    try:
        entries = json.loads(os.getenv("ECONEXO2_MODEL_LIMITS") or "{}")
        entry = entries.get(f"{engine}:{model}",entries.get(engine,{}))
        if not isinstance(entry,dict) or any(
            key not in ("context","output") or type(n) is not int or not 1<=n<=100_000_000
            for key,n in entry.items()
        ):
            raise ValueError
        for key,n in entry.items():
            result[key] = min(result.get(key,n),n)
    except (ValueError,TypeError,AttributeError) as exc:
        raise ValueError("Configuración ECONEXO2_MODEL_LIMITS no válida.") from exc
    return result


def provider_env(engine,model):
    # Only export validated numbers for the selected provider.
    return {"ECONEXO2_MODEL_LIMITS":json.dumps({engine:profile(engine,model)}),
            "ECONEXO2_API_SECONDS":str(api_timeout()),
            "ECONEXO2_TURN_SECONDS":str(turn_timeout()),
            "ECONEXO2_OUTPUT_TOKENS":str(number("OUTPUT_TOKENS",16384,1,1000000))}


def output_tokens(engine,model,prompt,default):
    caps = profile(engine,model)
    value = min(caps.get("output",default),number("OUTPUT_TOKENS",16384,1,1000000))
    if "context" in caps:
        # Conservative estimate, not the provider's tokenizer.
        value = min(value,caps["context"]-len(prompt.encode("utf-8"))-256)
    if value < 1:
        raise ValueError("La entrada supera el contexto configurado del modelo. Divide el encargo.")
    return value


def history_bytes(engine,model,prefix):
    caps = profile(engine,model)
    maximum = number("HISTORY_BYTES",524288,1024,4194304)
    if "context" not in caps:
        return min(maximum,115000) if not os.getenv("ECONEXO2_HISTORY_BYTES") else maximum
    reserve = min(caps.get("output",8192), number("OUTPUT_TOKENS",16384,1,1000000),caps["context"]//4)
    return min(maximum,max(0,caps["context"]-reserve-len(prefix.encode("utf-8"))-256))
