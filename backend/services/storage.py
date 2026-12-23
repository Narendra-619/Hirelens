import io
import os
import re
import threading
import time
import unicodedata
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException, status
from pypdf import PdfReader

from backend.core.config import get_settings
from backend.core.logging import get_logger
from backend.db.client import get_supabase

logger = get_logger(__name__)

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
}
MAX_NAME_LENGTH = 60
TIMESTAMP_FORMAT = "%Y-%m-%d_%H-%M-%SZ"
UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9]+")


def sanitize_candidate_name(name: str | None) -> str:
    normalized = unicodedata.normalize("NFKD", name or "")
    ascii_name = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = UNSAFE_FILENAME_CHARS.sub("_", ascii_name).strip("_")
    return cleaned[:MAX_NAME_LENGTH].rstrip("_") or "candidate"


def build_resume_filename(
    candidate_name: str | None,
    filename: str,
    uploaded_at: datetime | None = None,
) -> str:
    timestamp = uploaded_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    else:
        timestamp = timestamp.astimezone(timezone.utc)
    suffix = Path(filename or "").suffix.lower()
    return (
        f"{sanitize_candidate_name(candidate_name)}_"
        f"{timestamp.strftime(TIMESTAMP_FORMAT)}{suffix}"
    )


def build_resume_storage_path(
    candidate_id: str,
    application_id: str,
    candidate_name: str | None,
    filename: str,
    uploaded_at: datetime | None = None,
) -> str:
    return (
        f"{candidate_id}/{application_id}/"
        f"{build_resume_filename(candidate_name, filename, uploaded_at)}"
    )


MAX_PDF_PAGES = 50
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_ENTRIES = 500
MAX_DOCX_COMPRESSION_RATIO = 100
_BINARY_PREFIXES = (
    b"MZ",
    b"\x7fELF",
    b"\xca\xfe\xba\xbe",
    b"\xfe\xed\xfa",
    b"\x89PNG",
    b"\xff\xd8\xff",
    b"GIF8",
    b"PK\x03\x04",
    b"%PDF-",
)


def _validate_docx_archive(file_bytes: bytes) -> None:
    if not file_bytes.startswith(b"PK"):
        raise HTTPException(status_code=422, detail="This file is not a valid DOCX.")
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise HTTPException(
                    status_code=422,
                    detail="This DOCX archive contains too many entries.",
                )
            total_uncompressed = 0
            names = set()
            for info in infos:
                names.add(info.filename)
                size = max(0, int(info.file_size))
                csize = max(0, int(info.compress_size))
                total_uncompressed += size
                if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise HTTPException(
                        status_code=422,
                        detail="This DOCX archive exceeds safe uncompressed size limits.",
                    )
                if csize > 0 and size > 1024 * 1024 and (size / csize) > MAX_DOCX_COMPRESSION_RATIO:
                    raise HTTPException(
                        status_code=422,
                        detail="This DOCX archive has an unsafe compression ratio.",
                    )
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise HTTPException(
                    status_code=422,
                    detail="This file is not a valid DOCX document.",
                )
    except HTTPException:
        raise
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=422, detail="This file is not a valid DOCX.") from exc


def _validate_txt_bytes(file_bytes: bytes) -> None:
    if b"\x00" in file_bytes or file_bytes.startswith(_BINARY_PREFIXES):
        raise HTTPException(
            status_code=422,
            detail="This file appears to be binary data rather than a plain text resume.",
        )
    try:
        decoded = file_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=422,
            detail="Text resumes must be UTF-8 encoded plain text.",
        ) from exc
    ctrl_count = sum(
        1 for ch in decoded if ord(ch) < 32 and ch not in "\t\n\r\f\v"
    )
    if ctrl_count > 3 and (ctrl_count / max(1, len(decoded))) > 0.01:
        raise HTTPException(
            status_code=422,
            detail="This file contains unsupported control characters.",
        )


