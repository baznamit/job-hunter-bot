"""Persist scheduling metadata for description lookups across scheduled runs."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

_RETRY_SECONDS = 3600
_REFRESH_SECONDS = 24 * 3600
_RETENTION_SECONDS = 30 * 24 * 3600


def _key(url: str) -> str:
    return sha256(url.encode()).hexdigest()


class DetailQueue:
    def __init__(self, path: Path):
        self.path = path
        self.now = int(time())
        self.companies = json.loads(path.read_text()) if path.exists() else {}

    def company(self, company_id: str) -> "CompanyDetailQueue":
        return CompanyDetailQueue(self.companies.setdefault(company_id, {}), self.now)

    def save(self) -> None:
        retained = {
            company: {
                key: record
                for key, record in records.items()
                if record["observed"] >= self.now - _RETENTION_SECONDS
            }
            for company, records in self.companies.items()
        }
        retained = {company: records for company, records in retained.items() if records}
        if not retained and not self.path.exists():
            return
        with NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as stream:
            temp = Path(stream.name)
            json.dump(retained, stream, sort_keys=True, indent=2)
            stream.write("\n")
        try:
            temp.replace(self.path)
        finally:
            temp.unlink(missing_ok=True)


class CompanyDetailQueue:
    def __init__(self, records: dict, now: int):
        self.records = records
        self.now = now

    def select(self, urls: list[str], limit: int) -> set[str]:
        due = []
        for url in dict.fromkeys(urls):
            record = self.records.setdefault(_key(url), {"due": self.now, "failures": 0})
            record["observed"] = self.now
            if record["due"] <= self.now:
                due.append((record["due"], url))
        due.sort(key=lambda item: item[0])
        return {url for _, url in due[:limit]}

    def cooling_down(self, url: str) -> bool:
        return self.records[_key(url)]["due"] > self.now

    def recent_over_limit(self, url: str) -> bool:
        record = self.records.get(_key(url), {})
        return record.get("over_limit_until", 0) > self.now

    def record(
        self, url: str, *, fetched: bool, over_limit: bool, matched: bool,
        retry_after: float = 0,
    ) -> None:
        record = self.records[_key(url)]
        failures = 0 if fetched else record["failures"] + 1
        if fetched:
            # A match can still be pending delivery, so revisit it next hour.
            delay = _RETRY_SECONDS if matched else _REFRESH_SECONDS
        else:
            delay = _RETRY_SECONDS * 2 ** min(3, failures - 1)
        record.update(due=self.now + max(delay, retry_after), failures=failures)
        if fetched:
            record["over_limit_until"] = self.now + _REFRESH_SECONDS if over_limit else 0
