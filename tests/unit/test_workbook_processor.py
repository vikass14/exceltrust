
"""Shared workbook processing and validation tests."""

from unittest.mock import Mock

import pytest

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig

from exceltrust.exceptions import (
    PipelineError,
    SourceChangedError,
    FileIntegrityError,
)

from exceltrust.governance.checksum import (
    sha256_file,
)

from exceltrust.orchestration.workbook_processor import (
    WorkbookProcessor,
)


# ============================================================
# FIXTURES
# ============================================================

@pytest.fixture
def config(tmp_path):

    source = tmp_path / "source"
    destination = tmp_path / "destination"

    source.mkdir()
    destination.mkdir()

    return PipelineConfig.model_validate(
        {
            "source": {
                "type": "local",
                "local_path": source,
                "extensions": [".xlsx"],
            },
            "destination": {
                "type": "local",
                "local_path": destination,
            },
            "processing": {
                "engine": "openpyxl",
                "values_only": True,
                "recalculate_formulas": False,
                "allow_cached_formula_values": True,
            },
        }
    )


@pytest.fixture
def workbook(config):

    path = (
        config.source.local_path
        / "synthetic.xlsx"
    )

    wb = Workbook()

    sheet = wb.active

    sheet.title = "Data"

    sheet.append(
        ["ID", "Age", "Score"]
    )

    sheet.append([1, 25, 80])

    sheet.append([2, 32, 90])

    sheet.append([3, 40, 75])

    metadata = wb.create_sheet("Metadata")

    metadata.append(
        ["Variable", "Description"]
    )

    metadata.append(
        ["Age", "Age in years"]
    )

    wb.save(path)

    wb.close()

    return path


@pytest.fixture
def destination(config):

    return (
        config.destination.local_path
        / "synthetic_values_only.xlsx"
    )


@pytest.fixture
def processor(config):

    return WorkbookProcessor(config)


# ============================================================
# SUCCESSFUL PROCESSING
# ============================================================

def test_successful_processing(
    processor,
    workbook,
    destination,
):

    checksum = sha256_file(workbook)

    outcome = processor.process(
        workbook,
        destination,
        expected_source_checksum=checksum,
    )

    assert outcome.can_publish

    assert destination.is_file()

    assert outcome.source_checksum == checksum

    assert (
        outcome.destination_checksum
        == sha256_file(destination)
    )

    assert outcome.source_size_bytes > 0

    assert outcome.destination_size_bytes > 0

    assert outcome.validation_results


def test_original_workbook_unchanged(
    processor,
    workbook,
    destination,
):

    before = workbook.read_bytes()

    processor.process(
        workbook,
        destination,
    )

    assert workbook.read_bytes() == before


def test_worksheet_names_preserved(
    processor,
    workbook,
    destination,
):

    processor.process(
        workbook,
        destination,
    )

    wb = load_workbook(destination)

    try:

        assert wb.sheetnames == [
            "Data",
            "Metadata",
        ]

    finally:

        wb.close()


def test_cell_values_preserved(
    processor,
    workbook,
    destination,
):

    processor.process(
        workbook,
        destination,
    )

    original = load_workbook(workbook)

    processed = load_workbook(destination)

    try:

        for name in original.sheetnames:

            original_values = list(
                original[name].values
            )

            processed_values = list(
                processed[name].values
            )

            assert (
                original_values
                == processed_values
            )

    finally:

        original.close()

        processed.close()


def test_result_serialisation(
    processor,
    workbook,
    destination,
):

    outcome = processor.process(
        workbook,
        destination,
    )

    payload = outcome.to_dict()

    assert payload["can_publish"]

    assert (
        payload["source_file"]
        == workbook.name
    )

    assert (
        payload["destination_file"]
        == destination.name
    )

    assert isinstance(
        payload["validation_results"],
        list,
    )


def test_candidate_verification(
    processor,
    workbook,
    destination,
):

    outcome = processor.process(
        workbook,
        destination,
    )

    processor.verify_candidate(outcome)


# ============================================================
# PATH AND INPUT SECURITY
# ============================================================

def test_existing_output_not_overwritten(
    processor,
    workbook,
    destination,
):

    destination.write_bytes(
        b"existing synthetic content"
    )

    with pytest.raises(PipelineError):

        processor.process(
            workbook,
            destination,
        )

    assert destination.read_bytes() == (
        b"existing synthetic content"
    )


def test_same_source_and_destination(
    processor,
    workbook,
):

    checksum = sha256_file(workbook)

    with pytest.raises(PipelineError):

        processor.process(
            workbook,
            workbook,
        )

    assert sha256_file(workbook) == checksum


def test_missing_source(
    processor,
    destination,
    tmp_path,
):

    with pytest.raises(PipelineError):

        processor.process(
            tmp_path / "missing.xlsx",
            destination,
        )

    assert not destination.exists()


def test_symbolic_link_source(
    processor,
    workbook,
    destination,
    tmp_path,
):

    link = tmp_path / "linked.xlsx"

    link.symlink_to(workbook)

    with pytest.raises(PipelineError):

        processor.process(
            link,
            destination,
        )

    assert not destination.exists()


def test_symbolic_link_destination(
    processor,
    workbook,
    destination,
):

    destination.symlink_to(workbook)

    checksum = sha256_file(workbook)

    with pytest.raises(PipelineError):

        processor.process(
            workbook,
            destination,
        )

    assert sha256_file(workbook) == checksum


def test_invalid_output_extension(
    processor,
    workbook,
    destination,
):

    with pytest.raises(PipelineError):

        processor.process(
            workbook,
            destination.with_suffix(".csv"),
        )