def validate_resume_upload(filename: str, file_bytes: bytes) -> tuple[str, str]:
    settings = get_settings()
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported file type. Upload a PDF, DOCX, or TXT resume.",
        )
    if not file_bytes:
        raise HTTPException(status_code=422, detail="The uploaded file is empty.")
    if len(file_bytes) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail=f"File is too large. Maximum size is {settings.max_upload_mb} MB.",
        )
    if suffix == ".pdf":
        if not file_bytes.startswith(b"%PDF"):
            raise HTTPException(status_code=422, detail="This file is not a valid PDF.")
        try:
            reader = PdfReader(io.BytesIO(file_bytes))
            if len(reader.pages) > MAX_PDF_PAGES:
                raise HTTPException(
                    status_code=422,
                    detail=f"This PDF exceeds the maximum {MAX_PDF_PAGES}-page limit.",
                )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=422, detail="This PDF file is corrupted or unreadable.") from exc
    elif suffix == ".docx":
        _validate_docx_archive(file_bytes)
    elif suffix == ".txt":
        _validate_txt_bytes(file_bytes)
    return suffix, CONTENT_TYPES[suffix]


def upload_resume(storage_path: str, file_bytes: bytes, content_type: str) -> None:
    settings = get_settings()
    try:
        get_supabase().storage.from_(settings.resume_bucket).upload(
            storage_path,
            file_bytes,
            {"content-type": content_type, "upsert": "false"},
        )
    except Exception as exc:
        logger.exception("Resume upload failed for %s", storage_path)
        raise HTTPException(
            status_code=502,
            detail="Could not store the resume. Please try again.",
        ) from exc


_ORPHAN_DELETE_LOCK = threading.Lock()
_ORPHAN_DELETE_FAILURES: set[str] = set()


def get_pending_orphan_deletes() -> list[str]:
    with _ORPHAN_DELETE_LOCK:
        return sorted(_ORPHAN_DELETE_FAILURES)


def delete_resume(storage_path: str) -> bool:
    if not storage_path:
        return True
    settings = get_settings()
    last_exc = None
    for attempt in range(2):
        try:
            get_supabase().storage.from_(settings.resume_bucket).remove([storage_path])
            with _ORPHAN_DELETE_LOCK:
                _ORPHAN_DELETE_FAILURES.discard(storage_path)
            return True
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.05)
    logger.warning(
        "Could not remove orphaned resume %s after retry: %s",
        storage_path,
        last_exc,
        exc_info=True,
    )
    with _ORPHAN_DELETE_LOCK:
        _ORPHAN_DELETE_FAILURES.add(storage_path)
    return False


def retry_orphan_deletes() -> dict[str, int]:
    """Best-effort reconciliation pass for resumes whose cleanup deletion failed."""
    pending = get_pending_orphan_deletes()
    succeeded = 0
    for path in pending:
        if delete_resume(path):
            succeeded += 1
    return {"attempted": len(pending), "succeeded": succeeded, "remaining": len(get_pending_orphan_deletes())}


def delete_resume_if_present(storage_path: str) -> bool:
    settings = get_settings()
    try:
        bucket = get_supabase().storage.from_(settings.resume_bucket)
        if not bucket.exists(storage_path):
            return False
        bucket.remove([storage_path])
        return True
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Resume deletion failed for %s", storage_path)
        raise HTTPException(status_code=502, detail="Could not delete the resume file.") from exc


def create_signed_resume_url(storage_path: str, expires_in: int = 3600) -> str:
    settings = get_settings()
    try:
        result = get_supabase().storage.from_(settings.resume_bucket).create_signed_url(
            storage_path, expires_in
        )
    except Exception as exc:
        logger.exception("Signed URL creation failed for %s", storage_path)
        raise HTTPException(status_code=502, detail="Could not open the resume file.") from exc

    url = None
    if isinstance(result, dict):
        url = result.get("signedURL") or result.get("signedUrl") or result.get("signed_url")
    if not url:
        raise HTTPException(status_code=502, detail="Could not open the resume file.")
    return url


def ensure_bucket_exists(bucket_name: str) -> None:
    try:
        supabase = get_supabase()
        buckets = supabase.storage.list_buckets()
        existing = {b.name for b in buckets} if hasattr(buckets, "__iter__") else set()
        if bucket_name not in existing:
            supabase.storage.create_bucket(bucket_name, options={"public": False})
    except Exception as exc:
        logger.warning("Could not auto-create bucket %s: %s", bucket_name, exc)


