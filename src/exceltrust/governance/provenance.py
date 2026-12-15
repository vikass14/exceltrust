"""Data provenance generation and verification."""

from __future__ import annotations

import json
import platform
from importlib.metadata import (
    PackageNotFoundError,
    version,
)
from pathlib import Path

from exceltrust.exceptions import ProvenanceError
from exceltrust.governance.checksum import (
    sha256_file,
    sha256_json,
)
from exceltrust.governance.security import redact_sensitive
from exceltrust.models import (
    ProcessingResult,
    ProvenanceRecord,
)


DEFAULT_PACKAGES = (
    "exceltrust",
    "openpyxl",
    "pandas",
    "numpy",
    "xlwings",
    "Spire.XLS",
    "msal",
    "requests",
    "pydantic",
)


def collect_software_versions(
    packages: tuple[str, ...] = DEFAULT_PACKAGES,
) -> dict[str, str]:
    """Record installed software versions."""

    versions = {
        "python": platform.python_version(),
        "platform": platform.system(),
    }

    for package in packages:

        try:
            versions[package] = version(package)

        except PackageNotFoundError:
            versions[package] = "not-installed"

    return versions


def create_provenance(
    result: ProcessingResult,
    configuration_hash: str | None = None,
    record_versions: bool = True,
) -> ProvenanceRecord:
    """Build provenance from a processing result."""

    if result.engine is None:
        raise ProvenanceError(
            "Processing engine must be identified."
        )

    return ProvenanceRecord(
        run_id=result.run_id,
        source=result.source.model_copy(deep=True),
        destination=(
            result.destination.model_copy(deep=True)
            if result.destination is not None
            else None
        ),
        engine=result.engine,
        software_versions=(
            collect_software_versions()
            if record_versions
            else {}
        ),
        transformations=[
            item.model_copy(deep=True)
            for item in result.transformations
        ],
        validation_results=[
            item.model_copy(deep=True)
            for item in result.validation_results
        ],
        configuration_hash=configuration_hash,
    )


def provenance_payload(
    record: ProvenanceRecord,
) -> dict:
    """Prepare a minimised provenance export."""

    payload = record.model_dump(
        mode="json",
        exclude={
            "source": {
                "local_path",
                "source_path",
                "metadata",
                "size_mb",
            },
            "destination": {
                "local_path",
                "source_path",
                "metadata",
                "size_mb",
            },
            "transformations": {
                "__all__": {
                    "parameters",
                    "warnings",
                    "error_message",
                    "duration_seconds",
                }
            },
            "validation_results": {
                "__all__": {
                    "expected",
                    "observed",
                    "details",
                    "message",
                }
            },
        },
    )

    return redact_sensitive(payload)


def provenance_hash(
    record: ProvenanceRecord,
) -> str:
    """Fingerprint the minimised provenance record."""

    return sha256_json(
        provenance_payload(record)
    )


def save_provenance(
    record: ProvenanceRecord,
    output_path: str | Path,
) -> Path:
    """Save a fingerprinted provenance envelope."""

    path = Path(output_path)

    payload = provenance_payload(record)

    envelope = {
        "schema_version": "1.0",
        "provenance": payload,
        "sha256": sha256_json(payload),
    }

    try:

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with path.open(
            "x",
            encoding="utf-8",
        ) as file:

            json.dump(
                envelope,
                file,
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )

    except (OSError, ValueError, TypeError) as exc:

        raise ProvenanceError(
            "Unable to save provenance record."
        ) from exc

    return path


def verify_provenance(
    path: str | Path,
) -> bool:
    """Verify the fingerprint of an exported record."""

    try:

        with Path(path).open(
            "r",
            encoding="utf-8",
        ) as file:

            envelope = json.load(file)

        if envelope["schema_version"] != "1.0":
            return False

        return (
            sha256_json(envelope["provenance"])
            == envelope["sha256"]
        )

    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ):
        return False


def verify_provenance_assets(
    record: ProvenanceRecord,
    source_path: str | Path,
    destination_path: str | Path | None = None,
) -> dict[str, bool]:
    """Compare recorded fingerprints with actual files."""

    results = {
        "source": bool(
            record.source.sha256
            and sha256_file(source_path)
            == record.source.sha256
        )
    }

    if record.destination is not None:

        results["destination"] = bool(
            destination_path is not None
            and record.destination.sha256
            and sha256_file(destination_path)
            == record.destination.sha256
        )

    return results
