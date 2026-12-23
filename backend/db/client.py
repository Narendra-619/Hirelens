from functools import lru_cache

import httpx
from supabase import Client, create_client
from supabase.client import ClientOptions

from backend.core.config import get_settings


@lru_cache
def get_supabase() -> Client:
    settings = get_settings()
    # Disable HTTP/2 on the shared synchronous client to avoid Windows
    # concurrent-socket ReadError ([WinError 10035]) under parallel FastAPI
    # requests (proctoring uploads, background worker, and candidate submit).
    http_client = httpx.Client(
        http2=False,
        timeout=settings.supabase_postgrest_timeout_seconds,
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
    )
    options = ClientOptions(
        postgrest_client_timeout=settings.supabase_postgrest_timeout_seconds,
        storage_client_timeout=settings.supabase_storage_timeout_seconds,
        httpx_client=http_client,
    )
    return create_client(
        settings.supabase_url,
        settings.supabase_service_role_key,
        options=options,
    )