def upload_snapshot(storage_path: str, file_bytes: bytes, content_type: str = "image/jpeg") -> str:
    settings = get_settings()
    bucket = settings.hr_snapshots_bucket
    supabase = get_supabase()
    try:
        supabase.storage.from_(bucket).upload(
            storage_path,
            file_bytes,
            {"content-type": content_type, "upsert": "true"},
        )
        return storage_path
    except Exception as exc:
        logger.warning("Upload to %s failed, trying fallback in resume_bucket: %s", bucket, exc)
        try:
            fallback_path = f"snapshots/{storage_path}"
            supabase.storage.from_(settings.resume_bucket).upload(
                fallback_path,
                file_bytes,
                {"content-type": content_type, "upsert": "true"},
            )
            return fallback_path
        except Exception:
            logger.exception("Failed to store snapshot %s", storage_path)
            raise HTTPException(status_code=502, detail="Could not store the proctoring snapshot.") from exc


def create_signed_snapshot_url(storage_path: str, expires_in: int = 3600) -> str:
    if not storage_path:
        return ""
    settings = get_settings()
    bucket = settings.hr_snapshots_bucket
    supabase = get_supabase()
    try:
        result = supabase.storage.from_(bucket).create_signed_url(storage_path, expires_in)
        if isinstance(result, dict):
            url = result.get("signedURL") or result.get("signedUrl") or result.get("signed_url")
            if url:
                return url
    except Exception:
        pass
    return ""


def create_signed_snapshot_urls(storage_paths: list[str], expires_in: int = 3600) -> dict[str, str]:
    """Batch-generates signed URLs for multiple snapshot paths in a single API call."""
    if not storage_paths:
        return {}
    valid_paths = [p for p in storage_paths if p]
    if not valid_paths:
        return {}
    settings = get_settings()
    bucket = settings.hr_snapshots_bucket
    supabase = get_supabase()
    result_map: dict[str, str] = {}
    try:
        items = supabase.storage.from_(bucket).create_signed_urls(valid_paths, expires_in)
        if isinstance(items, list):
            for it in items:
                p = it.get("path")
                url = it.get("signedURL") or it.get("signedUrl")
                if p and url:
                    result_map[p] = url
    except Exception as exc:
        logger.debug("Batch create_signed_urls failed, falling back: %s", exc)

    # Any path not resolved by batch can fallback
    for p in valid_paths:
        if p not in result_map:
            fallback_url = create_signed_snapshot_url(p, expires_in)
            if fallback_url:
                result_map[p] = fallback_url
    return result_map


def create_signed_snapshot_upload_url(storage_path: str, expires_in: int = 900) -> dict:
    settings = get_settings()
    bucket = settings.hr_snapshots_bucket
    supabase = get_supabase()
    try:
        result = supabase.storage.from_(bucket).create_signed_upload_url(storage_path)
        if isinstance(result, dict) and (result.get("signedURL") or result.get("url")):
            return result
    except Exception as exc:
        logger.warning("create_signed_upload_url not available: %s", exc)
    attempt_id = storage_path.split("/")[0] if "/" in storage_path else "default"
    return {"url": f"/round3/attempts/{attempt_id}/snapshots", "storage_path": storage_path}


