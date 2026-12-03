# Isolated code runner

Candidate and reference code is executed only inside this container. The API
process never compiles or runs submitted code on the host.

## Build

Run from the repository root (the build context must include `backend/`):

```bash
docker build -f sandbox/Dockerfile -t hirelens-runner:latest .
```

The image contains Python, Node.js, a JDK, GCC and G++. The container runs as
uid/gid 65534, with a read-only root filesystem and a writable `/tmp` tmpfs.

## Enable

```dotenv
CODE_EXECUTION_MODE=sandbox
SANDBOX_DOCKER_COMMAND=docker
SANDBOX_IMAGE=hirelens-runner:latest
```

On the Windows development workstation, Docker is reachable through WSL:

```dotenv
SANDBOX_DOCKER_COMMAND=wsl -d UbuntuTest -e docker
```

Every other `CODE_EXECUTION_MODE` value, including the default `disabled`, and
the legacy `auto` / `local_unsafe` values, refuses to execute code. There is no
host fallback.

## Runtime limits

Each request starts an ephemeral container (`--rm`) with:

- no network (`--network none`)
- read-only root filesystem, no repository or `.env` mount
- non-root user, all capabilities dropped, `no-new-privileges`
- memory, CPU, PID, file-size, wall-clock and output limits

The payload is written to the container's stdin and exactly one JSON result is
read from stdout. A missing Docker daemon or image is reported as
`runner_unavailable`, not as a candidate failure.
