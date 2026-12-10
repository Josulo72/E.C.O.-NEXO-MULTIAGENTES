"""Fixed offline Python suite in an isolated Linux namespace; never run it on the app host directly."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from team_project import paths, target, rel
import stat
import re
import hashlib

SUITES = ("python-unittest", "pytest", "npm-test", "npm-build")


def approved_suites(spec):
    single = spec.get("check")
    if single is not None and (not isinstance(single, str) or single not in SUITES):
        raise ValueError("Prueba no admitida.")
    suites = spec.get("checks", [single] if single else [])
    if (
        not isinstance(suites, list)
        or len(suites) > len(SUITES)
        or any(not isinstance(i, str) or i not in SUITES for i in suites)
    ):
        raise ValueError("Pruebas no admitidas.")
    if len(set(suites)) != len(suites) or (single and single not in suites):
        raise ValueError("Pruebas ambiguas.")
    return suites


def command(suite):
    if suite in ("python-unittest", "pytest"):
        module = "unittest" if suite == "python-unittest" else "pytest"
        launcher = f"import sys,runpy;sys.path[:0]=['/project','/deps'];runpy.run_module('{module}',run_name='__main__',alter_sys=True)"
        return ["/usr/bin/python3", "-I", "-B", "-c", launcher] + (
            ["discover", "-v"]
            if module == "unittest"
            else ["-q", "-p", "no:cacheprovider"]
        )
    if suite in ("npm-test", "npm-build"):
        return [
            "/usr/local/bin/npm",
            "--offline",
            "run",
            "test" if suite == "npm-test" else "build",
        ]
    raise ValueError("Prueba no admitida.")


def run(root, overlay, stop, suite="python-unittest"):
    argv = command(suite)
    vm = os.environ.get("ECONEXO2_CHECK_BACKEND") == "qemu"
    exe = shutil.which("qemu-system-x86_64" if vm else "bwrap")
    if sys.platform != "linux" or not exe:
        raise ValueError("El ejecutor aislado de pruebas no está disponible.")
    with tempfile.TemporaryDirectory(prefix="econexo2-test-") as tmp:
        dest = Path(tmp) / "project"
        dest.mkdir()
        size = 0
        h = hashlib.sha256()
        for name in sorted(set(paths(root)) | set(overlay)):
            rel(name)
            if stop.is_set():
                raise InterruptedError("Encargo detenido.")
            if name in overlay:
                data = overlay[name].encode()
            else:
                src = target(root, name)
                meta = src.stat()
                if (
                    not stat.S_ISREG(meta.st_mode)
                    or meta.st_nlink != 1
                    or meta.st_size > 8_000_000
                ):
                    raise ValueError(
                        "Archivo no admitido en la copia de pruebas: " + name
                    )
                with src.open("rb") as f:
                    data = f.read(8_000_001)
                if len(data) > 8_000_000:
                    raise ValueError("Archivo demasiado grande.")
            size += len(data)
            if size > 64_000_000:
                raise ValueError("Proyecto demasiado grande para el ejecutor aislado.")
            h.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
            p = dest / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            if name not in overlay and meta.st_mode & 0o111:
                p.chmod(0o755)
        if vm:
            from regression_vm import execute

            code, log = execute(exe, dest, root, argv, suite, stop)
            return result(suite, code, log, h, argv)
        args = [
            exe,
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--disable-userns",
            "--cap-drop",
            "ALL",
            "--clearenv",
            "--setenv",
            "PATH",
            "/usr/local/bin:/usr/bin:/bin",
            "--setenv",
            "HOME",
            "/tmp",
            "--setenv",
            "CI",
            "true",
            "--setenv",
            "NODE_OPTIONS",
            "--disable-wasm-trap-handler --max-old-space-size=384",
            "--setenv",
            "npm_config_cache",
            "/tmp/npm-cache",
            "--setenv",
            "npm_config_audit",
            "false",
            "--setenv",
            "npm_config_fund",
            "false",
            "--setenv",
            "npm_config_offline",
            "true",
            "--ro-bind",
            "/usr",
            "/usr",
        ]
        for n in ("/bin", "/lib", "/lib64"):
            if os.path.isdir(n):
                args += ["--ro-bind", os.path.realpath(n), n]
        args += [
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--size",
            "67108864",
            "--tmpfs",
            "/tmp",
            "--ro-bind",
            str(dest),
            "/input",
            "--size",
            "536870912",
            "--tmpfs",
            "/project",
        ]
        deps = root / "node_modules"
        if suite.startswith("npm-") and deps.exists():
            if deps.resolve() != deps or not deps.is_dir():
                raise ValueError("Dependencias JS fuera del proyecto.")
            args += ["--ro-bind", str(deps), "/deps-js"]
        if (
            suite in ("python-unittest", "pytest")
            and Path("/opt/econexo2-test-deps").is_dir()
        ):
            args += ["--ro-bind", "/opt/econexo2-test-deps", "/deps"]
        # The script is fixed. Build products and caches stay in namespace tmpfs.
        args += [
            "--chdir",
            "/project",
            "/bin/sh",
            "-ec",
            'cp -R /input/. /project/; if test -d /deps-js; then mkdir /project/node_modules; cp -R /deps-js/. /project/node_modules/; fi; exec "$@"',
            "runner",
            *argv,
        ]
        # Apply child limits in a fresh interpreter, without preexec_fn in the threaded broker.
        wrapper = (
            "import os,resource as r,sys;"
            "limits=[(r.RLIMIT_CPU,60),(r.RLIMIT_AS,6442450944),(r.RLIMIT_FSIZE,67108864),"
            "(r.RLIMIT_NPROC,64),(r.RLIMIT_NOFILE,80),(r.RLIMIT_CORE,0)];"
            "[(r.setrlimit(k,(min(n,r.getrlimit(k)[0]) if r.getrlimit(k)[0]>=0 else n,)*2)) for k,n in limits];"
            "os.execv(sys.argv[1],sys.argv[1:])"
        )
        with tempfile.TemporaryFile() as output:
            proc = subprocess.Popen(
                [sys.executable, "-I", "-c", wrapper, *args],
                stdout=output,
                stderr=subprocess.STDOUT,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                start_new_session=True,
            )
            until = time.monotonic() + 90
            try:
                while proc.poll() is None:
                    if stop.wait(0.15):
                        raise InterruptedError("Prueba detenida.")
                    if os.fstat(output.fileno()).st_size > 1_000_000:
                        raise ValueError("La salida de pruebas excede el límite.")
                    if time.monotonic() > until:
                        raise ValueError("La prueba superó el límite de tiempo.")
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.wait()
            output.seek(max(0, os.fstat(output.fileno()).st_size - 64000))
            log = output.read(64000).decode("utf-8", "replace")
        if proc.returncode and log.lstrip().startswith("bwrap:"):
            raise RuntimeError("No se pudo iniciar el aislamiento Linux. " + log[:500])
        return result(suite, proc.returncode, log, h, argv)


def result(suite, code, log, h, argv):
    passed = code == 0
    if suite == "python-unittest":
        m = re.search(r"^Ran (\d+) tests? in ", log, re.M)
        passed = passed and bool(m and int(m[1]) > 0)
    return dict(
        check=suite,
        passed=passed,
        exit_code=code,
        output=log[-5000:],
        source_sha256=h.hexdigest(),
        command=argv,
    )
