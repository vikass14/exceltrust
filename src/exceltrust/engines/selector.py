"""Capability-based spreadsheet engine selection."""

from __future__ import annotations

from dataclasses import dataclass

from exceltrust.engines.base import BaseEngine

from exceltrust.engines.openpyxl_engine import (
    OpenPyXLEngine,
)

from exceltrust.engines.pandas_engine import (
    PandasEngine,
)

from exceltrust.engines.xlwings_engine import (
    XlwingsEngine,
)

from exceltrust.engines.spire_engine import (
    SpireEngine,
)

from exceltrust.exceptions import (
    EngineSelectionError,
)

from exceltrust.profiling.workbook_profiler import (
    WorkbookProfile,
)

from exceltrust.profiling.complexity import (
    assess_complexity,
)


@dataclass(frozen=True)
class EngineDecision:

    engine: str
    complexity_score: int
    complexity_level: str
    reason: str
    rejected_engines: dict[str, str]


class EngineSelector:

    def __init__(self):

        self.engines: dict[str, BaseEngine] = {
            "openpyxl": OpenPyXLEngine(),
            "pandas": PandasEngine(),
            "xlwings": XlwingsEngine(),
            "spire": SpireEngine(),
        }

    def available_engines(self) -> dict:

        return {
            name: engine.capabilities()
            for name, engine in self.engines.items()
        }

    def select(
        self,
        profile: WorkbookProfile,
        operation: str = "values_only",
        preferred_engine: str = "auto",
        recalculate_formulas: bool = True,
        allow_cached_values: bool = False,
    ) -> EngineDecision:

        if operation not in {
            "values_only", "tabular"
        }:

            raise EngineSelectionError(
                "Unsupported processing operation."
            )

        complexity = assess_complexity(profile)

        if preferred_engine == "auto":

            candidates = (
                ["pandas", "openpyxl", "xlwings", "spire"]
                if operation == "tabular"
                else ["openpyxl", "xlwings", "spire", "pandas"]
            )

        elif preferred_engine in self.engines:

            candidates = [preferred_engine]

        else:

            raise EngineSelectionError(
                "Unknown preferred engine."
            )

        rejected = {}

        for name in candidates:

            engine = self.engines[name]
            capabilities = engine.capabilities()

            reason = self._rejection_reason(
                name=name,
                capabilities=capabilities,
                profile=profile,
                operation=operation,
                recalculate_formulas=recalculate_formulas,
                allow_cached_values=allow_cached_values,
            )

            if reason:

                rejected[name] = reason
                continue

            return EngineDecision(
                engine=name,
                complexity_score=complexity.score,
                complexity_level=complexity.level,
                reason=(
                    "Engine satisfies the requested "
                    "operation and known workbook constraints."
                ),
                rejected_engines=rejected,
            )

        raise EngineSelectionError(
            f"No suitable engine. Reasons: {rejected}"
        )

    def _rejection_reason(
        self,
        name,
        capabilities,
        profile,
        operation,
        recalculate_formulas,
        allow_cached_values,
    ) -> str | None:

        if not capabilities.available:

            return capabilities.reason

        if profile.extension not in capabilities.extensions:

            return "Unsupported workbook extension."

        if operation == "tabular":

            if name != "pandas":

                return "Tabular adapter not implemented."

            if profile.total_formulas:

                if recalculate_formulas:

                    return "Formula recalculation unavailable."

                if not allow_cached_values:

                    return "Cached values not authorised."

                if profile.missing_formula_caches:

                    return "Missing formula caches."

            return None

        if not capabilities.preserves_workbook_structure:

            return "Workbook structure would not be preserved."

        if (
            profile.protected_sheets
            or profile.workbook_protected
        ):

            return "Protected workbook."

        if name == "openpyxl":

            if (
                profile.has_macros
                or profile.has_external_links
                or profile.has_pivot_tables
                or profile.has_advanced_objects
            ):

                return "Unsupported advanced workbook features."

        if profile.total_formulas:

            if recalculate_formulas:

                if not capabilities.supports_recalculation:

                    return "Formula recalculation unavailable."

            else:

                if not allow_cached_values:

                    return "Cached formula values not authorised."

                if not capabilities.supports_cached_values:

                    return "Cached values unsupported."

                if profile.missing_formula_caches:

                    return "Missing formula caches."

        return None

    def get_engine(
        self,
        name: str,
    ) -> BaseEngine:

        if name not in self.engines:

            raise EngineSelectionError(
                "Unknown processing engine."
            )

        engine = self.engines[name]

        if not engine.capabilities().available:

            raise EngineSelectionError(
                "Requested engine is unavailable."
            )

        return engine
