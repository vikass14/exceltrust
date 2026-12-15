import os
import shutil

import pytest

from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.publication import (
    AtomicPublisher,
    PublicationError,
)


@pytest.fixture
def source_file(tmp_path):
    source = tmp_path / "source.xlsx"
    source.write_bytes(b"ExcelTrust synthetic publication test")
    return source


def test_successful_publication(tmp_path, source_file):
    destination = tmp_path / "output.xlsx"
    checksum = sha256_file(source_file)

    result = AtomicPublisher().publish(
        source=source_file,
        destination=destination,
        expected_checksum=checksum,
    )

    assert destination.exists()
    assert result.destination == destination
    assert result.sha256 == checksum
    assert result.size_bytes == source_file.stat().st_size


def test_source_is_preserved(tmp_path, source_file):
    checksum = sha256_file(source_file)

    AtomicPublisher().publish(
        source=source_file,
        destination=tmp_path / "output.xlsx",
        expected_checksum=checksum,
    )

    assert source_file.exists()
    assert sha256_file(source_file) == checksum


def test_destination_checksum(tmp_path, source_file):
    destination = tmp_path / "output.xlsx"
    checksum = sha256_file(source_file)

    AtomicPublisher().publish(
        source=source_file,
        destination=destination,
        expected_checksum=checksum,
    )

    assert sha256_file(destination) == checksum


def test_existing_destination_not_overwritten(tmp_path, source_file):
    destination = tmp_path / "output.xlsx"
    destination.write_bytes(b"existing protected content")

    original_checksum = sha256_file(destination)

    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=source_file,
            destination=destination,
            expected_checksum=sha256_file(source_file),
        )

    assert sha256_file(destination) == original_checksum


def test_invalid_checksum(tmp_path, source_file):
    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=source_file,
            destination=tmp_path / "output.xlsx",
            expected_checksum="invalid",
        )


def test_checksum_mismatch(tmp_path, source_file):
    destination = tmp_path / "output.xlsx"

    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=source_file,
            destination=destination,
            expected_checksum="0" * 64,
        )

    assert not destination.exists()


def test_missing_source(tmp_path):
    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=tmp_path / "missing.xlsx",
            destination=tmp_path / "output.xlsx",
            expected_checksum="0" * 64,
        )


def test_missing_destination_directory(tmp_path, source_file):
    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=source_file,
            destination=tmp_path / "missing_directory" / "output.xlsx",
            expected_checksum=sha256_file(source_file),
        )


def test_temporary_files_removed(tmp_path, source_file):
    AtomicPublisher().publish(
        source=source_file,
        destination=tmp_path / "output.xlsx",
        expected_checksum=sha256_file(source_file),
    )

    assert not list(tmp_path.glob(".exceltrust_*.tmp"))


def test_copy_failure_cleanup(tmp_path, source_file, monkeypatch):
    def fail_copy(*args, **kwargs):
        raise OSError("Simulated disk failure")

    monkeypatch.setattr(
        "exceltrust.governance.publication.shutil.copyfileobj",
        fail_copy,
    )

    destination = tmp_path / "output.xlsx"

    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=source_file,
            destination=destination,
            expected_checksum=sha256_file(source_file),
        )

    assert not destination.exists()
    assert not list(tmp_path.glob(".exceltrust_*.tmp"))


def test_symbolic_link_source_rejected(tmp_path, source_file):
    link = tmp_path / "link.xlsx"
    link.symlink_to(source_file)

    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=link,
            destination=tmp_path / "output.xlsx",
            expected_checksum=sha256_file(source_file),
        )


def test_invalid_chunk_size():
    with pytest.raises(ValueError):
        AtomicPublisher(chunk_size=0)


def test_concurrent_destination_creation(
    tmp_path, source_file, monkeypatch
):
    destination = tmp_path / "output.xlsx"
    original_link = os.link

    def competing_link(source, target):
        destination.write_bytes(b"concurrent publisher content")
        return original_link(source, target)

    monkeypatch.setattr(
        "exceltrust.governance.publication.os.link",
        competing_link,
    )

    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=source_file,
            destination=destination,
            expected_checksum=sha256_file(source_file),
        )

    assert destination.read_bytes() == b"concurrent publisher content"
    assert not list(tmp_path.glob(".exceltrust_*.tmp"))


def test_source_modified_during_copy(
    tmp_path, source_file, monkeypatch
):
    original_copy = shutil.copyfileobj
    checksum = sha256_file(source_file)

    def modified_copy(*args, **kwargs):
        original_copy(*args, **kwargs)
        source_file.write_bytes(b"modified during processing")

    monkeypatch.setattr(
        "exceltrust.governance.publication.shutil.copyfileobj",
        modified_copy,
    )

    destination = tmp_path / "output.xlsx"

    with pytest.raises(PublicationError):
        AtomicPublisher().publish(
            source=source_file,
            destination=destination,
            expected_checksum=checksum,
        )

    assert not destination.exists()
    assert not list(tmp_path.glob(".exceltrust_*.tmp"))
