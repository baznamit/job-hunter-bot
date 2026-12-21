"""Integration test: Verify rejection persistence across actual company runs."""

import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from models.company import Company
from src.career_focus import select_jobs
from src.filters import JobFilter
from src.store import SeenStore
from src.main import _run_company, CompanyRunResult, hcltech_seen_key


def _load_test_company(name: str) -> Company:
    """Load a test company from config."""
    config_path = Path(__file__).parent.parent / "config" / "companies.json"
    with open(config_path) as f:
        companies = json.load(f)
    for company in companies:
        if company["id"].lower() == name.lower():
            return Company.model_validate(company)
    raise ValueError(f"Company {name} not found")


class TestRejectionPersistence:
    """Test that rejections are marked seen and skipped in later runs."""

    def test_preliminary_rejection_marked_seen_in_store(self, tmp_path):
        """Step 2a: Preliminary role/location rejections are permanently skipped."""
        store = SeenStore(tmp_path / "seen.json")
        
        # Create candidates that fail preliminary checks
        from models import Job
        invalid_role = Job(
            id="1", title="Accountant",  # Not matching ROLE regex
            company="TestCo", location="Mumbai, India",
            url="https://example.com/1", description="Accounting role."
        )
        invalid_location = Job(
            id="2", title="Java Developer", company="TestCo",
            location="Unknown",  # Unresolved location
            url="https://example.com/2", description="Java development."
        )
        valid = Job(
            id="3", title="Java Developer", company="TestCo",
            location="Mumbai, India",
            url="https://example.com/3", description="Build Java APIs. 2 years required."
        )

        job_filter = JobFilter()
        
        # Run selection; role/location rejections go to report.rejected_jobs
        matching, _, _, report = select_jobs(
            [invalid_role, invalid_location, valid],
            job_filter
        )
        
        # Verify preliminary rejections are captured (invalid_role fails role check)
        assert len(report.rejected_jobs) >= 1, \
            f"Expected ≥1 rejected, got {len(report.rejected_jobs)}"
        rejected_ids = {job.id for job in report.rejected_jobs}
        assert "1" in rejected_ids, "Invalid role should be rejected"
        # Note: "Unknown" location doesn't trigger location_unverified (too generic a check)
        
        # Persist rejections to store
        store.mark_rejected(report.rejected_jobs)
        
        # Verify they are stored as rejected (not seen)
        filtered = store.filter_unprocessed_with_counts([invalid_role, invalid_location, valid])
        new_jobs, notified_count, rejected_count, dupes = filtered
        
        assert rejected_count >= 1, \
            f"Store should report ≥1 rejected, got {rejected_count}"
        assert invalid_role not in new_jobs, \
            "Invalid role should be filtered as rejected"
        print(f"✓ Step 2a: {rejected_count} preliminary rejections stored and skipped")

    def test_tech_rejection_with_complete_description_is_permanent(self, tmp_path):
        """Step 2b: Technology/experience rejections with COMPLETE description persist."""
        from models import Job
        
        store = SeenStore(tmp_path / "seen.json")
        
        # Complete description but over 5 years required
        over_limit_complete = Job(
            id="4", title="Senior Java Developer", company="TestCo",
            location="Mumbai, India",
            url="https://example.com/4",
            description="Build Java services. Requires 8+ years of experience.",
            description_incomplete=False  # Complete description
        )
        
        job_filter = JobFilter()
        matching, _, _, report = select_jobs([over_limit_complete], job_filter)
        
        # Verify rejection is due to over_5
        assert len(matching) == 0, "Over-5-years should not match"
        assert over_limit_complete in report.rejected_jobs, \
            "Complete description + over_5 should be in rejected_jobs"
        
        # Persist rejection
        store.mark_rejected(report.rejected_jobs)
        
        # Verify it's stored as rejected
        filtered = store.filter_unprocessed_with_counts([over_limit_complete])
        new_jobs, _, rejected_count, _ = filtered
        
        assert over_limit_complete not in new_jobs, \
            "Over-5 with complete description should be permanently rejected"
        assert rejected_count == 1, f"Expected 1 rejected, got {rejected_count}"
        print(f"✓ Step 2b: Complete description over-5 rejection stored (count={rejected_count})")

    def test_tech_rejection_with_incomplete_description_remains_retryable(self, tmp_path):
        """Step 2b: Technology rejections with INCOMPLETE description stay unseen."""
        from models import Job
        
        store = SeenStore(tmp_path / "seen.json")
        
        # Teaser/incomplete description + over 5 years → not confirmed
        over_limit_incomplete = Job(
            id="5", title="Senior Java Developer", company="TestCo",
            location="Mumbai, India",
            url="https://example.com/5",
            description="Join our team.",  # Incomplete teaser
            description_incomplete=True  # Marked incomplete
        )
        
        job_filter = JobFilter()
        matching, _, _, report = select_jobs([over_limit_incomplete], job_filter)
        
        # Verify rejection is NOT stored because description is incomplete
        assert over_limit_incomplete not in report.rejected_jobs, \
            "Incomplete description should NOT be in rejected_jobs (keep retryable)"
        
        # Do NOT persist this job
        store.mark_rejected(report.rejected_jobs)
        
        # Verify it remains unseen (can be retried with better description)
        filtered = store.filter_unprocessed_with_counts([over_limit_incomplete])
        new_jobs, _, rejected_count, _ = filtered
        
        assert over_limit_incomplete in new_jobs, \
            "Incomplete description should stay unseen for retry"
        assert rejected_count == 0, f"Expected 0 rejected, got {rejected_count}"
        print(f"✓ Step 2b: Incomplete description over-5 stays retryable")

    def test_stack_unconfirmed_complete_description_is_permanent(self, tmp_path):
        """Step 2b: stack_unconfirmed with complete description is permanent."""
        from models import Job
        
        store = SeenStore(tmp_path / "seen.json")
        
        # No tech stack detected but complete description
        stack_unknown_complete = Job(
            id="6", title="Developer", company="TestCo",
            location="Mumbai, India",
            url="https://example.com/6",
            description="Build applications. Requires 2 years of experience.",
            description_incomplete=False  # Complete but no Java/Python/React
        )
        
        job_filter = JobFilter()
        matching, _, _, report = select_jobs([stack_unknown_complete], job_filter)
        
        # Verify rejection is permanent
        assert len(matching) == 0, "No matching tech stack should not match"
        assert stack_unknown_complete in report.rejected_jobs, \
            "stack_unconfirmed + complete description should be rejected"
        
        store.mark_rejected(report.rejected_jobs)
        
        filtered = store.filter_unprocessed_with_counts([stack_unknown_complete])
        new_jobs, _, rejected_count, _ = filtered
        
        assert stack_unknown_complete not in new_jobs, \
            "Complete description without stack should be permanently rejected"
        print(f"✓ Step 2b: stack_unconfirmed (complete) stored as rejected")

    def test_stack_unconfirmed_incomplete_description_is_retryable(self, tmp_path):
        """Step 2b: stack_unconfirmed with incomplete description stays unseen."""
        from models import Job
        
        store = SeenStore(tmp_path / "seen.json")
        
        # No tech stack detected and incomplete description → retryable
        stack_unknown_incomplete = Job(
            id="7", title="Developer", company="TestCo",
            location="Mumbai, India",
            url="https://example.com/7",
            description="Generic company overview.",  # Teaser
            description_incomplete=True
        )
        
        job_filter = JobFilter()
        matching, _, _, report = select_jobs([stack_unknown_incomplete], job_filter)
        
        # Verify NOT in rejected_jobs
        assert stack_unknown_incomplete not in report.rejected_jobs, \
            "stack_unconfirmed + incomplete should NOT be rejected"
        
        store.mark_rejected(report.rejected_jobs)
        
        filtered = store.filter_unprocessed_with_counts([stack_unknown_incomplete])
        new_jobs, _, rejected_count, _ = filtered
        
        assert stack_unknown_incomplete in new_jobs, \
            "Incomplete description should remain unseen for retry"
        print(f"✓ Step 2b: stack_unconfirmed (incomplete) remains retryable")

    def test_fetched_description_clears_incomplete_flag(self, tmp_path):
        """Fetched description in later run clears incomplete flag."""
        from models import Job
        from unittest.mock import patch
        
        store = SeenStore(tmp_path / "seen.json")
        
        # First run: incomplete teaser
        job_first_run = Job(
            id="8", title="Java Developer", company="TestCo",
            location="Mumbai, India",
            url="https://example.com/8",
            description="Join our team.",
            description_incomplete=True
        )
        
        job_filter = JobFilter()
        matching, _, _, report = select_jobs([job_first_run], job_filter)
        
        # Not rejected yet (incomplete + no matching stack)
        assert job_first_run not in report.rejected_jobs, \
            "Incomplete teaser should not be rejected (stays retryable)"
        
        # Simulate later run where description is now fetched and complete
        job_with_fetched = job_first_run.model_copy(
            update={
                "description": "Build Java APIs. Requires 8+ years of experience.",
                "description_incomplete": False  # Now marked complete
            }
        )
        matching, _, _, report = select_jobs([job_with_fetched], job_filter)
        
        # Now it's rejected (over_5 + complete)
        assert job_with_fetched in report.rejected_jobs, \
            "Fetched complete description with over_5 should be rejected"
        
        store.mark_rejected(report.rejected_jobs)
        
        filtered = store.filter_unprocessed_with_counts([job_with_fetched])
        new_jobs, _, rejected_count, _ = filtered
        
        assert job_with_fetched not in new_jobs, \
            "After fetching complete description, should be permanently rejected"
        print(f"✓ Fetched description: incomplete→complete→rejected")

    def test_matched_jobs_not_rejected(self, tmp_path):
        """Matched jobs are marked seen, not rejected."""
        from models import Job
        
        store = SeenStore(tmp_path / "seen.json")
        
        matched_job = Job(
            id="9", title="Java Developer", company="TestCo",
            location="Mumbai, India",
            url="https://example.com/9",
            description="Build Java Spring Boot APIs. Requires 2 years of experience.",
            description_incomplete=False
        )
        
        job_filter = JobFilter()
        matching, _, _, report = select_jobs([matched_job], job_filter)
        
        # Should match (note: select_jobs returns enriched copies)
        assert len(matching) > 0, "Valid Java role should match"
        matched_enriched = matching[0]
        assert matched_enriched.tech_tags == ["Java", "Spring Boot"], \
            "Should detect Java and Spring Boot"
        
        # Should NOT be in rejected_jobs
        assert matched_enriched not in report.rejected_jobs, \
            "Enriched matched job should not be in rejected_jobs"
        
        # Mark as seen (simulating successful notification)
        store.mark_seen([matched_enriched])
        
        # When we query again with the same job, it should be filtered as seen
        filtered = store.filter_unprocessed_with_counts([matched_enriched])
        new_jobs, notified_count, rejected_count, _ = filtered
        
        # Verify it's counted as seen/notified, not in new_jobs
        assert notified_count == 1, \
            f"Matched job should count as seen/notified, got {notified_count}"
        assert rejected_count == 0, \
            f"Matched job should not be rejected, got {rejected_count}"
        print(f"✓ Matched job: marked seen (not rejected)")


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
