"""
src.store
---------
Persistent "seen jobs" store backed by data/seen.json.

Keyed by Job URL (unique across all companies and ATS providers). On every
bot run, only jobs NOT in the store are notified; then all notified jobs are
marked seen so they are never re-sent.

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
        self._seen: set[str] = self._load()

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
        result = []
        notified_keys = {
            hcltech_seen_key(url)
            for url in self._seen
        }
        candidates = set(notified_keys)
        encountered: set[str] = set()
        already_notified = 0
        duplicates = 0

        for job in jobs:
            key = self._key(job)
            if key in candidates:
                if key in encountered:
                    duplicates += 1
                elif key in notified_keys:
                    already_notified += 1
                else:
                    duplicates += 1
                encountered.add(key)
                continue
            candidates.add(key)
            encountered.add(key)
            result.append(job)

        return result, already_notified, duplicates

    def contains_url(self, url: str) -> bool:
        """Return whether the canonical URL is already in seen history."""
        key = hcltech_seen_key(url)
        return any(
            hcltech_seen_key(seen) == key
            for seen in self._seen
        )

    def mark_seen(self, jobs: list[Job]) -> None:
        """Record jobs as seen and persist to disk immediately."""
        updated = set(self._seen)
        existing_keys = {
            hcltech_seen_key(url)
            for url in updated
        }
        for job in jobs:
            key = self._key(job)
            if key in existing_keys:
                continue
            updated.add(key)
            existing_keys.add(key)
        self._persist(updated)
        self._seen = updated

    @property
    def count(self) -> int:
        return len(self._seen)

    # ── Internals ─────────────────────────────────────────────────────────────

    def _is_new(self, job: Job) -> bool:
        return self._key(job) not in self._seen

    @staticmethod
    def _key(job: Job) -> str:
        return hcltech_seen_key(job.url)

    def _load(self) -> set[str]:
        if not self._path.exists():
            return set()
        data = json.loads(self._path.read_text(encoding="utf-8"))
        return set(data.get("seen", []))

    def _persist(self, seen: set[str] | None = None) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"seen": sorted(self._seen if seen is None else seen)},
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
