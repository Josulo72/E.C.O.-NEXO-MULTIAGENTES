"""Start the local desktop panel and open the native folder picker."""

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading

PORT = 8129


def pick_folder():
    if sys.platform == "darwin":
        script = (
            'try\nreturn POSIX path of (choose folder with prompt "Elegir carpeta para E.C.O.-NEXO")'
            '\non error number -128\nreturn ""\nend try'
        )
        return subprocess.check_output(
            ["/usr/bin/osascript", "-e", script], text=True
        ).rstrip("\n")
    import tkinter as tk
    from tkinter import filedialog

    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(
            parent=window,
            mustexist=True,
            title="Elegir carpeta de trabajo · E.C.O.-NEXO2 v3",
        )
    finally:
        window.destroy()


class FolderPicker:
    def __init__(self):
        self.lock = threading.Lock()
        self.selected = None

    def choose(self):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("Ya hay un selector de carpetas abierto.")
        try:
            # Tk needs its own main thread. A separate process also permits cancellation.
            proc = subprocess.run(
                [sys.executable, __file__, "--pick"], capture_output=True
            )
            if proc.returncode:
                raise ValueError(
                    "No se pudo abrir el selector. Comprueba que Python incluye Tk."
                )
            value = json.loads(proc.stdout)
            if value:
                folder = Path(value).resolve(strict=True)
                if not folder.is_dir():
                    raise ValueError("La carpeta seleccionada ya no existe.")
                self.selected = str(folder)
            return self.selected
        finally:
            self.lock.release()

    def validate(self, value):
        if (
            not self.selected
            or self.selected != value
            or str(Path(value).resolve(strict=True)) != value
        ):
            raise ValueError(
                "Elige la carpeta de este encargo con el selector de carpetas."
            )


def data_directory():
    if os.name == "nt":
        parent = Path(os.environ["LOCALAPPDATA"])
    elif sys.platform == "darwin":
        parent = Path.home() / "Library" / "Application Support"
    else:
        parent = Path(
            os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
        )
    return parent / "ECO-NEXO-Publico" / "v3"


def lock_instance(lock):
    if os.name == "nt":
        import msvcrt

        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def desktop_cipher(data):
    import app
    import settings_store

    if os.name == "nt":
        return settings_store.use_windows_credentials()
    keys = data / "credenciales"
    keys.mkdir(mode=0o700, exist_ok=True)
    return settings_store.configure_cipher(app.load_session_key(keys).hex())


def main():
    import errno
    import webbrowser
    from http.server import ThreadingHTTPServer

    if os.name != "nt":
        os.umask(0o077)
    data = data_directory()
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.environ["CONTRAPUNTO_DATA"] = str(data)
    import app
    import team_project

    address = f"127.0.0.1:{PORT}"
    origin = f"http://{address}"
    ticket = data / "launcher-ticket"
    with (data / "instance.lock").open("a+b") as lock:
        try:
            lock_instance(lock)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            if ticket.exists():
                token = (
                    desktop_cipher(data).decrypt(ticket.read_bytes()).decode("ascii")
                )
                webbrowser.open(f"{origin}/#{token}")
            else:
                print(
                    "El panel está arrancando. Vuelve a abrir el lanzador en unos segundos."
                )
            return

        with ThreadingHTTPServer(("127.0.0.1", PORT), app.Handler) as server:
            cipher = desktop_cipher(data)
            team_project.local_desktop = True
            server.folder_picker = FolderPicker()
            server.origins = {address: origin}
            server.key = secrets.token_urlsafe(32)
            server.panel_password = b""
            server.session_key = app.load_session_key(data)
            server.broker = app.Broker(data / "tasks.sqlite3")
            try:
                token = server.key.encode("ascii")
                staged = ticket.with_suffix(".tmp")
                staged.write_bytes(cipher.encrypt(token))
                staged.replace(ticket)
                print(
                    f"E.C.O.-NEXO · {origin}\nMantén la terminal abierta mientras trabajas.",
                    flush=True,
                )
                if not webbrowser.open(f"{origin}/#{server.key}"):
                    print(
                        "Abre el lanzador desde una sesión de escritorio con navegador."
                    )
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                ticket.unlink(missing_ok=True)
                server.broker.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--pick"]:
        print(json.dumps(pick_folder()))
    else:
        main()