def test_missing_output_directory(
    processor,
    workbook,
    tmp_path,
):

    with pytest.raises(PipelineError):

        processor.process(
            workbook,
            tmp_path / "missing" / "output.xlsx",
        )


# ============================================================
# CHECKSUM VERIFICATION
# ============================================================

@pytest.mark.parametrize(
    "checksum",
    [
        "",
        "invalid",
        "g" * 64,
        "0" * 63,
        "0" * 65,
        123,
    ],
)
def test_invalid_expected_checksum(
    processor,
    workbook,
    destination,
    checksum,
):

    with pytest.raises(FileIntegrityError):

        processor.process(
            workbook,
            destination,
            expected_source_checksum=checksum,
        )

    assert not destination.exists()


def test_source_checksum_mismatch(
    processor,
    workbook,
    destination,
):

    with pytest.raises(SourceChangedError):

        processor.process(
            workbook,
            destination,
            expected_source_checksum="0" * 64,
        )

    assert not destination.exists()


def test_changed_candidate_rejected(
    processor,
    workbook,
    destination,
):

    outcome = processor.process(
        workbook,
        destination,
    )

    destination.write_bytes(
        b"modified synthetic output"
    )

    with pytest.raises(FileIntegrityError):

        processor.verify_candidate(outcome)


def test_changed_source_rejected(
    processor,
    workbook,
    destination,
):

    outcome = processor.process(
        workbook,
        destination,
    )

    workbook.write_bytes(
        b"modified synthetic source"
    )

    with pytest.raises(SourceChangedError):

        processor.verify_candidate(outcome)


def test_deleted_candidate_rejected(
    processor,
    workbook,
    destination,
):

    outcome = processor.process(
        workbook,
        destination,
    )

    destination.unlink()

    with pytest.raises(FileIntegrityError):

        processor.verify_candidate(outcome)


# ============================================================
# VALIDATION GATE
# ============================================================

def test_rejected_candidate_removed(
    processor,
    workbook,
    destination,
    monkeypatch,
):

    decision = Mock()

    decision.can_publish = False

    decision.reasons = [
        "Synthetic validation rejection"
    ]

    monkeypatch.setattr(
        processor.gate,
        "evaluate",
        Mock(return_value=decision),
    )

    outcome = processor.process(
        workbook,
        destination,
    )

    assert not outcome.can_publish

    assert not destination.exists()

    assert workbook.exists()

    assert outcome.rejection_reasons == (
        "Synthetic validation rejection",
    )

    with pytest.raises(PipelineError):

        processor.verify_candidate(outcome)


def test_validation_exception_removes_candidate(
    processor,
    workbook,
    destination,
    monkeypatch,
):

    monkeypatch.setattr(
        processor.formula_validator,
        "validate",
        Mock(
            side_effect=RuntimeError(
                "Synthetic validation failure"
            )
        ),
    )

    with pytest.raises(RuntimeError):

        processor.process(
            workbook,
            destination,
        )

    assert not destination.exists()

    assert workbook.exists()


def test_source_changed_during_validation(
    processor,
    workbook,
    destination,
    monkeypatch,
):

    original_validate = (
        processor.formula_validator.validate
    )

    def change_source(*args, **kwargs):

        results = original_validate(
            *args,
            **kwargs,
        )

        wb = load_workbook(workbook)

        wb["Data"]["B2"] = 99

        wb.save(workbook)

        wb.close()

        return results

    monkeypatch.setattr(
        processor.formula_validator,
        "validate",
        change_source,
    )

    with pytest.raises(SourceChangedError):

        processor.process(
            workbook,
            destination,
        )

    assert not destination.exists()


def test_candidate_changed_during_validation(
    processor,
    workbook,
    destination,
    monkeypatch,
):

    original_validate = (
        processor.formula_validator.validate
    )

    def change_candidate(*args, **kwargs):

        results = original_validate(
            *args,
            **kwargs,
        )

        wb = load_workbook(destination)

        wb["Data"]["B2"] = 99

        wb.save(destination)

        wb.close()

        return results

    monkeypatch.setattr(
        processor.formula_validator,
        "validate",
        change_candidate,
    )

    with pytest.raises(FileIntegrityError):

        processor.process(
            workbook,
            destination,
        )

    assert not destination.exists()


# ============================================================
# UNSUPPORTED PROCESSING CONFIGURATIONS
# ============================================================

def test_recalculation_rejected(
    config,
    workbook,
    destination,
):

    payload = config.model_dump(
        mode="python"
    )

    payload["processing"][
        "recalculate_formulas"
    ] = True

    payload["processing"]["engine"] = "auto"

    modified = PipelineConfig.model_validate(
        payload
    )

    processor = WorkbookProcessor(modified)

    with pytest.raises(PipelineError):

        processor.process(
            workbook,
            destination,
        )


# ============================================================
# STORAGE PROVIDER INDEPENDENCE
# ============================================================

@pytest.mark.parametrize(
    "provider",
    [
        "sharepoint",
        "onedrive",
    ],
)
def test_cloud_workbook_processing(
    config,
    workbook,
    destination,
    provider,
):

    payload = config.model_dump(
        mode="python"
    )

    payload["source"] = {
        "type": provider,
        "drive_id": "synthetic-drive",
        "folder_item_id": "synthetic-folder",
        "extensions": [".xlsx"],
    }

    payload["destination"] = {
        "type": provider,
        "use_source_folder": True,
    }

    cloud_config = (
        PipelineConfig.model_validate(
            payload
        )
    )

    processor = WorkbookProcessor(
        cloud_config
    )

    outcome = processor.process(
        workbook,
        destination,
    )

    assert outcome.can_publish

    assert destination.exists()

    processor.verify_candidate(outcome)