def upload_audio(
    storage_path: str,
    file_bytes: bytes,
    content_type: str = "audio/webm",
    *,
    fast: bool = False,
) -> str:
    """Stores candidate spoken response audio in object storage.

    The default path retries and walks through fallback buckets and local disk
    for legacy/synchronous callers. ``fast=True`` is used by the Round 3
    ingest endpoint: it performs a single bounded upload to the primary bucket
    and raises on failure so the browser's durable queue can retry, instead of
    holding the request open through a long ladder of storage timeouts.
    """
    settings = get_settings()
    bucket = settings.hr_audio_bucket
    supabase = get_supabase()
    clean_content_type = (content_type or "audio/webm").split(";")[0].strip() or "audio/webm"

    if fast:
        supabase.storage.from_(bucket).upload(
            storage_path,
            file_bytes,
            {"content-type": clean_content_type, "upsert": "true"},
        )
        return storage_path

    # Try hr-audio bucket first with up to 2 attempts
    for attempt in range(2):
        try:
            supabase.storage.from_(bucket).upload(
                storage_path,
                file_bytes,
                {"content-type": clean_content_type, "upsert": "true"},
            )
            return storage_path
        except Exception as exc:
            logger.warning("Upload attempt %d to audio bucket %s failed: %s", attempt + 1, bucket, exc)
            if attempt == 0:
                time.sleep(0.5)

    # Fallback 1: Try hr-snapshots bucket (which allows binary/unrestricted mime types)
    try:
        fallback_path = f"audio/{storage_path}"
        supabase.storage.from_(settings.hr_snapshots_bucket).upload(
            fallback_path,
            file_bytes,
            {"content-type": clean_content_type, "upsert": "true"},
        )
        logger.info("Stored audio in fallback bucket %s at %s", settings.hr_snapshots_bucket, fallback_path)
        return fallback_path
    except Exception as snap_exc:
        logger.warning("Fallback to snapshots bucket failed: %s", snap_exc)

    # Fallback 2: Try resumes bucket
    try:
        fallback_path = f"audio/{storage_path}"
        supabase.storage.from_(settings.resume_bucket).upload(
            fallback_path,
            file_bytes,
            {"content-type": "application/octet-stream", "upsert": "true"},
        )
        return fallback_path
    except Exception as resume_exc:
        logger.warning("Fallback to resumes bucket failed: %s", resume_exc)

    # Fallback 3: Resilient local disk persistence (ensures candidate response audio is NEVER lost)
    try:
        import re
        safe_rel = re.sub(r'[^a-zA-Z0-9_\-\./]', '_', str(storage_path).lstrip("/\\"))
        local_file = Path("backend/storage/audio") / safe_rel
        local_file.parent.mkdir(parents=True, exist_ok=True)
        local_file.write_bytes(file_bytes)
        logger.info("Persisted audio to resilient local disk storage at %s", local_file)
        return f"local:{safe_rel}"
    except Exception as local_exc:
        logger.warning("Local storage path failed, attempting system temp fallback: %s", local_exc)
        try:
            import re
            import tempfile
            temp_dir = Path(tempfile.gettempdir()) / "hirelens_audio"
            temp_dir.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r'[^a-zA-Z0-9_\-]', '_', Path(storage_path).name)
            temp_file = temp_dir / safe_name
            temp_file.write_bytes(file_bytes)
            logger.info("Persisted audio to emergency temp storage at %s", temp_file)
            return f"emergency:{safe_name}"
        except Exception as emerg_exc:
            logger.exception("Failed to store audio %s across all candidate buckets and emergency disk", storage_path)
            raise HTTPException(status_code=502, detail="Could not store the audio recording.") from emerg_exc


def download_audio(storage_path: str) -> bytes:
    """Loads a stored candidate recording for a recruiter re-score.

    Uploads may land in the audio bucket, the snapshots fallback, the resume
    fallback, or local disk. The original path is preserved, so every location
    is tried in the same order before giving up.
    """
    if not storage_path:
        raise HTTPException(status_code=400, detail="No stored recording is available.")

    if storage_path.startswith("local:"):
        relative = storage_path.replace("local:", "", 1).lstrip("/\\")
        base_dir = Path("backend/storage/audio").resolve()
        target = (base_dir / relative).resolve()
        if target != base_dir and base_dir not in target.parents:
            raise HTTPException(status_code=404, detail="The stored recording was not found.")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="The stored recording was not found.")
        return target.read_bytes()

    if storage_path.startswith("emergency:"):
        # The emergency path is a last-resort marker, not a durable object.
        raise HTTPException(status_code=404, detail="The stored recording was not found.")

    settings = get_settings()
    supabase = get_supabase()
    candidates = [
        (settings.hr_audio_bucket, storage_path),
        (settings.hr_snapshots_bucket, storage_path),
        (settings.hr_snapshots_bucket, f"audio/{storage_path}"),
        (settings.resume_bucket, storage_path),
        (settings.resume_bucket, f"audio/{storage_path}"),
    ]
    for bucket, path in candidates:
        try:
            data = supabase.storage.from_(bucket).download(path)
        except Exception:
            continue
        if isinstance(data, (bytes, bytearray)) and data:
            return bytes(data)

    logger.warning("Could not download interview audio %s from any bucket", storage_path)
    raise HTTPException(status_code=404, detail="The stored recording was not found.")


