from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import backend.services.applications as applications
import backend.services.storage as storage
from backend.services.storage import delete_resume_if_present


class FakeBucket:
    def __init__(self, exists=False, fail_remove=False):
        self._exists = exists
        self.fail_remove = fail_remove
        self.removed = []

    def exists(self, path):
        return self._exists

    def remove(self, paths):
        if self.fail_remove:
            raise RuntimeError("storage unavailable")
        self.removed.extend(paths)


class FakeStorageClient:
    def __init__(self, bucket):
        self._bucket = bucket

    def from_(self, bucket_name):
        assert bucket_name == "resumes"
        return self._bucket


class FakeSupabase:
    def __init__(self, bucket):
        self.storage = FakeStorageClient(bucket)
        self.table_instance = FakeTable()

    def table(self, name):
        assert name == "applications"
        return self.table_instance


class FakeTable:
    def __init__(self):
        self.filters = {}
        self.deleted = False

    def delete(self):
        return self

    def eq(self, field, value):
        self.filters[field] = value
        return self

    def execute(self):
        self.deleted = True
        return SimpleNamespace(data=[{"id": self.filters.get("id")}])


def _patch_settings(monkeypatch):
    monkeypatch.setattr(
        storage,
        "get_settings",
        lambda: SimpleNamespace(resume_bucket="resumes"),
    )


def test_delete_resume_if_present_skips_missing_object(monkeypatch):
    bucket = FakeBucket(exists=False)
    _patch_settings(monkeypatch)
    monkeypatch.setattr(storage, "get_supabase", lambda: FakeSupabase(bucket))

    assert delete_resume_if_present("candidate/app/resume.pdf") is False
    assert bucket.removed == []


def test_delete_resume_if_present_removes_existing_object(monkeypatch):
    bucket = FakeBucket(exists=True)
    _patch_settings(monkeypatch)
    monkeypatch.setattr(storage, "get_supabase", lambda: FakeSupabase(bucket))

    assert delete_resume_if_present("candidate/app/resume.pdf") is True
    assert bucket.removed == ["candidate/app/resume.pdf"]


def test_delete_resume_if_present_raises_when_storage_fails(monkeypatch):
    bucket = FakeBucket(exists=True, fail_remove=True)
    _patch_settings(monkeypatch)
    monkeypatch.setattr(storage, "get_supabase", lambda: FakeSupabase(bucket))

    with pytest.raises(HTTPException) as exc:
        delete_resume_if_present("candidate/app/resume.pdf")

    assert exc.value.status_code == 502


def _patch_application_dependencies(monkeypatch, client, resume_removed=False):
    monkeypatch.setattr(
        applications,
        "fetch_application",
        lambda application_id: {"id": application_id, "candidate_id": "candidate-1"},
    )
    monkeypatch.setattr(
        applications,
        "_fetch_resume",
        lambda application_id: {"storage_path": "candidate-1/app/resume.pdf"},
    )
    monkeypatch.setattr(
        applications,
        "delete_resume_if_present",
        lambda storage_path: resume_removed,
    )
    monkeypatch.setattr(applications, "get_supabase", lambda: client)


def test_candidate_can_delete_own_application(monkeypatch):
    client = FakeSupabase(FakeBucket())
    _patch_application_dependencies(monkeypatch, client, resume_removed=True)

    result = applications.delete_application(
        "application-1",
        {"user_id": "candidate-1"},
    )

    assert result == {
        "id": "application-1",
        "deleted": True,
        "resume_removed": True,
    }
    assert client.table_instance.deleted is True


def test_candidate_cannot_delete_someone_elses_application(monkeypatch):
    client = FakeSupabase(FakeBucket())
    _patch_application_dependencies(monkeypatch, client)

    with pytest.raises(HTTPException) as exc:
        applications.delete_application(
            "application-1",
            {"user_id": "candidate-2"},
        )

    assert exc.value.status_code == 403
    assert client.table_instance.deleted is False


def test_admin_can_delete_any_application(monkeypatch):
    client = FakeSupabase(FakeBucket())
    _patch_application_dependencies(monkeypatch, client)

    result = applications.delete_application(
        "application-1",
        {"user_id": "admin-1", "role": "admin"},
        allow_any=True,
    )

    assert result["deleted"] is True
    assert client.table_instance.deleted is True


def test_storage_failure_after_database_delete_is_best_effort(monkeypatch):
    client = FakeSupabase(FakeBucket())
    _patch_application_dependencies(monkeypatch, client)
    monkeypatch.setattr(
        applications,
        "delete_resume_if_present",
        lambda storage_path: (_ for _ in ()).throw(HTTPException(502, "storage failed")),
    )

    result = applications.delete_application(
        "application-1",
        {"user_id": "candidate-1"},
    )

    assert result == {
        "id": "application-1",
        "deleted": True,
        "resume_removed": False,
    }
    assert client.table_instance.deleted is True
