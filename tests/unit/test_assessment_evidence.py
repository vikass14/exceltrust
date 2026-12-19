"""Private evidence, explicit review, checksum pins and expiry boundaries."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from exceltrust.exceptions import PipelineError
from exceltrust.orchestration.assessment_evidence import (
    AssessmentEvidence, PublicationApproval, approve_evidence, checked_approval,
    load_approval, load_evidence, write_record, _canonical,
)


class TestAssessmentEvidence(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
        self.clock = patch("exceltrust.orchestration.assessment_evidence._now", return_value=self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.payload = {
            "assessment_run_id": "1" * 32, "assessed_at": self.now.isoformat(),
            "source_type": "local", "configuration_hash": "2" * 64, "plan_hash": "3" * 64,
            "source_set_hash": "4" * 64, "destination_binding_hash": "5" * 64,
            "staging_hash": "6" * 64, "validated_files": 2,
            "worksheets": [{"worksheet_id": "orders", "rows": 4, "columns": 6,
                            "rule_gate": "accepted", "rule_check_count": 1, "artifact_count": 7}],
        }

    def evidence(self):
        return AssessmentEvidence.model_validate(self.payload)

    def approve(self, **kwargs):
        evidence = self.evidence()
        return approve_evidence(evidence, expected_sha256=evidence.fingerprint(), **kwargs)

    def test_private_roundtrip_and_reference(self):
        evidence = self.evidence()
        path = self.root / "evidence.json"
        digest = write_record(evidence, path)
        self.assertEqual(load_evidence(path, digest), evidence)
        approval = self.approve(confirm=True)
        approval_path = self.root / "approval.json"
        approval_digest = write_record(approval, approval_path)
        self.assertEqual(load_approval(approval_path, approval_digest), approval)
        self.assertEqual(approval.reference()["approval_sha256"], approval_digest)
        self.assertEqual(approval.reference()["assessment_sha256"], digest)
        self.assertEqual(checked_approval(approval, "2" * 64, "3" * 64, "local"), approval)

    def test_confirmation_and_wrong_digest(self):
        with self.assertRaises(PipelineError):
            self.approve(confirm=False)
        with self.assertRaises(PipelineError):
            approve_evidence(self.evidence(), expected_sha256="0" * 64, confirm=True)

    def test_warning_requires_explicit_review(self):
        self.payload["worksheets"][0]["rule_gate"] = "review_required"
        with self.assertRaises(PipelineError):
            self.approve(confirm=True)
        self.assertTrue(self.approve(confirm=True, accept_rule_warnings=True).rule_warnings_accepted)

    def test_expiry_and_lifetime_cap(self):
        approval = self.approve(confirm=True, validity_hours=2)
        with patch("exceltrust.orchestration.assessment_evidence._now", return_value=self.now + timedelta(hours=2)):
            with self.assertRaises(PipelineError):
                approval.require_current("2" * 64, "3" * 64)
        with patch("exceltrust.orchestration.assessment_evidence._now", return_value=self.now + timedelta(hours=23)):
            later = self.approve(confirm=True, validity_hours=24)
            self.assertEqual(later.expires_at, (self.now + timedelta(hours=24)).isoformat())
        with patch("exceltrust.orchestration.assessment_evidence._now", return_value=self.now + timedelta(hours=24)):
            with self.assertRaises(PipelineError):
                self.approve(confirm=True)

    def test_future_record_and_invalid_lifetime(self):
        self.payload["assessed_at"] = (self.now + timedelta(seconds=1)).isoformat()
        with self.assertRaises(PipelineError):
            self.approve(confirm=True)
        for hours in (0, 25, True, 1.5):
            with self.subTest(hours=hours), self.assertRaises(PipelineError):
                self.approve(confirm=True, validity_hours=hours)

    def test_configuration_plan_and_provider_mismatch(self):
        approval = self.approve(confirm=True)
        for config, plan, provider in (("0"*64, "3"*64, "local"), ("2"*64, "0"*64, "local"),
                                       ("2"*64, "3"*64, "onedrive")):
            with self.subTest(provider=provider), self.assertRaises(PipelineError):
                checked_approval(approval, config, plan, provider)

    def test_tampered_approval_refused_even_if_rehashed_without_nested_evidence_update(self):
        approval = self.approve(confirm=True)
        payload = approval.model_dump(mode="json")
        payload["evidence"]["source_set_hash"] = "a"*64
        with self.assertRaises(ValueError):
            PublicationApproval.model_validate(payload)

    def test_no_overwrite_and_tampered_bytes(self):
        record = self.evidence()
        path = self.root / "evidence.json"
        digest = write_record(record, path)
        with self.assertRaises(PipelineError):
            write_record(record, path)
        payload = path.read_bytes()
        path.write_bytes(payload + b" ")
        with self.assertRaises(PipelineError):
            load_evidence(path, digest)

    def test_noncanonical_and_unknown_fields_refused(self):
        from hashlib import sha256
        path = self.root / "evidence.json"
        for raw in (json.dumps(self.evidence().model_dump(mode="json")).encode(),
                    _canonical({**self.evidence().model_dump(mode="json"), "unexpected": True})):
            path.write_bytes(raw)
            path.chmod(0o600)
            with self.assertRaises(PipelineError):
                load_evidence(path, sha256(raw).hexdigest())

    @skipUnless(os.name == "posix", "POSIX permissions and link checks")
    def test_links_and_insecure_permissions_refused(self):
        evidence = self.evidence()
        path = self.root / "record.json"
        digest = write_record(evidence, path)
        link = self.root / "link.json"
        link.symlink_to(path)
        with self.assertRaises(PipelineError):
            load_evidence(link, digest)
        link.unlink()
        os.link(path, link)
        with self.assertRaises(PipelineError):
            load_evidence(path, digest)
        link.unlink()
        path.chmod(0o644)
        with self.assertRaises(PipelineError):
            load_evidence(path, digest)
        path.chmod(0o600)
        self.root.chmod(0o755)
        with self.assertRaises(PipelineError):
            load_evidence(path, digest)
        self.root.chmod(0o700)
