from unittest import TestCase, main
from unittest.mock import patch

import pandas as pd

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.batch_harmonisation import (
    BatchHarmoniser,
    HarmonisationPlan,
    strict_column_mappings,
    verify_append_values,
)
from exceltrust.transformations.harmonisation import DataHarmoniser
from exceltrust.transformations.merging import DataMerger


class TestBatchHarmoniser(TestCase):
    def datasets(self, *, extras=False):
        first = pd.DataFrame(
            [("001", 0), ("002", False)],
            columns=("Participant", "Age"), dtype=object,
        )
        second = pd.DataFrame(
            [("003", 21), (None, 22)],
            columns=("id", "years"), dtype=object,
        )
        if extras:
            first["Region"] = ["North", "South"]
            second["Status"] = ["A", "B"]
        return {("a.xlsx", "Data"): first, ("b.xlsx", "Data"): second}

    def plan(self, **changes):
        data = dict(
            canonical_columns=["id", "age", "optional"],
            required_columns=["id", "age"],
            source_mappings={
                "a.xlsx": {"Participant": "id", "Age": "age"},
                "b.xlsx": {"years": "age"},
            },
        )
        data.update(changes)
        return HarmonisationPlan(**data)

    def test_explicit_rename_adds_optional_and_preserves_types(self):
        original = self.datasets()
        result = BatchHarmoniser().harmonise(original, self.plan(), max_cells=1000)
        first, second = result.datasets.values()
        self.assertEqual(list(first.columns), ["id", "age", "optional"])
        self.assertEqual(first["id"].tolist(), ["001", "002"])
        self.assertIs(first.iloc[1, 1], False)
        self.assertTrue(first["optional"].isna().all())
        self.assertIsNone(second.iloc[1, 0])
        self.assertEqual(list(original[("a.xlsx", "Data")].columns), ["Participant", "Age"])
        self.assertEqual(
            [(m.source_column, m.target_column, m.status) for m in result.column_mappings[:3]],
            [("Participant", "id", "mapped"), ("Age", "age", "mapped"),
             (None, "optional", "missing_added")],
        )

    def test_keep_unmapped_retains_union_and_blanks(self):
        result = BatchHarmoniser().harmonise(
            self.datasets(extras=True), self.plan(keep_unmapped=True), max_cells=1000
        )
        first, second = result.datasets.values()
        self.assertEqual(list(first.columns), ["id", "age", "optional", "Region", "Status"])
        self.assertEqual(first["Region"].tolist(), ["North", "South"])
        self.assertTrue(first["Status"].isna().all())
        self.assertTrue(second["Region"].isna().all())
        self.assertEqual(second["Status"].tolist(), ["A", "B"])
        self.assertIn("union_missing_added", {m.status for m in result.column_mappings})
        self.assertIn("unmapped_retained", {m.status for m in result.column_mappings})

    def test_unmapped_columns_refused_by_default(self):
        with self.assertRaises(TransformationError):
            BatchHarmoniser().harmonise(self.datasets(extras=True), self.plan(), max_cells=1000)

    def test_unknown_source_label(self):
        plan = self.plan(source_mappings={"unknown.xlsx": {"Age": "age"}})
        with self.assertRaises(TransformationError):
            BatchHarmoniser().harmonise(self.datasets(), plan, max_cells=1000)

    def test_unknown_source_column(self):
        plan = self.plan(source_mappings={"a.xlsx": {"missing": "age"}})
        with self.assertRaises(TransformationError):
            BatchHarmoniser().harmonise(self.datasets(), plan, max_cells=1000)

    def test_unknown_target(self):
        plan = self.plan(source_mappings={"a.xlsx": {"Age": "wrong"}})
        with self.assertRaises(TransformationError):
            BatchHarmoniser().harmonise(self.datasets(), plan, max_cells=1000)

    def test_collision_refused(self):
        plan = self.plan(source_mappings={"a.xlsx": {"Participant": "id", "Age": "id"}})
        with self.assertRaises(TransformationError):
            BatchHarmoniser().harmonise(self.datasets(), plan, max_cells=1000)

    def test_required_column_absence_is_not_padded(self):
        plan = self.plan(required_columns=["optional"])
        with self.assertRaises(TransformationError):
            BatchHarmoniser().harmonise(self.datasets(), plan, max_cells=1000)

    def test_invalid_canonical_schemas(self):
        for cols in ([], ["id", "id"], ["_source_file"], [" "], "id"):
            with self.subTest(cols=cols), self.assertRaises(TransformationError):
                BatchHarmoniser().harmonise(self.datasets(), self.plan(canonical_columns=cols),
                                            max_cells=1000)

    def test_budget_rejected_before_alignment(self):
        with patch.object(DataHarmoniser, "harmonise") as engine:
            with self.assertRaises(TransformationError):
                BatchHarmoniser().harmonise(self.datasets(), self.plan(), max_cells=20)
            engine.assert_not_called()

    def test_engine_value_change_detected(self):
        original = DataHarmoniser.harmonise

        def changed(instance, *args, **kwargs):
            result = original(instance, *args, **kwargs)
            result.data.iat[0, 0] = "changed"
            return result

        with patch.object(DataHarmoniser, "harmonise", changed):
            with self.assertRaises(TransformationError):
                BatchHarmoniser().harmonise(self.datasets(), self.plan(), max_cells=1000)

    def test_append_reconciliation_detects_type_change(self):
        aligned = BatchHarmoniser().harmonise(self.datasets(), self.plan(), max_cells=1000)
        merged = DataMerger().append(aligned.datasets).data
        verify_append_values(aligned.datasets, merged)
        merged.iat[1, 1] = 0
        with self.assertRaises(TransformationError):
            verify_append_values(aligned.datasets, merged)

    def test_strict_mapping_evidence(self):
        result = strict_column_mappings(self.datasets())
        self.assertEqual(len(result), 4)
        self.assertTrue(all(m.status == "unchanged" for m in result))


if __name__ == "__main__":
    main()
