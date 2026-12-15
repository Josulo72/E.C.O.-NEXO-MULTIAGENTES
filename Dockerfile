FROM debian:bookworm-slim AS regression-kernel
RUN apt-get update && apt-get install -y --no-install-recommends linux-image-cloud-amd64 \
    && cp -L /boot/vmlinuz-* /kernel && chmod 0644 /kernel

# Independent guest filesystem built before the application and its provider CLIs.
FROM node:24-bookworm-slim AS regression-guest
RUN apt-get update && apt-get install -y --no-install-recommends python3-pytest busybox-static util-linux cpio gzip
COPY regression-init /init
RUN set -eu; chmod 0755 /init; cd /; \
    mkdir -p dev proc sys project tmp; \
    find init bin sbin lib lib64 etc/passwd etc/group etc/ld.so.cache dev proc sys project tmp usr \
      \( -path 'usr/share/doc' -o -path 'usr/share/man' -o -path 'usr/share/locale' -o -path 'usr/include' \) -prune \
      -o \( -path dev -o -path proc -o -path sys -o -path tmp \) -prune -print0 -o -print0 >/entries; \
    printf 'etc\0' >/list; cat /entries >>/list; \
    cpio --quiet --null -o -H newc </list >/guest.cpio; gzip -1c /guest.cpio >/root.cpio.gz

FROM node:24-bookworm-slim

ARG CODEX_VERSION=0.172.0
ARG CLAUDE_VERSION=2.1.333

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git python3 python3-cryptography ripgrep cpio qemu-system-x86 seabios \
    && rm -rf /var/lib/apt/lists/* \
    && npm install --global --no-audit --no-fund --cache /tmp/contrapunto-npm \
        "@openai/codex@${CODEX_VERSION}" "@anthropic-ai/claude-code@${CLAUDE_VERSION}" \
    && rm -rf /tmp/contrapunto-npm \
    && install -d -o node -g node -m 0700 /home/node/.contrapunto \
    && install -d -o node -g node -m 0755 /projects

WORKDIR /opt/contrapunto
COPY --from=regression-kernel /kernel /opt/regression-vm/kernel
COPY --from=regression-guest /root.cpio.gz /opt/regression-vm/root.cpio.gz
COPY regression_vm.py regression-init ./
COPY eco_limits.py app.py broker.py cli_process.py provider_api.py team_flow.py team_project.py team_checks.py team_journal.py settings_store.py LICENSE ./
COPY web/ ./web/
COPY ["desktop.py", "windows_bundle.py", "windows_credentials.py", "Abrir E.C.O.-NEXO.cmd", "./"]
RUN chmod 0644 eco_limits.py app.py broker.py cli_process.py provider_api.py team_flow.py team_project.py team_checks.py team_journal.py settings_store.py LICENSE \
    && chmod -R a+rX web \
    && chmod 0755 web

ENV ECONEXO2_CHECK_BACKEND=qemu \
    CONTRAPUNTO_BIND=0.0.0.0 \
    CONTRAPUNTO_PORT=8127 \
    CONTRAPUNTO_DATA=/home/node/.contrapunto \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY motor.sha256 ./
RUN sed -i 's/\r$//' *.py regression-init && sha256sum --check motor.sha256
USER node
WORKDIR /projects
EXPOSE 8127
STOPSIGNAL SIGINT
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python3", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8127/healthz', timeout=2).close()"]
CMD ["python3", "/opt/contrapunto/app.py"]
