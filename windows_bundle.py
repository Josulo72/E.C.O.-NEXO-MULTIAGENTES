"""Public Windows client. Only distribute versioned application files."""

from io import BytesIO
from functools import lru_cache
from zipfile import ZIP_DEFLATED, ZipFile

FILES = (
    "Abrir E.C.O.-NEXO.cmd",
    "desktop.py",
    "windows_credentials.py",
    "windows_bundle.py",
    "eco_limits.py", "app.py",
    "broker.py",
    "cli_process.py",
    "provider_api.py",
    "settings_store.py",
    "team_project.py",
    "team_flow.py",
    "team_journal.py",
    "team_checks.py",
    "LICENSE",
    "web/index.html",
    "web/app.js",
    "web/style.css",
    "web/gsap.min.js",
    "web/wall.webp",
    "web/room.webp",
)


@lru_cache(maxsize=1)
def bundle(root):
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name in FILES:
            archive.write(root / name, name)
    return output.getvalue()
