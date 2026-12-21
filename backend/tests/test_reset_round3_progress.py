"""Unit tests for backend/reset_round3_progress.py."""

from types import SimpleNamespace

from backend import reset_round3_progress as script


class _Query:
    def __init__(self, client, table):
        self.client = client
        self.table = table
        self.op = "select"
        self.payload = None
        self.filters = {}

    def select(self, *_args, **_kwargs):
        self.op = "select"
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def limit(self, *_args):
        return self

    def order(self, *_args, **_kwargs):
        return self

    def update(self, payload):
        self.op = "update"
        self.payload = payload
        return self

    def insert(self, payload):
        self.op = "insert"
        self.payload = payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        self.client.ops.append((self.table, self.op, self.payload, dict(self.filters)))
        if self.op == "select":
            return SimpleNamespace(data=list(self.client.tables.get(self.table, [])))
        return SimpleNamespace(data=[])


class _FakeStorageBucket:
    def __init__(self):
        self.removed = []

    def list(self, prefix, _opts=None):
        if prefix.endswith("/snapshots"):
            return [{"name": "interval_1.jpg"}]
        return []

    def remove(self, paths):
        self.removed.extend(paths)


class _FakeSupabase:
    def __init__(self):
        self.ops = []
        self.bucket = _FakeStorageBucket()
        self.storage = SimpleNamespace(from_=lambda _name: self.bucket)
        self.tables = {
            "applications": [
                {
                    "id": "app-saroj",
                    "candidate_id": "cand-saroj",
                    "current_stage": "Interview",
                    "current_round_number": 3,
                    "decision_status": "Shortlisted",
                }
            ],
            "application_rounds": [
                {
                    "application_id": "app-saroj",
                    "round_number": 3,
                    "round_status": "In Progress",
                    "score": 74.0,
                    "details": {
                        "reconduct_count": 1,
                        "previous_attempts": [{"answers": {"q1": {}}}],
                        "answers": {
                            "q0": {"audio_storage_path": "att-1/audio/q0.webm"},
                            "q1_4": {"audio_storage_path": "att-1/audio/q1_4.webm"},
                        },
                        "served_questions": [{"id": "q0"}],
                        "proctoring_evidence_incomplete": True,
                        "round_status": "Passed",
                        "evaluation_status": "completed",
                        "evaluated_at": "2026-12-21T18:25:51Z",
                        "review_reasons": ["low_audio_quality"],
                        "needs_human_review": True,
                        "custom_unrelated_flag": "keep-me",
                    },
                }
            ],
            "hr_attempts": [
                {"id": "att-1", "status": "in_progress", "started_at": "2026-12-04T18:10:00Z"}
            ],
            "hr_answers": [{"id": "ans-1", "attempt_id": "att-1", "question_id": "q0", "audio_storage_path": "att-1/audio/q0.webm"}],
            "proctor_events": [{"id": "evt-1", "attempt_id": "att-1"}],
            "media": [{"id": "med-1", "attempt_id": "att-1", "storage_path": "att-1/snapshots/s1.jpg"}],
        }

    def table(self, name):
        return _Query(self, name)


def test_dry_run_makes_zero_mutations(monkeypatch):
    client = _FakeSupabase()
    deleted = []
    monkeypatch.setattr(script, "delete_media_file", lambda p: deleted.append(p) or True)

    summary = script.reset_round3_progress("app-saroj", apply=False, supabase=client)

    assert summary["applied"] is False
    assert summary["hr_attempts_count"] == 1
    assert summary["details_answer_keys"] == ["q0", "q1_4"]
    assert all(op == "select" for _t, op, _p, _f in client.ops)
    assert deleted == []


def test_apply_clears_round3_rows_details_and_media(monkeypatch):
    client = _FakeSupabase()
    deleted = []
    monkeypatch.setattr(script, "delete_media_file", lambda p: deleted.append(p) or True)

    summary = script.reset_round3_progress("app-saroj", apply=True, supabase=client)

    assert summary["applied"] is True
    round_updates = [
        payload
        for table, op, payload, _f in client.ops
        if table == "application_rounds" and op == "update"
    ]
    assert len(round_updates) == 1
    assert round_updates[0]["round_status"] == "Pending"
    assert round_updates[0]["score"] is None
    assert round_updates[0]["details"] == {"custom_unrelated_flag": "keep-me"}

    deletes = [(t, f) for t, op, _p, f in client.ops if op == "delete"]
    assert ("hr_answers", {"attempt_id": "att-1"}) in deletes
    assert ("proctor_events", {"attempt_id": "att-1"}) in deletes
    assert ("media", {"attempt_id": "att-1"}) in deletes
    assert ("hr_attempts", {"application_id": "app-saroj"}) in deletes

    assert set(deleted) == {
        "att-1/audio/q0.webm",
        "att-1/audio/q1_4.webm",
        "att-1/snapshots/s1.jpg",
    }
    assert summary["deleted_snapshot_files"] == 2
