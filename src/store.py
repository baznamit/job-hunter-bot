"""
src.store
---------
Persistent "seen jobs" store backed by data/seen.json.

Keyed by Job URL (unique across all companies and ATS providers). Delivered
jobs and conclusively rejected jobs are stored separately.

The file is committed back to the repo after each run (see the scheduled
workflow) so state survives across stateless GitHub Actions runs.
"""

import json
import os
from pathlib import Path
import tempfile

from models import Job
from src.hcltech_urls import hcltech_seen_key


class SeenStore:

    def __init__(self, path: Path) -> None:
        self._path = path
        data = self._load()
        self._seen: set[str] = set(data.get("seen", []))
        self._rejected: set[str] = set(data.get("rejected", []))
        self._seen_keys = {
            hcltech_seen_key(url)
            for url in self._seen
        }
        self._rejected_keys = {
            hcltech_seen_key(url)
            for url in self._rejected
        }

    # ── Public API ────────────────────────────────────────────────────────────

    def filter_new(self, jobs: list[Job]) -> list[Job]:
        """Return unnotified jobs once each, preserving input order."""
        new_jobs, _, _ = self.filter_new_with_counts(jobs)
        return new_jobs

    def filter_new_with_counts(
        self,
        jobs: list[Job],
    ) -> tuple[list[Job], int, int]:
        """Return unnotified unique jobs and skip counts without mutation.

        Counts are (already notified, duplicate records). Jobs are marked
        notified only by ``mark_seen`` after successful delivery.
        """
        result, notified, _, duplicates = self._filter_with_counts(jobs)
        return result, notified, duplicates

    def filter_unprocessed_with_counts(
        self, jobs: list[Job],
    ) -> tuple[list[Job], int, int, int]:
        """Skip both delivered and conclusively rejected jobs."""
        return self._filter_with_counts(jobs, include_rejected=True)

    def _filter_with_counts(
        self, jobs: list[Job], *, include_rejected: bool = False,
    ) -> tuple[list[Job], int, int, int]:
        result = []
        notified_keys = set(self._seen_keys)
        rejected_keys = self._rejected_keys if include_rejected else set()
        encountered: set[str] = set()
        already_notified = 0
        already_rejected = 0
        duplicates = 0

        for job in jobs:
            key = self._key(job)
            if key in encountered:
                duplicates += 1
                continue
            encountered.add(key)
            if key in notified_keys:
                already_notified += 1
                continue
            if key in rejected_keys:
                already_rejected += 1
                continue
            result.append(job)

        return result, already_notified, already_rejected, duplicates

    def contains_url(self, url: str) -> bool:
        """Return whether the canonical URL is already in seen history."""
        key = hcltech_seen_key(url)
        return key in self._seen_keys

    def contains_processed_url(self, url: str) -> bool:
        key = hcltech_seen_key(url)
        return key in self._seen_keys or key in self._rejected_keys

    def mark_seen(self, jobs: list[Job]) -> None:
        """Record jobs as seen and persist to disk immediately."""
        updated = set(self._seen)
        existing_keys = set(self._seen_keys)
        for job in jobs:
            key = self._key(job)
            if key in existing_keys:
                continue
            updated.add(key)
            existing_keys.add(key)
        self._persist(updated)
        self._seen = updated
        self._seen_keys = existing_keys

    def mark_rejected(self, jobs: list[Job]) -> None:
        """Persist confirmed rejections without recording them as delivered."""
        updated = set(self._rejected)
        existing_keys = set(self._rejected_keys)
        for job in jobs:
            key = self._key(job)
            if key in existing_keys or key in self._seen_keys:
                continue
            updated.add(key)
            existing_keys.add(key)
        if updated == self._rejected:
            return
        self._persist(rejected=updated)
        self._rejected = updated
        self._rejected_keys = existing_keys

    @property
    def count(self) -> int:
        return len(self._seen)

    # ── Internals ─────────────────────────────────────────────────────────────

    def _is_new(self, job: Job) -> bool:
        return self._key(job) not in self._seen

    @staticmethod
    def _key(job: Job) -> str:
        return hcltech_seen_key(job.url)

    def _load(self) -> dict:
        if not self._path.exists():
            return {}
        return json.loads(self._path.read_text(encoding="utf-8"))

    def _persist(
        self, seen: set[str] | None = None, rejected: set[str] | None = None,
    ) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = {"seen": sorted(self._seen if seen is None else seen)}
        rejected_urls = self._rejected if rejected is None else rejected
        if rejected_urls:
            data["rejected"] = sorted(rejected_urls)
        payload = json.dumps(
            data,
            indent=2,
        ) + "\n"
        temporary_path = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._path.parent,
                prefix=f".{self._path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(payload)
                temporary.flush()
                os.fsync(temporary.fileno())

            os.replace(temporary_path, self._path)
            temporary_path = None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass
