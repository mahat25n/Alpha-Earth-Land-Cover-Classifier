import ast
import json
import math
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from monthly_embeddings import BANDS, DATASETS, ROOT, parse_manifest, decode_vector, cosine, validate_metadata

class MonthlySafeguards(unittest.TestCase):
    def manifest(self, dataset="king_county_2025_monthly"):
        return "\n".join(ROOT + dataset + f"/2025{m:02d}01_2025{m+1:02d}01/tile/data.tiff"
                         for m in range(1, 7))

    def test_exact_six_intervals(self):
        periods = parse_manifest("king_county_2025_monthly", self.manifest())
        self.assertEqual(len(periods), 6)
        self.assertEqual(periods[0][:2], ("2025-01-01", "2025-02-01"))
        self.assertEqual(periods[-1][:2], ("2025-06-01", "2025-07-01"))

    def test_missing_duplicate_and_foreign_sources_rejected(self):
        source = self.manifest()
        for bad in ["\n".join(source.splitlines()[1:]), source+"\n"+source.splitlines()[0],
                    source.replace("gs://alphaearth_foundations_custom", "gs://another_bucket")]:
            with self.assertRaises(ValueError):
                parse_manifest("king_county_2025_monthly", bad)

    def test_daily_relabel_rejected(self):
        with self.assertRaises(ValueError):
            parse_manifest("king_county_2025_monthly", self.manifest().replace("20250101_20250201", "20250101_20250102"))

    def test_inverse_quantization(self):
        # Independent algebra: signed q*q divided by 127.5 squared.
        raw = [-127, -64, 0, 64, 127] + [1]*59
        result = decode_vector(raw)
        for q, actual in zip(raw, result):
            expected = q * abs(q) / 16256.25
            self.assertAlmostEqual(actual, expected, places=14)
        self.assertAlmostEqual(cosine(result, result), 1)
        self.assertAlmostEqual(cosine(result, [-x for x in result]), -1)

    def test_missing_and_invalid_vectors(self):
        self.assertIsNone(decode_vector([-128]+[1]*63))
        self.assertIsNone(decode_vector([None]+[1]*63))
        self.assertIsNone(cosine(None, [1]*64))
        self.assertIsNone(cosine([0]*64, [1]*64))
        for bad in [[1]*63, [128]+[1]*63, [float("nan")]+[1]*63, [0.5]+[1]*63]:
            with self.assertRaises(ValueError):
                decode_vector(bad)

    def test_metadata_order(self):
        meta = dict(properties=dict(DATASET="king_county_2025_monthly",
                    START_DATE="2025-01-01", END_DATE="2025-02-01",
                    MODEL_VERSION="2.1", DATASET_VERSION="1.0", PROCESSING_SOFTWARE_VERSION="1.02"),
                    bands=[dict(id=b, tileset_band_index=i) for i,b in enumerate(BANDS)])
        validate_metadata("king_county_2025_monthly", "2025-01-01", "2025-02-01", meta)
        meta["bands"].reverse()
        with self.assertRaises(ValueError):
            validate_metadata("king_county_2025_monthly", "2025-01-01", "2025-02-01", meta)

    def test_notebook_ends_with_the_original_app_launch(self):
        baseline = json.loads(subprocess.check_output([
            "git", "show", "eff62226ac7cbaad15cb9fd3355c19629cf76d2f:alpha_earth_app.ipynb",
        ], encoding="utf-8"))
        with open("alpha_earth_app.ipynb", encoding="utf-8") as notebook_file:
            current = json.load(notebook_file)

        self.assertEqual(len(current["cells"]), len(baseline["cells"]))
        self.assertEqual(current["cells"][:2], baseline["cells"][:2])
        self.assertEqual(current["cells"][-1], baseline["cells"][-1])
        self.assertEqual("".join(current["cells"][-1]["source"]).strip().splitlines()[-1],
                         "app.display_app()")

        def annual_methods(notebook):
            source = "".join(notebook["cells"][2]["source"])
            app = next(node for node in ast.parse(source).body
                       if isinstance(node, ast.ClassDef) and node.name == "AlphaEarthApp")
            presentation = {"create_widgets", "display_app", "create_monthly_controls"}
            return {method.name: ast.dump(method) for method in app.body
                    if isinstance(method, ast.FunctionDef) and method.name not in presentation}

        self.assertEqual(annual_methods(current), annual_methods(baseline))
        source = "".join(current["cells"][2]["source"])
        self.assertIn("('Top 3', 3), ('Top 5', 5), ('Top 10', 10)", source)
        for cell in current["cells"]:
            if cell["cell_type"] == "code":
                compile("".join(cell["source"]), "<notebook>", "exec")

    def test_binder_reuses_the_sign_in_project_without_a_second_prompt(self):
        with open("alpha_earth_app.ipynb", encoding="utf-8") as f:
            notebook = json.load(f)
        source = next("".join(cell["source"]) for cell in notebook["cells"]
                      if cell["cell_type"] == "code"
                      and "# SIMPLE EARTH ENGINE AUTHENTICATION\n" in cell["source"])
        tree = ast.parse(source)
        setup = next(node for node in tree.body if isinstance(node, ast.Try)
                     and ast.unparse(node.body[0]) == "ee.Initialize(project=PROJECT_ID)")
        ee = Mock()
        ee.Initialize.side_effect = [RuntimeError("credentials missing"), None]
        input_project = Mock(side_effect=AssertionError("Unexpected project prompt"))
        calls = Mock()
        calls.attach_mock(ee, "ee")
        calls.attach_mock(input_project, "input")
        namespace = {"ee": ee, "input": input_project, "print": Mock(),
                     "PROJECT_ID": None, "EE_INITIALIZED": False,
                     "os": SimpleNamespace(environ={"BINDER_REPO_URL": "test"})}
        exec(compile(ast.Module(body=[setup], type_ignores=[]), "<Binder setup>", "exec"), namespace)
        self.assertEqual([call[0] for call in calls.mock_calls],
                         ["ee.Initialize", "ee.Authenticate", "ee.Initialize"])
        ee.Authenticate.assert_called_once_with(auth_mode="notebook", force=True)
        ee.Initialize.assert_called_with(project=None)
        input_project.assert_not_called()
        self.assertTrue(namespace["EE_INITIALIZED"])

if __name__ == "__main__":
    unittest.main()
