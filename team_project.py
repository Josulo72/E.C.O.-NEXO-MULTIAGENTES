"""Shared UTF-8 project operations. Provider identity never grants a tool or a permission."""

import difflib
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path, PurePosixPath

MAX_FILE = 96_000
local_desktop = False
PAGE = 8000
HIDDEN = {
    "node_modules",
    "__pycache__",
    "venv",
    "dist",
    "build",
    "credentials.json",
    "auth.json",
    "id_rsa",
    "id_ed25519",
    "secrets.json",
    "secrets.yaml",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS team_attachments(
 run_id INTEGER NOT NULL REFERENCES runs(id), name TEXT NOT NULL, content TEXT NOT NULL,
 PRIMARY KEY(run_id,name));
CREATE TABLE IF NOT EXISTS team_jobs(
 run_id INTEGER NOT NULL, job TEXT NOT NULL, spec TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued', report TEXT NOT NULL DEFAULT '',
 verdict TEXT NOT NULL DEFAULT '', PRIMARY KEY(run_id,job));
CREATE TABLE IF NOT EXISTS team_checks(run_id INTEGER,job TEXT,payload TEXT NOT NULL, PRIMARY KEY(run_id,job));
CREATE TABLE IF NOT EXISTS team_edits(
 run_id INTEGER NOT NULL, job TEXT NOT NULL, path TEXT NOT NULL,
 original TEXT, content TEXT NOT NULL, PRIMARY KEY(run_id,path));
"""


def workspace(value):
    if local_desktop:
        root = Path(value)
        if root.is_absolute() and root.is_dir() and root.resolve(strict=True) == root:
            return root
        raise ValueError(
            "La carpeta elegida en el selector ha cambiado o ya no existe."
        )
    base = Path(os.environ.get("ECONEXO2_PROJECT_ROOT", "/projects")).resolve(
        strict=True
    )
    root = Path(value).resolve(strict=True)
    if not root.is_relative_to(base) or not root.is_dir():
        raise ValueError(
            "Selecciona una carpeta dentro del directorio de proyectos configurado."
        )
    return root


def rel(value):
    if not isinstance(value, str) or not value or len(value) > 400:
        raise ValueError("Ruta de proyecto no válida.")
    parts = value.split("/")
    if any(
        not p
        or p.startswith(".")
        or p.lower() in HIDDEN
        or p.endswith((" ", "."))
        or re.search(r'[\\:\x00-\x1f*?"<>|]', p)
        or p.lower().endswith((".key", ".pem", ".p12", ".pfx"))
        or re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", p, re.I)
        for p in parts
    ):
        raise ValueError("Ruta no permitida.")
    return str(PurePosixPath(*parts))


def target(root, name):
    p = root
    for part in rel(name).split("/"):
        p = p / part
        if (
            p.is_symlink()
            or getattr(p, "is_junction", lambda: False)()
            or p.resolve() != p
        ):
            raise ValueError("Los enlaces no son archivos de proyecto editables.")
    if not p.parent.is_dir():
        raise ValueError("La carpeta de destino no existe.")
    return p


def read(root, name):
    p = target(root, name)
    try:
        meta = p.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > MAX_FILE:
        raise ValueError("Solo se admiten archivos de texto normales de hasta 96 kB.")
    with p.open("rb") as f:
        data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE or b"\0" in data:
        raise ValueError("El archivo excede el límite o no es texto.")
    return data.decode("utf-8")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest() if value is not None else "absent"


def page(value, offset=0):
    if type(offset) != int or not 0 <= offset <= len(value):
        raise ValueError("Desplazamiento no válido.")
    return dict(
        text=value[offset : offset + PAGE],
        next=offset + PAGE if offset + PAGE < len(value) else None,
    )


def paths(root):
    count = 0
    for directory, dirs, names in os.walk(root, followlinks=False):

        def allowed(s):
            try:
                p = Path(directory) / s
                rel(p.relative_to(root).as_posix())
                return (
                    not p.is_symlink()
                    and not getattr(p, "is_junction", lambda: False)()
                    and (os.name != "nt" or p.resolve() == p)
                )
            except ValueError:
                return False

        dirs[:] = sorted(s for s in dirs if allowed(s))
        for name in sorted(s for s in names if allowed(s)):
            count += 1
            if count > 8000:
                raise ValueError("Más de 8000 archivos. Selecciona una subcarpeta.")
            yield (Path(directory) / name).relative_to(root).as_posix()


def difference(name, old, new):
    # Return line endings faithfully; SHA and full proposed contents are separately available.
    return "\n".join(
        difflib.unified_diff(
            (old or "").splitlines(),
            new.splitlines(),
            fromfile="a/" + name if old is not None else "/dev/null",
            tofile="b/" + name,
            lineterm="",
        )
    )


def replace_file(root, name, old, new):
    p = target(root, name)
    if read(root, name) != old:
        raise ValueError("El archivo ha cambiado fuera del equipo: " + name)
    if new is None:  # recovery of a previously absent file only
        p.unlink()
        return
    with tempfile.NamedTemporaryFile(
        dir=p.parent, prefix=".econexo2-", delete=False
    ) as f:
        tmp = Path(f.name)
        try:
            if old is not None:
                os.chmod(tmp, stat.S_IMODE(p.stat().st_mode))
            f.write(new.encode())
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if old is None:
            if os.name == "nt":
                os.rename(tmp, p)  # Windows refuses to replace an existing destination.
            else:
                os.link(tmp, p)  # fail if a new file now occupies this name
        else:
            os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)


def apply_edits(root, edits):
    for e in edits:
        if read(root, e["path"]) != e["original"]:
            raise ValueError(
                "El original ha cambiado. No se ha aplicado el lote: " + e["path"]
            )
    done = []
    try:
        for e in edits:
            replace_file(root, e["path"], e["original"], e["content"])
            done.append(e)
    except Exception:
        for e in reversed(done):
            replace_file(root, e["path"], e["content"], e["original"])
        raise


def delivery(db, rid, job):
    r = db.execute(
        "SELECT spec,report,verdict,status FROM team_jobs WHERE run_id=? AND job=?",
        (rid, job),
    ).fetchone()
    if not r or r["status"] != "done":
        raise ValueError("Entrega no disponible.")
    edits = db.execute(
        "SELECT path,original,content FROM team_edits WHERE run_id=? AND job=? ORDER BY path",
        (rid, job),
    )
    checks = db.execute(
        "SELECT payload FROM team_checks WHERE run_id=? AND job=?", (rid, job)
    ).fetchone()
    return dict(
        check=json.loads(checks[0]) if checks else None,
        job=job,
        slot=json.loads(r["spec"])["slot"],
        report=r["report"],
        verdict=r["verdict"],
        changes=[
            dict(
                path=e["path"],
                before=digest(e["original"]),
                after=digest(e["content"]),
                diff=difference(e["path"], e["original"], e["content"]),
            )
            for e in edits
        ],
    )


def validate_attachments(documents):
    if not isinstance(documents, (list, tuple)) or len(documents) > 16:
        raise ValueError("Se admiten hasta 16 documentos adjuntos.")
    total = 0
    names = set()
    for document in documents:
        if not isinstance(document, dict):
            raise ValueError("Documento adjunto inválido.")
        name, content = document.get("name"), document.get("content")
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= 255
            or not name.lower().endswith((".md", ".txt"))
            or any(c in "/\\:" or ord(c) < 32 or ord(c) == 127 for c in name)
        ):
            raise ValueError("Usa un nombre de archivo .md o .txt sin ruta.")
        if name.casefold() in names:
            raise ValueError(f"Hay dos adjuntos con el nombre {name}.")
        names.add(name.casefold())
        if not isinstance(content, str) or "\0" in content:
            raise ValueError(f"{name} debe ser un documento de texto UTF-8.")
        try:
            name.encode("utf-8")
            size = len(content.encode("utf-8"))
        except UnicodeEncodeError as error:
            raise ValueError("El adjunto contiene texto Unicode inválido.") from error
        total += size
        if size > MAX_FILE or total > 100_000:
            raise ValueError(
                "Máximo 96.000 bytes por adjunto y 100.000 bytes en total."
            )


def operations(db, rid, root, spec, args, stop=None):
    op = args.get("op")
    visible = set(spec["after"]) | set(spec.get("visible", [])) | {spec["id"]}
    rows = {
        e["path"]: e
        for e in db.execute("SELECT * FROM team_edits WHERE run_id=?", (rid,))
        if e["job"] in visible
    }

    def view(p):
        return rows[p]["content"] if p in rows else read(root, p)

    if op == "attachment":
        name = args.get("name")
        if not isinstance(name, str):
            raise ValueError("Indica el nombre del adjunto.")
        row = db.execute(
            "SELECT content FROM team_attachments WHERE run_id=? AND name=?",
            (rid, name),
        ).fetchone()
        if row is None:
            raise ValueError("Ese documento no está adjunto al encargo.")
        return page(row[0], args.get("offset", 0))
    if op == "check":
        from team_checks import run, approved_suites

        allowed = approved_suites(spec)
        suite = args.get("suite", allowed[0] if len(allowed) == 1 else None)
        if suite not in allowed or stop is None:
            raise ValueError("Selecciona una prueba del plan aprobado.")
        existing = db.execute(
            "SELECT payload FROM team_checks WHERE run_id=? AND job=?",
            (rid, spec["id"]),
        ).fetchone()
        records = json.loads(existing[0]).get("suites", {}) if existing else {}
        if suite not in records:
            records[suite] = run(
                root, {p: e["content"] for p, e in rows.items()}, stop, suite
            )
            envelope = dict(
                records[suite],
                suites=records,
                passed=all(i["passed"] for i in records.values()),
            )
            db.execute(
                "INSERT OR REPLACE INTO team_checks VALUES(?,?,?)",
                (rid, spec["id"], json.dumps(envelope)),
            )
        return records[suite]
    if op in ("list", "search"):
        names = sorted(set(paths(root)) | rows.keys())
        if op == "list":
            return page("\n".join(names), args.get("offset", 0))
        q = args.get("text")
        if not isinstance(q, str) or not 1 <= len(q) <= 200:
            raise ValueError("Texto de búsqueda no válido.")
        hits = []
        consumed = 0
        start = args.get("start", 0)
        if type(start) != int or not 0 <= start <= len(names):
            raise ValueError("Posición de búsqueda no válida.")
        for i, p in enumerate(names[start:], start):
            try:
                data = view(p)
            except (OSError, ValueError):
                continue
            consumed += len(data or "")
            for n, line in enumerate((data or "").splitlines(), 1):
                if q in line:
                    hits.append(f"{p}:{n} {line[:160]}")
                    if len(hits) >= 35:
                        return dict(matches=hits, next_file=i + 1, truncated_file=p)
            if consumed > 1_500_000:
                return dict(matches=hits, next_file=i + 1)
        return dict(matches=hits, next_file=None)
    if op == "delivery":
        job = args.get("id")
        if "revision" in args:
            n = args["revision"]
            if type(n) != int or n < 1 or job not in {spec["id"], *spec["after"]}:
                raise ValueError("Versión no accesible.")
            row = db.execute(
                "SELECT snapshot FROM team_history WHERE run_id=? AND job=? AND revision=?",
                (rid, job, n),
            ).fetchone()
            if not row:
                raise ValueError("Versión de entrega no disponible.")
            return page(row[0], args.get("offset", 0))
        if job not in spec["after"]:
            raise ValueError("La entrega no forma parte de este encargo.")
        return page(
            json.dumps(delivery(db, rid, job), ensure_ascii=False),
            args.get("offset", 0),
        )
    p = rel(args.get("path"))
    data = view(p)
    if op == "read":
        return dict(sha=digest(data), **page(data or "", args.get("offset", 0)))
    if op == "write" and p in spec["files"] and spec["kind"] == "work":
        new = args.get("content")
        if not isinstance(new, str) or len(new.encode()) > MAX_FILE or "\0" in new:
            raise ValueError("Contenido de archivo no válido.")
        if args.get("expected") != digest(data):
            raise ValueError("Lee la versión actual antes de escribir.")
        if new == data:
            raise ValueError("El contenido no cambia.")
        db.execute(
            "DELETE FROM team_checks WHERE run_id=? AND job=?", (rid, spec["id"])
        )
        if p not in rows:
            db.execute(
                "INSERT INTO team_edits VALUES (?,?,?,?,?)",
                (rid, spec["id"], p, data, new),
            )
        else:
            db.execute(
                "UPDATE team_edits SET content=? WHERE run_id=? AND job=? AND path=?",
                (new, rid, spec["id"], p),
            )
        return dict(path=p, sha=digest(new), staged=True)
    raise ValueError("Operación fuera de los permisos del plan aprobado.")