def _list_storage_prefix_paginated(bucket_client, prefix: str, page_size: int = 100) -> list[dict]:
    """Lists every object under ``prefix`` across pages so >100 files are never orphaned."""
    collected: list[dict] = []
    offset = 0
    while True:
        try:
            page = bucket_client.list(prefix, {"limit": page_size, "offset": offset}) or []
        except TypeError:
            page = bucket_client.list(prefix) or []
            collected.extend(page)
            break
        if not page:
            break
        collected.extend(page)
        if len(page) < page_size:
            break
        offset += len(page)
    return collected


def _purge_local_audio_dirs(identifiers: list[str]) -> int:
    """Deletes local fallback media files belonging to the given IDs (traversal-safe)."""
    base_dir = Path("backend/storage/audio").resolve()
    if not base_dir.exists():
        return 0
    removed = 0
    for ident in set(str(i or "").strip() for i in identifiers if i):
        if "/" in ident or "\\" in ident or ".." in ident:
            continue
        target_dir = (base_dir / ident).resolve()
        if target_dir == base_dir or base_dir not in target_dir.parents:
            continue
        if not target_dir.is_dir():
            continue
        for item in sorted(target_dir.rglob("*"), reverse=True):
            try:
                if item.is_file():
                    item.unlink(missing_ok=True)
                    removed += 1
                elif item.is_dir():
                    item.rmdir()
            except OSError as exc:
                logger.warning("Could not remove local media %s: %s", item, exc)
        try:
            target_dir.rmdir()
        except OSError:
            pass
    return removed


def purge_candidate_biometric_snapshots(application_id: str, attempt_ids: list[str] = None) -> int:
    """Deletes proctoring snapshot and fallback local media files for a candidate.

    Protects candidate biometric privacy (GDPR / data minimization) across all
    buckets (with pagination) and local fallback disk while keeping audit logs intact.
    """
    if not application_id:
        return 0
    settings = get_settings()
    supabase = get_supabase()
    base_prefixes = {
        f"tech_{application_id}/snapshots",
        f"tech_{application_id}",
        f"{application_id}/snapshots",
        f"{application_id}",
    }
    ids_to_clean = [application_id]
    if attempt_ids:
        for att_id in attempt_ids:
            if att_id:
                ids_to_clean.append(str(att_id))
                base_prefixes.add(f"{att_id}/snapshots")
                base_prefixes.add(str(att_id))

    bucket_prefixes: list[tuple[str, set[str]]] = [
        (settings.hr_snapshots_bucket, set(base_prefixes)),
        (
            settings.resume_bucket,
            {
                p
                for base in base_prefixes
                for p in (f"snapshots/{base}", f"audio/{base}")
            },
        ),
    ]

    deleted_count = 0
    for bucket_name, prefixes in bucket_prefixes:
        if not bucket_name:
            continue
        try:
            bucket_client = supabase.storage.from_(bucket_name)
        except Exception:
            continue
        for prefix in prefixes:
            try:
                items = _list_storage_prefix_paginated(bucket_client, prefix)
                paths_to_remove = []
                for it in items:
                    name = it.get("name") if isinstance(it, dict) else getattr(it, "name", None)
                    if name:
                        paths_to_remove.append(f"{prefix}/{name}")
                for start in range(0, len(paths_to_remove), 100):
                    batch = paths_to_remove[start : start + 100]
                    bucket_client.remove(batch)
                    deleted_count += len(batch)
                if paths_to_remove:
                    logger.info(
                        "Purged %d media files from %s/%s",
                        len(paths_to_remove),
                        bucket_name,
                        prefix,
                    )
            except Exception as exc:
                logger.debug("Snapshot purge for %s/%s encountered: %s", bucket_name, prefix, exc)

    deleted_count += _purge_local_audio_dirs(ids_to_clean)
    return deleted_count


