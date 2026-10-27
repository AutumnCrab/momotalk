"""Logic-only tests. A test-only QtCore import shim is used when PyQt is absent.

No GUI, SDK network call, user config, history mutation or production registration.
"""
import argparse
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path


def install_test_qt_stub():
    if importlib.util.find_spec("PyQt5") is not None:
        return False
    qt = types.ModuleType("PyQt5")
    core = types.ModuleType("PyQt5.QtCore")
    class ForbiddenWorker:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("GUI/network worker construction is forbidden in offline tests")
    core.QThread = ForbiddenWorker
    core.pyqtSignal = lambda *a, **k: None
    qt.QtCore = core
    sys.modules["PyQt5"] = qt; sys.modules["PyQt5.QtCore"] = core
    return True


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report", type=Path)
    args = p.parse_args()
    stub = install_test_qt_stub()
    suite = unittest.TestSuite()
    suite.addTests(unittest.defaultTestLoader.loadTestsFromName("test_schedule_logic"))
    suite.addTests(unittest.defaultTestLoader.discover("tests", pattern="test_*.py"))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    report = {"tests": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
              "skipped": len(result.skipped), "ok": result.wasSuccessful(), "qt_import_stub": stub,
              "gui_tested": False, "live_gemini_tested": False}
    print(json.dumps(report, ensure_ascii=False))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    return 0 if result.wasSuccessful() else 1

if __name__ == "__main__":
    raise SystemExit(main())
