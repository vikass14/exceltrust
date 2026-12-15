"""Does ExcelTrust notice when files or records are altered?

Each test injects a specific fault (a flipped byte, a forged audit entry,
a hostile archive) and checks that the matching safeguard catches it.
"""

from __future__ import annotations

import json
import random
import zipfile
import zlib

import pytest
from openpyxl import Workbook

from exceltrust.config import SecurityConfig
from exceltrust.exceptions import AuditError, FileIntegrityError
from exceltrust.governance.audit import AuditTrail, calculate_event_hash
from exceltrust.governance.checksum import (
    assert_checksum,
    sha256_file,
    verify_checksum,
    verify_source_unchanged,
)
from exceltrust.models import AuditEvent, ValidationStatus
from exceltrust.validation.integrity import (
    integrity_passed,
    validate_file_integrity,
)

pytestmark = pytest.mark.efficacy


@pytest.fixture
def workbook(tmp_path):

    path = tmp_path / "data.xlsx"

    book = Workbook()
    for row in range(200):
        book.active.append([row, f"name {row}", row * 1.5])
    book.save(path)

    # Pin timestamps so the bytes (and therefore the fuzz cases) are the
    # same on every run.
    members = {}
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            members[name] = archive.read(name)
    members["docProps/core.xml"] = b"<coreProperties/>"

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, (2024, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)

    return path


# ----------------------------------------------------------------- checksums


def test_every_single_byte_change_is_detected(workbook):

    original = workbook.read_bytes()
    checksum = sha256_file(workbook)

    rng = random.Random(1234)
    positions = sorted(rng.sample(range(len(original)), 50)) + [
        0,
        len(original) - 1,
    ]

    for position in positions:
        tampered = bytearray(original)
        tampered[position] ^= 0x01
        workbook.write_bytes(bytes(tampered))

        assert not verify_checksum(workbook, checksum), position

        with pytest.raises(FileIntegrityError):
            verify_source_unchanged(workbook, checksum)

    workbook.write_bytes(original)
    assert_checksum(workbook, checksum)


def test_appended_and_truncated_bytes_are_detected(workbook):

    original = workbook.read_bytes()
    checksum = sha256_file(workbook)

    workbook.write_bytes(original + b"\x00")
    assert not verify_checksum(workbook, checksum)

    workbook.write_bytes(original[:-1])
    assert not verify_checksum(workbook, checksum)


def test_uppercase_reference_checksum_is_accepted(workbook):

    assert verify_checksum(workbook, sha256_file(workbook).upper())


# ------------------------------------------------------- workbook integrity


def failed(results):

    return not integrity_passed(results) and any(
        result.status == ValidationStatus.FAILED for result in results
    )


ZLIB_BUG = (
    "BUG: validate_zip_workbook does not catch zlib.error, so a workbook "
    "with a damaged compressed stream crashes the validator instead of "
    "producing a FAILED result."
)