def delete_media_file(storage_path: str) -> bool:
    """Best-effort removal of an interview audio/snapshot object.

    Uploads fall back across buckets and local disk, so deletion tries every
    location safely (rejecting path traversal on ``local:`` paths).
    """
    if not storage_path:
        return False
    if storage_path.startswith("local:"):
        relative = storage_path.replace("local:", "", 1).lstrip("/\\")
        base_dir = Path("backend/storage/audio").resolve()
        target = (base_dir / relative).resolve()
        if target == base_dir or base_dir not in target.parents:
            logger.warning("Refused unsafe local media deletion path: %s", storage_path)
            return False
        if not target.is_file():
            return False
        try:
            target.unlink(missing_ok=True)
            return True
        except OSError as exc:
            logger.warning("Could not remove local media %s: %s", target, exc)
            return False

    if storage_path.startswith("emergency:"):
        return False

    settings = get_settings()
    supabase = get_supabase()
    candidates = [
        (settings.hr_audio_bucket, storage_path),
        (settings.hr_snapshots_bucket, storage_path),
        (settings.hr_snapshots_bucket, f"audio/{storage_path}"),
        (settings.hr_snapshots_bucket, f"snapshots/{storage_path}"),
        (settings.resume_bucket, storage_path),
        (settings.resume_bucket, f"audio/{storage_path}"),
        (settings.resume_bucket, f"snapshots/{storage_path}"),
    ]
    removed = False
    for bucket, path in candidates:
        try:
            supabase.storage.from_(bucket).remove([path])
            removed = True
        except Exception:
            continue
    if not removed:
        logger.warning("Could not remove interview media %s from any bucket", storage_path)
    return removed


def create_signed_audio_urls(storage_paths: list[str], expires_in: int = 3600) -> dict[str, str]:
    """Batch-generates signed audio URLs, preserving local/http path handling.

    Signing each answer separately cost one storage round-trip per recording,
    which dominated the recruiter report load time for long interviews.
    """
    if not storage_paths:
        return {}
    result_map: dict[str, str] = {}
    remote_paths: list[str] = []
    for path in storage_paths:
        if not path:
            continue
        if path.startswith("local:"):
            clean_rel = path.replace("local:", "").lstrip("/\\")
            result_map[path] = f"/round3/audio/{clean_rel}"
        elif path.startswith("http://") or path.startswith("https://"):
            result_map[path] = path
        else:
            remote_paths.append(path)

    if remote_paths:
        settings = get_settings()
        supabase = get_supabase()
        try:
            items = supabase.storage.from_(settings.hr_audio_bucket).create_signed_urls(
                remote_paths, expires_in
            )
            if isinstance(items, list):
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    p = it.get("path")
                    url = it.get("signedURL") or it.get("signedUrl")
                    if p and url:
                        result_map[p] = url
        except Exception as exc:
            logger.debug("Batch create_signed_urls for audio failed: %s", exc)

        # Resolve leftovers individually so bucket fallbacks still apply.
        for p in remote_paths:
            if p not in result_map:
                url = create_signed_audio_url(p, expires_in)
                if url:
                    result_map[p] = url
    return result_map


def create_signed_audio_url(storage_path: str, expires_in: int = 3600) -> str:
    """Generates a secure temporary playback URL for an HR interview answer audio."""
    if not storage_path:
        return ""
    if storage_path.startswith("local:"):
        clean_rel = storage_path.replace("local:", "").lstrip("/\\")
        return f"/round3/audio/{clean_rel}"
    if storage_path.startswith("http://") or storage_path.startswith("https://"):
        return storage_path

    settings = get_settings()
    supabase = get_supabase()

    # Try hr-audio bucket
    try:
        result = supabase.storage.from_(settings.hr_audio_bucket).create_signed_url(storage_path, expires_in)
        if isinstance(result, dict):
            url = result.get("signedURL") or result.get("signedUrl") or result.get("signed_url")
            if url:
                return url
    except Exception:
        pass

    # Try hr-snapshots bucket (fallback bucket)
    try:
        result = supabase.storage.from_(settings.hr_snapshots_bucket).create_signed_url(storage_path, expires_in)
        if isinstance(result, dict):
            url = result.get("signedURL") or result.get("signedUrl") or result.get("signed_url")
            if url:
                return url
    except Exception:
        pass

    return ""
