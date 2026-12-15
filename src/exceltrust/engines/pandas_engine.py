"""Pandas engine for tabular spreadsheet processing."""

from pathlib import Path

import pandas as pd

from exceltrust.engines.base import (
    BaseEngine,
    EngineCapabilities,
    EngineResult,
)

from exceltrust.exceptions import EngineError


class PandasEngine(BaseEngine):

    def capabilities(self) -> EngineCapabilities:

        return EngineCapabilities(
            name="pandas",
            available=True,
            extensions=(".xlsx", ".xlsm"),
            supports_recalculation=False,
            supports_cached_values=True,
            preserves_workbook_structure=False,
            supports_tabular_processing=True,
            requires_native_excel=False,
            reason=(
                "Suitable for tabular data, not "
                "workbook-preserving transformations."
            ),
        )

    def read_tables(
        self,
        source: str | Path,
        header: int | None = 0,
    ) -> dict[str, pd.DataFrame]:

        return pd.read_excel(
            source,
            sheet_name=None,
            header=header,
            engine="openpyxl",
            dtype=object,
            keep_default_na=False,
        )

    def convert_values_only(
        self,
        source: str | Path,
        destination: str | Path,
        allow_cached_values: bool = False,
    ) -> EngineResult:

        raise EngineError(
            "Pandas cannot safely perform "
            "workbook-preserving values-only conversion."
        )
