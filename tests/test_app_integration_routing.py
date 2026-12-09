import importlib.util
from pathlib import Path
import queue
from types import SimpleNamespace
import unittest

from csp_direct import DirectResult, INTEGRATION_AUTO, INTEGRATION_DIRECT


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "csp_picker_app_for_tests",
    ROOT / "OKLCH-HSV.py",
)
APP_MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(APP_MODULE)


class FakeRoot:
    def __init__(self):
        self.scheduled = []

    def after(self, delay, callback):
        self.scheduled.append((delay, callback))


def make_app(mode):
    app = APP_MODULE.PickerApp.__new__(APP_MODULE.PickerApp)
    app.root = FakeRoot()
    app.direct_result_queue = queue.SimpleQueue()
    app.direct_request_serial = 7
    app.direct_linked = True
    app.last_direct_diagnostic = None
    app.last_error = None
    app.settings = {"integration_mode": mode}
    app.settings_window = None
    app.direct_backend = SimpleNamespace(diagnostic="profile mismatch")
    app._current_csp_hwnd = lambda: 1234
    app.update_visuals = lambda: None
    app.fallback_calls = []
    app._inject_legacy_rgb8 = lambda *args, **kwargs: app.fallback_calls.append(
        (args, kwargs)
    )
    return app


class AppIntegrationRoutingTests(unittest.TestCase):
    def test_auto_routes_failed_direct_update_to_exact_legacy_rgb(self):
        app = make_app(INTEGRATION_AUTO)
        app.direct_result_queue.put(
            DirectResult(7, (0x12, 0xAB, 0xEF), False, "profile mismatch")
        )
        app._poll_direct_results()
        self.assertFalse(app.direct_linked)
        self.assertEqual(len(app.fallback_calls), 1)
        args, kwargs = app.fallback_calls[0]
        self.assertEqual(args[:2], (1234, (0x12, 0xAB, 0xEF)))
        self.assertTrue(kwargs["send_hue"])
        self.assertEqual(kwargs["token"], 7)

    def test_direct_mode_reports_failure_without_cv_fallback(self):
        app = make_app(INTEGRATION_DIRECT)
        app.direct_result_queue.put(
            DirectResult(7, (1, 2, 3), False, "profile mismatch")
        )
        app._poll_direct_results()
        self.assertEqual(app.fallback_calls, [])
        self.assertEqual(app.last_error, "Direct: profile mismatch")

    def test_stale_failure_cannot_overwrite_newer_color(self):
        app = make_app(INTEGRATION_AUTO)
        app.direct_result_queue.put(
            DirectResult(6, (1, 2, 3), False, "old failure")
        )
        app._poll_direct_results()
        self.assertEqual(app.fallback_calls, [])


if __name__ == "__main__":
    unittest.main()
