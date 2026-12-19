from datetime import datetime, timedelta
from unittest import TestCase, main
from unittest.mock import patch

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.long_format import ProvenanceReshaper
from exceltrust.transformations.reshaping import DataReshaper


class TestProvenanceReshaper(TestCase):
    columns = ("ID", "Visit", "Region", "ScoreA", "ScoreB",
               "_source_file", "_source_sheet", "_source_row")

    def row(self, identifier, visit, region, a, b, number, file="first.xlsx"):
        return (identifier, visit, region, a, b, file, "Data", number)

    def reshape(self, records, **changes):
        kwargs = {"id_columns": ["ID", "Visit"], "value_columns": ["ScoreA", "ScoreB"]}
        kwargs.update(changes)
        return ProvenanceReshaper().reshape(self.columns, records, **kwargs)

    def test_preserves_duplicate_and_missing_identifiers(self):
        rows = [self.row("001", 1, "North", 10, None, 1),
                self.row("001", 1, "South", 20, 30, 2),
                self.row(None, 1, None, 0, False, 3)]
        result = self.reshape(rows)
        self.assertEqual(result.columns, (
            "ID", "Visit", "Region", "_source_file", "_source_sheet", "_source_row",
            "variable", "value",
        ))
        self.assertEqual(result.summary["output_rows"], 6)
        self.assertEqual(result.summary["missing_identifier_source_rows"], 1)
        self.assertEqual(result.summary["missing_measurement_values"], 1)
        self.assertEqual(result.summary["source_rows_removed"], 0)
        self.assertEqual(result.records[0], ("001", 1, "North", "first.xlsx",
                                            "Data", 1, "ScoreA", 10))
        self.assertEqual(result.records[3][-2:], ("ScoreB", None))
        self.assertIs(result.records[-1][-1], False)

    def test_measurement_order_and_source_order(self):
        rows = [self.row("1", 1, "X", 1, 2, 1),
                self.row("2", 1, "X", 3, 4, 1, "second.xlsx")]
        result = self.reshape(rows, value_columns=["ScoreB", "ScoreA"])
        self.assertEqual([r[-2:] for r in result.records],
                         [("ScoreB", 2), ("ScoreB", 4), ("ScoreA", 1), ("ScoreA", 3)])

    def test_context_columns_automatically_retained(self):
        result = self.reshape([self.row("X", 2, "West", 1, 2, 1)], id_columns=["ID"])
        self.assertEqual(result.records[0][:3], ("X", 2, "West"))
        self.assertIn(("Visit", "context"), result.column_roles)
        self.assertIn(("_source_row", "provenance"), result.column_roles)

    def test_unselected_measurement_is_context(self):
        result = self.reshape([self.row("X", 2, "West", 1, 2, 1)], value_columns=["ScoreA"])
        self.assertIn("ScoreB", result.columns)
        self.assertEqual(result.summary["output_rows"], 1)
        self.assertEqual(result.records[0][result.columns.index("ScoreB")], 2)

    def test_custom_names(self):
        result = self.reshape([self.row("X", 2, "West", 1, 2, 1)],
                              variable_name="measure", value_name="observed")
        self.assertEqual(result.columns[-2:], ("measure", "observed"))

    def test_type_preservation(self):
        rows = [self.row("001", 1, "West", True, "1", 1),
                self.row("002", 1, "West", 0, False, 2),
                self.row("003", 1, "West", 1.25, datetime(2024, 1, 1), 3)]
        result = self.reshape(rows)
        self.assertIs(result.records[0][-1], True)
        self.assertEqual(type(result.records[1][-1]), int)
        self.assertEqual(type(result.records[3][-1]), str)
        self.assertIs(result.records[4][-1], False)
        self.assertEqual(type(result.records[5][-1]), datetime)

    def test_homogeneous_dates_and_missing(self):
        date = datetime(2024, 2, 3)
        rows = [self.row("001", 1, "West", date, None, 1),
                self.row("002", 1, "West", None, date, 2)]
        result = self.reshape(rows)
        self.assertEqual([record[-1] for record in result.records], [date, None, None, date])
        self.assertEqual(type(result.records[0][-1]), datetime)

    def test_homogeneous_durations(self):
        result = self.reshape([self.row("001", 1, "X", timedelta(days=1), timedelta(days=2), 1)])
        self.assertEqual([row[-1] for row in result.records], [timedelta(days=1), timedelta(days=2)])

    def test_all_measurements_missing_retained(self):
        result = self.reshape([self.row("001", 1, "X", None, None, 1)])
        self.assertEqual(result.summary["missing_measurement_values"], 2)
        self.assertEqual([r[-1] for r in result.records], [None, None])

    def test_blank_identifier_distinct_from_zero(self):
        result = self.reshape([self.row("  ", 1, "X", 1, 2, 1),
                               self.row(0, False, "X", 1, 2, 2)])
        self.assertEqual(result.summary["missing_identifier_source_rows"], 1)
        self.assertEqual(result.records[0][0], "  ")

    def test_invalid_selections(self):
        row = self.row("001", 1, "X", 1, 2, 1)
        for selection in ([], "ID", ["ID", "ID"], ["Unknown"], ["_source_row"], {"ID"}, 1):
            with self.subTest(selection=selection), self.assertRaises(TransformationError):
                self.reshape([row], id_columns=selection)
        for selection in ([], "ScoreA", ["ScoreA", "ScoreA"], ["ID"], ["_source_file"]):
            with self.subTest(selection=selection), self.assertRaises(TransformationError):
                self.reshape([row], value_columns=selection)

    def test_output_name_collisions(self):
        row = self.row("001", 1, "X", 1, 2, 1)
        for var, value in (("ID", "value"), ("a", "a"), (" ", "v"), ("v", "_source_sheet")):
            with self.subTest(var=var, value=value), self.assertRaises(TransformationError):
                self.reshape([row], variable_name=var, value_name=value)

    def test_invalid_provenance(self):
        for number in (0, True, 1.5, "1"):
            with self.subTest(number=number), self.assertRaises(TransformationError):
                self.reshape([self.row("001", 1, "X", 1, 2, number)])

    def test_duplicate_provenance_refused(self):
        with self.assertRaises(TransformationError):
            self.reshape([self.row("001", 1, "X", 1, 2, 1),
                          self.row("002", 2, "Y", 2, 3, 1)])

    def test_invalid_schema_and_empty_inputs(self):
        with self.assertRaises(TransformationError):
            self.reshape([])
        with self.assertRaises(TransformationError):
            self.reshape([("001",)])
        with self.assertRaises(TransformationError):
            ProvenanceReshaper().reshape(
                ("ID", "Score"), [("A", 1)], id_columns=["ID"], value_columns=["Score"]
            )

    def test_budget_refused_before_engine(self):
        with patch.object(DataReshaper, "wide_to_long") as engine:
            with self.assertRaises(TransformationError):
                ProvenanceReshaper(max_cells=25).reshape(
                    self.columns, [self.row("A", 1, "X", 1, 2, 1)],
                    id_columns=["ID"], value_columns=["ScoreA", "ScoreB"],
                )
            engine.assert_not_called()

    def test_input_not_modified(self):
        rows = [self.row("A", 1, "X", 1, 2, 1)]
        before = list(rows)
        self.reshape(rows)
        self.assertEqual(rows, before)

    def test_engine_row_loss_detected(self):
        original = DataReshaper.wide_to_long

        def lost(instance, *args, **kwargs):
            return original(instance, *args, **kwargs).iloc[:-1]

        with patch.object(DataReshaper, "wide_to_long", lost):
            with self.assertRaises(TransformationError):
                self.reshape([self.row("A", 1, "X", 1, 2, 1)])

    def test_engine_value_mutation_detected(self):
        original = DataReshaper.wide_to_long

        def changed(instance, *args, **kwargs):
            output = original(instance, *args, **kwargs)
            output.iat[0, 4] = False
            return output

        with patch.object(DataReshaper, "wide_to_long", changed):
            with self.assertRaises(TransformationError):
                self.reshape([self.row("A", 1, "X", 0, 2, 1)])

    def test_engine_provenance_mutation_detected(self):
        original = DataReshaper.wide_to_long

        def changed(instance, *args, **kwargs):
            output = original(instance, *args, **kwargs)
            output.iat[0, 0] = "different.xlsx"
            return output

        with patch.object(DataReshaper, "wide_to_long", changed):
            with self.assertRaises(TransformationError):
                self.reshape([self.row("A", 1, "X", 1, 2, 1)])


if __name__ == "__main__":
    main()
