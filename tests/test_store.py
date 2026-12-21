import json
from pathlib import Path

import pytest

from models import Job
from src.store import SeenStore


def _job(url: str, title: str = "Engineer") -> Job:
    return Job(
        id="1",
        title=title,
        company="Acme",
        location="Bangalore",
        url=url,
    )


@pytest.fixture
def store(tmp_path: Path) -> SeenStore:
    return SeenStore(tmp_path / "seen.json")


# ── filter_new ────────────────────────────────────────────────────────────────

def test_all_jobs_new_on_empty_store(store):
    jobs = [_job("https://example.com/jobs/1"), _job("https://example.com/jobs/2")]
    assert store.filter_new(jobs) == jobs


def test_filter_new_excludes_seen_job(store):
    job = _job("https://example.com/jobs/1")
    store.mark_seen([job])
    assert store.filter_new([job]) == []


def test_filter_new_returns_only_unseen(store):
    seen = _job("https://example.com/jobs/1")
    new = _job("https://example.com/jobs/2")
    store.mark_seen([seen])
    result = store.filter_new([seen, new])
    assert result == [new]


def test_filter_new_with_counts_is_read_only_and_counts_duplicates(store, tmp_path):
    seen = _job("https://example.com/jobs/1")
    new = _job("https://example.com/jobs/2")
    store.mark_seen([seen])
    state_before = (tmp_path / "seen.json").read_bytes()

    candidates, already_notified, duplicates = store.filter_new_with_counts(
        [seen, new, new]
    )

    assert candidates == [new]
    assert already_notified == 1
    assert duplicates == 1
    assert (tmp_path / "seen.json").read_bytes() == state_before


def test_filter_new_with_counts_does_not_persist_unnotified_jobs(store):
    job = _job("https://example.com/jobs/1")

    assert store.filter_new_with_counts([job]) == ([job], 0, 0)
    assert store.count == 0


def test_rejections_persist_separately_and_skip_future_processing(tmp_path):
    path = tmp_path / "seen.json"
    notified = _job("https://example.com/jobs/notified")
    rejected = _job("https://example.com/jobs/rejected")
    pending = _job("https://example.com/jobs/pending")
    store = SeenStore(path)
    store.mark_seen([notified])
    store.mark_rejected([rejected])

    fresh = SeenStore(path)
    assert fresh.filter_unprocessed_with_counts(
        [notified, rejected, rejected, pending]
    ) == ([pending], 1, 1, 1)
    assert fresh.contains_processed_url(str(rejected.url))
    assert not fresh.contains_url(str(rejected.url))
    assert fresh.filter_new([rejected]) == [rejected]
    assert json.loads(path.read_text()) == {
        "seen": [str(notified.url)], "rejected": [str(rejected.url)],
    }


def test_rejection_persistence_failure_preserves_state(tmp_path):
    from unittest.mock import patch

    store = SeenStore(tmp_path / "seen.json")
    job = _job("https://example.com/jobs/rejected")
    with patch("src.store.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            store.mark_rejected([job])

    assert not store.contains_processed_url(str(job.url))
    assert not (tmp_path / "seen.json").exists()


# ── mark_seen + persistence ───────────────────────────────────────────────────

def test_mark_seen_persists_to_disk(tmp_path):
    path = tmp_path / "seen.json"
    job = _job("https://example.com/jobs/1")

    store1 = SeenStore(path)
    store1.mark_seen([job])

    # A fresh store loaded from the same file should recognise the job.
    store2 = SeenStore(path)
    assert store2.filter_new([job]) == []


def test_seen_file_is_valid_json(tmp_path):
    path = tmp_path / "seen.json"
    store = SeenStore(path)
    store.mark_seen([_job("https://example.com/jobs/1")])

    data = json.loads(path.read_text())
    assert "seen" in data
    assert isinstance(data["seen"], list)


def test_count_reflects_marked_jobs(store):
    assert store.count == 0
    store.mark_seen([_job("https://example.com/jobs/1"), _job("https://example.com/jobs/2")])
    assert store.count == 2


def test_marking_same_job_twice_does_not_duplicate(store):
    job = _job("https://example.com/jobs/1")
    store.mark_seen([job])
    store.mark_seen([job])
    assert store.count == 1


def test_missing_file_treated_as_empty_store(tmp_path):
    store = SeenStore(tmp_path / "nonexistent.json")
    jobs = [_job("https://example.com/jobs/1")]
    assert store.filter_new(jobs) == jobs


def test_legacy_hcltech_url_suppresses_canonical_url_without_rewrite(tmp_path):
    path = tmp_path / "seen.json"
    legacy = (
        "https://careers.hcltech.com/job/"
        "Senior-Full-Stack-Developer/136528/"
    )
    path.write_text(json.dumps({"seen": [legacy]}, indent=2) + "\n")
    before = path.read_bytes()
    store = SeenStore(path)
    canonical = _job(
        "https://careers.hcltech.com/job/"
        "Senior-Full-Stack-Developer/136528-en_US"
    )

    assert store.filter_new([canonical]) == []
    assert store.contains_url(str(canonical.url))
    assert store.contains_url(legacy)
    store.mark_seen([canonical])
    assert path.read_bytes() == before


def test_legacy_hcltech_double_encoded_slug_matches_canonical_url(tmp_path):
    path = tmp_path / "seen.json"
    legacy = (
        "https://careers.hcltech.com/job/"
        "Developer-Java%252C-Spring/159666/"
    )
    path.write_text(json.dumps({"seen": [legacy]}))
    store = SeenStore(path)
    canonical = _job(
        "https://careers.hcltech.com/job/"
        "Developer-Java%2C-Spring/159666-en_US"
    )

    assert store.filter_new([canonical]) == []


def test_hcltech_url_migration_does_not_merge_different_job_ids(tmp_path):
    path = tmp_path / "seen.json"
    path.write_text(json.dumps({"seen": [
        (
            "https://careers.hcltech.com/job/"
            "Senior-Full-Stack-Developer/136528/"
        )
    ]}))
    store = SeenStore(path)
    different_id = _job(
        "https://careers.hcltech.com/job/"
        "Senior-Full-Stack-Developer/136529-en_US"
    )

    assert store.filter_new([different_id]) == [different_id]
    assert not store.contains_url(str(different_id.url))


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/job/Senior-Full-Stack-Developer/136528/",
        (
            "http://careers.hcltech.com/job/"
            "Senior-Full-Stack-Developer/136528/"
        ),
        (
            "https://careers.hcltech.example/job/"
            "Senior-Full-Stack-Developer/136528/"
        ),
    ],
)
def test_hcltech_url_migration_leaves_unrelated_urls_unchanged(
    tmp_path, url
):
    path = tmp_path / "seen.json"
    path.write_text(json.dumps({"seen": [
        (
            "https://careers.hcltech.com/job/"
            "Senior-Full-Stack-Developer/136528/"
        )
    ]}))
    store = SeenStore(path)
    unrelated = _job(url)

    assert store.filter_new([unrelated]) == [unrelated]
    assert not store.contains_url(url)
