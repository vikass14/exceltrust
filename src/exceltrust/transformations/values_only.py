"""Governed values-only workbook transformation."""

from pathlib import Path

from exceltrust.engines.base import EngineResult
from exceltrust.engines.selector import EngineSelector
from exceltrust.profiling.workbook_profiler import WorkbookProfiler
from exceltrust.governance.checksum import sha256_file
from exceltrust.exceptions import TransformationError


class ValuesOnlyTransformer:

    def __init__(self):

        self.profiler = WorkbookProfiler()
        self.selector = EngineSelector()

    def transform(
        self,
        source: str | Path,
        destination: str | Path,
        preferred_engine: str = "auto",
        recalculate_formulas: bool = True,
        allow_cached_values: bool = False,
    ) -> EngineResult:

        source = Path(source)
        destination = Path(destination)

        original_hash = sha256_file(source)

        profile = self.profiler.profile(source)

        decision = self.selector.select(
            profile=profile,
            operation="values_only",
            preferred_engine=preferred_engine,
            recalculate_formulas=recalculate_formulas,
            allow_cached_values=allow_cached_values,
        )

        engine = self.selector.get_engine(
            decision.engine
        )

        result = engine.convert_values_only(
            source=source,
            destination=destination,
            allow_cached_values=allow_cached_values,
        )

        try:

            output_profile = self.profiler.profile(
                destination
            )

            if output_profile.total_formulas != 0:

                raise TransformationError(
                    "Output contains remaining formulas."
                )

            if sha256_file(source) != original_hash:

                raise TransformationError(
                    "Source workbook changed."
                )

        except Exception:

            destination.unlink(missing_ok=True)
            raise

        return result
