"""One-time helper to create a Vercel Sandbox snapshot with Python, Node, C, C++, and Java.

Usage (requires vercel-sandbox installed and VERCEL_TOKEN / VERCEL_TEAM_ID / VERCEL_PROJECT_ID set):

    python sandbox/create_vercel_snapshot.py

Copy the printed snapshot ID into Render env var:

    VERCEL_SANDBOX_SNAPSHOT_ID=snap_...
"""

from __future__ import annotations

import os
from datetime import timedelta

from vercel.api import session as vercel_session
from vercel.sandbox import sync as vercel_sandbox


def main() -> None:
    print(
        "Auth check:",
        "VERCEL_TOKEN set=" + str(bool(os.environ.get("VERCEL_TOKEN"))),
        "VERCEL_TEAM_ID=" + os.environ.get("VERCEL_TEAM_ID", "<unset>"),
        "VERCEL_PROJECT_ID=" + os.environ.get("VERCEL_PROJECT_ID", "<unset>"),
    )
    print("Creating temporary Vercel Sandbox to install gcc, g++, and Java...")
    with vercel_session():
        box = vercel_sandbox.create_sandbox(
            execution_time_limit=timedelta(minutes=5),
            destroy=False,
        )
        try:
            install = box.run_command(
                "sh",
                [
                    "-c",
                    "SUDO=''; if [ \"$(id -u)\" -ne 0 ] && command -v sudo >/dev/null 2>&1; then SUDO='sudo'; fi; "
                    "if command -v apt-get >/dev/null 2>&1; then "
                    "  $SUDO apt-get update && "
                    "  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "
                    "  python3 nodejs default-jdk-headless gcc g++ libc6-dev && "
                    "  $SUDO rm -rf /var/lib/apt/lists/*; "
                    "elif command -v dnf >/dev/null 2>&1; then "
                    "  $SUDO dnf install -y python3 nodejs gcc gcc-c++ java-17-amazon-corretto-devel glibc-devel; "
                    "elif command -v yum >/dev/null 2>&1; then "
                    "  $SUDO yum install -y python3 nodejs gcc gcc-c++ java-17-amazon-corretto-devel glibc-devel; "
                    "else echo 'No supported package manager found'; exit 1; fi; "
                    "python3 --version; node --version; gcc --version | head -n 1; "
                    "g++ --version | head -n 1; javac -version",
                ],
                capture_output=True,
                check=False,
            )
            stdout = install.stdout.decode("utf-8", errors="replace") if isinstance(install.stdout, (bytes, bytearray)) else str(install.stdout or "")
            stderr = install.stderr.decode("utf-8", errors="replace") if isinstance(install.stderr, (bytes, bytearray)) else str(install.stderr or "")
            print(stdout)
            if stderr:
                print("STDERR:", stderr)
            if getattr(install, "exit_code", getattr(install, "returncode", 0)) not in (0, None):
                raise SystemExit(1)
            snapshot = box.snapshot(expiration=timedelta(days=30))
            snap_id = getattr(snapshot, "snapshot_id", None) or getattr(snapshot, "id", None) or str(snapshot)
            print("\nSnapshot created successfully!")
            print(f"Set this in Render Environment:\n  VERCEL_SANDBOX_SNAPSHOT_ID={snap_id}")
        finally:
            try:
                box.stop()
            except Exception:
                pass


if __name__ == "__main__":
    main()
