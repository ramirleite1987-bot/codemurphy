"""The iOS and macOS apps decode the panel answers kept in apps/: they must have the format the panel sends today."""
import importlib.util
import json
from pathlib import Path
import unittest

GENERATOR = Path(__file__).resolve().parents[1] / "apps/demo/generate.py"


def shape(value):
    """Keys and types only: rewording a cause or a prompt does not break the apps."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [shape(item) for item in value]
    return "number" if type(value) in (int, float) else type(value).__name__


class AppsContractTests(unittest.TestCase):
    def test_the_sample_answers_have_the_format_of_the_panel(self):
        spec = importlib.util.spec_from_file_location("apps_demo", GENERATOR)
        demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demo)
        for name, answer in demo.build().items():
            kept = json.loads((demo.OUTPUT / f"{name}.json").read_text(encoding="utf-8"))
            with self.subTest(answer=name):
                self.assertEqual(shape(kept), shape(answer),
                                 "The panel API changed: run `python apps/demo/generate.py` and check that the apps still "
                                 "decode it (apps/README.md)")


if __name__ == "__main__":
    unittest.main()
