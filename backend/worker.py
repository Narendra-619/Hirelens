"""Standalone entry point for the Round 3 evaluation worker.

Run with::

    python -m backend.worker

The API process also starts an embedded worker by default
(``ROUND3_EMBEDDED_WORKER=true``). Deploy the API and worker as separate
long-lived services when you want evaluation capacity isolated from HTTP
traffic; both read the same durable Supabase-backed queue.
"""

from __future__ import annotations

import logging

from backend.core.logging import configure_logging
from backend.services.round3_worker import run_worker_forever


def main() -> None:
    configure_logging()
    logging.getLogger("proctoring.worker").info("Starting standalone Round 3 worker")
    run_worker_forever()


if __name__ == "__main__":
    main()
