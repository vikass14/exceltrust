"""File, worksheet and column-level data lineage."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from exceltrust.exceptions import LineageError
from exceltrust.governance.checksum import sha256_json
from exceltrust.governance.security import redact_sensitive
from exceltrust.models import LineageRecord


class LineageTracker:
    """Manage source-to-destination data relationships."""

    def __init__(self, run_id: str):

        self.run_id = run_id
        self._records: list[LineageRecord] = []
        self._keys: set[tuple] = set()

    @property
    def records(self) -> list[LineageRecord]:

        return [
            record.model_copy(deep=True)
            for record in self._records
        ]

    def _add(
        self,
        source_file_id: str,
        destination_file_id: str,
        source_sheet: str | None = None,
        destination_sheet: str | None = None,
        source_column: str | None = None,
        destination_column: str | None = None,
        transformation_ids: list[str] | None = None,
    ) -> LineageRecord:

        if not source_file_id or not destination_file_id:
            raise LineageError(
                "Source and destination IDs are required."
            )

        if source_file_id == destination_file_id:
            raise LineageError(
                "Source and destination IDs must differ."
            )

        key = (
            source_file_id,
            destination_file_id,
            source_sheet,
            destination_sheet,
            source_column,
            destination_column,
        )

        if key in self._keys:
            raise LineageError(
                "Duplicate lineage relationship."
            )

        record = LineageRecord(
            run_id=self.run_id,
            source_file_id=source_file_id,
            destination_file_id=destination_file_id,
            source_sheet=source_sheet,
            destination_sheet=destination_sheet,
            source_column=source_column,
            destination_column=destination_column,
            transformation_ids=(
                transformation_ids or []
            ),
        )

        self._records.append(record)
        self._keys.add(key)

        return record.model_copy(deep=True)

    def add_file(
        self,
        source_file_id: str,
        destination_file_id: str,
        transformation_ids: list[str] | None = None,
    ) -> LineageRecord:

        return self._add(
            source_file_id=source_file_id,
            destination_file_id=destination_file_id,
            transformation_ids=transformation_ids,
        )

    def add_sheet(
        self,
        source_file_id: str,
        destination_file_id: str,
        source_sheet: str,
        destination_sheet: str,
        transformation_ids: list[str] | None = None,
    ) -> LineageRecord:

        if not source_sheet or not destination_sheet:
            raise LineageError(
                "Both worksheet names are required."
            )

        return self._add(
            source_file_id=source_file_id,
            destination_file_id=destination_file_id,
            source_sheet=source_sheet,
            destination_sheet=destination_sheet,
            transformation_ids=transformation_ids,
        )

    def add_column(
        self,
        source_file_id: str,
        destination_file_id: str,
        source_sheet: str,
        destination_sheet: str,
        source_column: str,
        destination_column: str,
        transformation_ids: list[str] | None = None,
    ) -> LineageRecord:

        if not all(
            (
                source_sheet,
                destination_sheet,
                source_column,
                destination_column,
            )
        ):
            raise LineageError(
                "Worksheet and column identifiers are required."
            )

        return self._add(
            source_file_id=source_file_id,
            destination_file_id=destination_file_id,
            source_sheet=source_sheet,
            destination_sheet=destination_sheet,
            source_column=source_column,
            destination_column=destination_column,
            transformation_ids=transformation_ids,
        )

    def upstream(
        self,
        destination_file_id: str,
    ) -> list[LineageRecord]:
        """Return direct upstream relationships."""

        return [
            record
            for record in self.records
            if record.destination_file_id
            == destination_file_id
        ]

    def downstream(
        self,
        source_file_id: str,
    ) -> list[LineageRecord]:
        """Return direct downstream relationships."""

        return [
            record
            for record in self.records
            if record.source_file_id
            == source_file_id
        ]

    def summary(self) -> dict[str, Any]:

        return {
            "run_id": self.run_id,
            "total_relationships": len(self._records),
            "file_relationships": sum(
                record.source_sheet is None
                for record in self._records
            ),
            "sheet_relationships": sum(
                record.source_sheet is not None
                and record.source_column is None
                for record in self._records
            ),
            "column_relationships": sum(
                record.source_column is not None
                for record in self._records
            ),
        }

    def export_graph(self) -> dict[str, Any]:
        """Export a directed file-level lineage graph."""

        nodes = set()
        edges = set()

        for record in self._records:

            nodes.add(record.source_file_id)
            nodes.add(record.destination_file_id)

            edges.add(
                (
                    record.source_file_id,
                    record.destination_file_id,
                )
            )

        return {
            "nodes": [
                {"id": node}
                for node in sorted(nodes)
            ],
            "edges": [
                {
                    "source": source,
                    "target": destination,
                    "relationship": "wasDerivedFrom",
                }
                for source, destination in sorted(edges)
            ],
        }

    def save(
        self,
        output_path: str | Path,
    ) -> Path:

        path = Path(output_path)

        payload = redact_sensitive(
            {
                "run_id": self.run_id,
                "summary": self.summary(),
                "records": [
                    record.model_dump(mode="json")
                    for record in self._records
                ],
                "graph": self.export_graph(),
            }
        )

        envelope = {
            "schema_version": "1.0",
            "lineage": payload,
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
                )

        except (OSError, ValueError, TypeError) as exc:

            raise LineageError(
                "Unable to export lineage."
            ) from exc

        return path
