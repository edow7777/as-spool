"""Discover public checks and fail if a required group disappears."""
from collections import Counter
from importlib.util import spec_from_file_location, module_from_spec
import json
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path[:0] = [str(BASE), str(HERE)]
REQUIRED = {"test_" + key for key in """
adapters board capture care case_rules console contrast director environment holdout inbox independence influence
journal mcp notebook parallel probe public_catalog public_flow public_release registry routing sampling scope status_line study
trial verification work_review recall
""".split()}
groups = Counter()


class Results(unittest.TextTestResult):
    def startTest(self, test):
        super().startTest(test)
        groups[test.__class__.__module__] += 1


def main():
    suite = unittest.defaultTestLoader.discover(str(HERE), pattern="test_*.py")
    spec = spec_from_file_location("test_recall", BASE / "knowledge/scripts/test-recall.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
    result = unittest.TextTestRunner(resultclass=Results, verbosity=1).run(suite)
    missing = sorted(REQUIRED - groups.keys())
    ok = result.wasSuccessful() and not result.skipped and not missing
    print(json.dumps(dict(ok=ok, count=result.testsRun, missing=missing, skipped=len(result.skipped),
                          groups=groups), sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