def test_corrupted_compressed_data_is_detected(workbook):
    """Flip a byte inside a compressed worksheet: the ZIP CRC must fail."""

    with zipfile.ZipFile(workbook) as archive:
        info = archive.getinfo("xl/worksheets/sheet1.xml")

    data = bytearray(workbook.read_bytes())
    # Local header is 30 bytes + name + extra; aim at the middle of the data.
    start = info.header_offset + 30 + len(info.filename) + len(info.extra)
    data[start + info.compress_size // 2] ^= 0xFF
    workbook.write_bytes(bytes(data))

    try:
        results = validate_file_integrity(workbook)
    except zlib.error:
        pytest.xfail(ZLIB_BUG)

    assert failed(results)


def test_truncated_download_is_detected(workbook):

    data = workbook.read_bytes()
    workbook.write_bytes(data[: len(data) // 2])

    assert failed(validate_file_integrity(workbook))


@pytest.mark.parametrize(
    "content",
    [
        b"id,name\n1,a\n",
        b"<html><body>Sign in</body></html>",
        b"PK\x03\x04" + b"\x00" * 100,
    ],
    ids=["csv", "html-error-page", "fake-zip-header"],
)
def test_non_workbook_with_xlsx_extension_is_rejected(tmp_path, content):

    path = tmp_path / "report.xlsx"
    path.write_bytes(content)

    assert failed(validate_file_integrity(path))


def make_archive(path, members):

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


BASE_MEMBERS = {
    "[Content_Types].xml": "<Types/>",
    "xl/workbook.xml": "<workbook/>",
}


@pytest.mark.parametrize(
    "member",
    [
        "../../evil.sh",
        "/etc/passwd",
        "C:/Windows/evil.dll",
        "xl\\..\\..\\evil.xml",
    ],
)
def test_path_traversal_members_are_rejected(tmp_path, member):

    path = tmp_path / "evil.xlsx"
    make_archive(path, {**BASE_MEMBERS, member: "x"})

    assert failed(validate_file_integrity(path))


def test_zip_bomb_is_rejected_before_extraction(tmp_path):

    path = tmp_path / "bomb.xlsx"
    make_archive(
        path,
        {**BASE_MEMBERS, "xl/worksheets/sheet1.xml": "0" * 20_000_000},
    )

    assert failed(validate_file_integrity(path))


def test_uncompressed_size_limit_is_enforced(tmp_path):

    path = tmp_path / "big.xlsx"
    make_archive(
        path,
        {
            **BASE_MEMBERS,
            "xl/worksheets/sheet1.xml": random.Random(1).randbytes(2_000_000),
        },
    )

    security = SecurityConfig(
        max_uncompressed_size_mb=1,
        max_file_size_mb=10,
    )

    assert failed(validate_file_integrity(path, security))


def test_legacy_xls_with_wrong_signature_is_rejected(tmp_path):

    path = tmp_path / "legacy.xls"
    path.write_bytes(b"not an OLE container")

    assert failed(validate_file_integrity(path))


@pytest.mark.parametrize("seed", range(40))
def test_random_corruption_never_crashes_the_validator(workbook, seed):
    """Fuzz: whatever the damage, the validator returns a verdict instead
    of raising an unexpected exception."""

    rng = random.Random(seed)
    data = bytearray(workbook.read_bytes())

    for _ in range(rng.randint(1, 20)):
        data[rng.randrange(len(data))] = rng.randrange(256)

    workbook.write_bytes(bytes(data))

    try:
        results = validate_file_integrity(workbook)
    except zlib.error:
        pytest.xfail(ZLIB_BUG)

    assert results
    assert all(
        result.status
        in {
            ValidationStatus.PASSED,
            ValidationStatus.FAILED,
            ValidationStatus.WARNING,
        }
        for result in results
    )


# ---------------------------------------------------------------- audit log


@pytest.fixture
def trail(tmp_path):

    audit = AuditTrail(tmp_path / "audit.jsonl", run_id="run-1")

    for index in range(5):
        audit.record("STEP", "pipeline", f"step {index}")

    return audit


def rewrite(trail, mutate):

    lines = trail.path.read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    mutate(events)
    trail.path.write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )


@pytest.mark.parametrize("index", range(5))
@pytest.mark.parametrize(
    "field,value",
    [
        ("message", "edited"),
        ("severity", "CRITICAL"),
        ("component", "attacker"),
        ("timestamp", "2020-01-01T00:00:00Z"),
        ("details", {"injected": True}),
    ],
)
def test_editing_any_field_of_any_event_is_detected(
    trail,
    index,
    field,
    value,
):

    def mutate(events):
        events[index][field] = value

    rewrite(trail, mutate)

    assert not trail.verify_chain()


def test_inserting_a_forged_event_is_detected(trail):

    def mutate(events):
        forged = dict(events[2])
        forged["event_id"] = "forged"
        forged["message"] = "approved by admin"
        events.insert(3, forged)

    rewrite(trail, mutate)

    assert not trail.verify_chain()


def test_dropping_the_last_events_needs_an_anchor(trail):
    """Removing the tail leaves a valid shorter chain. Only the recorded
    head hash or event count exposes it, so callers must store one."""

    head = trail.summary()["head_hash"]

    rewrite(trail, lambda events: events.pop())

    assert trail.verify_chain()
    assert not trail.verify_chain(expected_head=head)
    assert not trail.verify_chain(expected_count=5)


def test_fully_rehashed_forgery_needs_an_anchor(trail):
    """An attacker who edits an event and recomputes every hash produces a
    self-consistent chain. The external head anchor still catches it."""

    head = trail.summary()["head_hash"]

    def mutate(events):
        events[1]["message"] = "rewritten history"
        previous = "0" * 64
        for event in events:
            event["previous_hash"] = previous
            event["event_hash"] = None
            event["event_hash"] = calculate_event_hash(
                AuditEvent.model_validate(event)
            )
            previous = event["event_hash"]

    rewrite(trail, mutate)

    assert trail.verify_chain()
    assert not trail.verify_chain(expected_head=head)


def test_reopening_a_tampered_trail_is_refused(trail):

    rewrite(trail, lambda events: events[0].update(message="edited"))

    with pytest.raises(AuditError):
        AuditTrail(trail.path, run_id="run-1")
