from functools import lru_cache

from supabase import Client, create_client
from supabase.client import ClientOptions

from backend.core.config import get_settings


@lru_cache
def get_supabase() -> Client:
    settings = get_settings()
    options = ClientOptions(
        postgrest_client_timeout=settings.supabase_postgrest_timeout_seconds,
        storage_client_timeout=settings.supabase_storage_timeout_seconds,
    )
    return create_client(
        settings.supabase_url,
        settings.supabase_service_role_key,
        options=options,
    )
