"""Run one approved command in a disposable, emulated Linux machine."""

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tarfile
import threading
import time
from pathlib import Path

IMAGE = Path("/opt/regression-vm")
SLOT = threading.BoundedSemaphore(1)


def pack_dependencies(archive, root, stop, prefix):
    total = count = 0
    # Anchor every open to the enumerated directory; never follow a project link.
    try:
        initial = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        for directory, dirs, names, fd in os.fwalk(".", dir_fd=initial):
            for name in dirs[:] + names:
                if stop.is_set():
                    raise InterruptedError("Prueba detenida.")
                if (
                    (name.startswith(".") and name != ".bin")
                    or name.lower()
                    in (
                        "auth.json",
                        "credentials.json",
                        "secrets.json",
                        "secrets.yaml",
                        "id_rsa",
                        "id_ed25519",
                    )
                    or name.lower().endswith((".key", ".pem", ".pfx", ".p12"))
                ):
                    if name in dirs:
                        dirs.remove(name)
                    continue
                count += 1
                source = Path(directory) / name
                entry = tarfile.TarInfo((Path(prefix) / source).as_posix())
                meta = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if count > 32000:
                    raise ValueError("Demasiadas entradas de dependencias.")
                if stat.S_ISLNK(meta.st_mode):
                    link = os.readlink(name, dir_fd=fd)
                    relative = os.path.normpath(os.path.join(source.parent, link))
                    if (
                        os.path.isabs(link)
                        or relative == ".."
                        or relative.startswith("../")
                    ):
                        raise ValueError("Enlace de dependencia fuera del árbol.")
                    entry.type, entry.linkname = tarfile.SYMTYPE, link
                    archive.addfile(entry)
                elif stat.S_ISDIR(meta.st_mode):
                    entry.type, entry.mode = tarfile.DIRTYPE, 0o755
                    archive.addfile(entry)
                elif stat.S_ISREG(meta.st_mode):
                    with os.fdopen(
                        os.open(
                            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
                        ),
                        "rb",
                    ) as f:
                        actual = os.fstat(f.fileno())
                        if not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
                            raise ValueError("Dependencia no admitida.")
                        entry.size = actual.st_size
                        total += entry.size
                        if total > 128 * 1024 * 1024:
                            raise ValueError(
                                "Dependencias demasiado grandes para el ejecutor."
                            )
                        entry.mode = 0o755 if actual.st_mode & 0o111 else 0o644
                        archive.addfile(entry, f)
                else:
                    raise ValueError("Archivo especial en las dependencias.")
    finally:
        os.close(initial)


def execute(exe, snapshot, root, argv, suite, stop):
    while not SLOT.acquire(timeout=0.2):
        if stop.is_set():
            raise InterruptedError("Prueba detenida.")
    try:
        if stop.is_set():
            raise InterruptedError("Prueba detenida.")
        work = snapshot.parent
        with tarfile.open(work / "payload.tar", "w") as archive:
            archive.add(snapshot, arcname=".", recursive=True)
            if suite.startswith("npm-"):
                pack_dependencies(archive, root / "node_modules", stop, "node_modules")
            elif Path("/opt/econexo2-test-deps").is_dir():
                pack_dependencies(
                    archive, Path("/opt/econexo2-test-deps"), stop, "python-deps"
                )
        (work / "command.json").write_text(json.dumps(argv), encoding="ascii")
        with (work / "initrd").open("wb") as out, (IMAGE / "root.cpio.gz").open(
            "rb"
        ) as base:
            shutil.copyfileobj(base, out)
            out.write(bytes((-out.tell()) % 4))
            # cpio writes through the descriptor, bypassing Python's buffer.
            out.flush()
            subprocess.run(
                ["/usr/bin/cpio", "--quiet", "-o", "-H", "newc", "--owner=0:0"],
                cwd=work,
                input=b"payload.tar\ncommand.json\n",
                stdout=out,
                check=True,
            )
        args = [
            exe,
            "-no-user-config",
            "-nodefaults",
            "-display",
            "none",
            "-monitor",
            "none",
            "-machine",
            "pc,accel=tcg",
            "-cpu",
            "max",
            "-m",
            "768",
            "-smp",
            "1",
            "-nic",
            "none",
            "-no-reboot",
            "-kernel",
            str(IMAGE / "kernel"),
            "-initrd",
            str(work / "initrd"),
            "-append",
            "console=ttyS0 quiet loglevel=0 rdinit=/init panic=1",
            "-serial",
            "stdio",
            "-serial",
            "file:" + str(work / "status"),
        ]
        with (work / "log").open("w+b") as output:
            proc = subprocess.Popen(
                args,
                cwd=work,
                env={"PATH": "/usr/bin:/bin", "HOME": str(work)},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                deadline = time.monotonic() + 240
                while proc.poll() is None:
                    if stop.wait(0.15):
                        raise InterruptedError("Prueba detenida.")
                    if time.monotonic() > deadline:
                        raise ValueError("Tiempo de prueba agotado.")
                    if os.fstat(output.fileno()).st_size > 1_000_000:
                        raise ValueError("Salida de prueba excesiva.")
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.wait()
            output.seek(max(0, output.tell() - 64000))
            log = output.read(64000).decode("utf8", "replace").replace("\r", "")
        status = work / "status"
        data = (
            status.read_bytes().strip()
            if status.exists() and status.stat().st_size < 32
            else b""
        )
        if proc.returncode or not re.fullmatch(rb"exit=(?:0|[1-9]\d{0,2})", data):
            raise RuntimeError(
                "La máquina de pruebas no confirmó su ejecución. " + log[-600:]
            )
        return int(data[5:]), log
    finally:
        SLOT.release()
