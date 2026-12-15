import importlib.util
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_trigger_module():
    path = ROOT / "ops" / "daily_trigger.py"
    if not path.exists():
        raise AssertionError(f"missing trigger module: {path}")
    spec = importlib.util.spec_from_file_location("daily_trigger", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DailyTriggerTests(unittest.TestCase):
    def test_schedule_has_repeated_off_peak_attempts(self):
        workflow = (ROOT / ".github" / "workflows" / "trigger-daily-brief.yml").read_text(
            encoding="utf-8"
        )
        crons = re.findall(r'-\s+cron:\s*["\']([^"\']+)["\']', workflow)

        self.assertGreaterEqual(len(crons), 3)
        self.assertTrue(all(cron.split()[1] != "0" for cron in crons))

    def test_trigger_and_daily_workflows_share_concurrency_group(self):
        trigger = (
            ROOT / ".github" / "workflows" / "trigger-daily-brief.yml"
        ).read_text(encoding="utf-8")
        daily = (ROOT / ".github" / "workflows" / "daily-brief.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn('group: "daily-brief-pipeline"', trigger)
        self.assertIn('group: "daily-brief-pipeline"', daily)

    def test_trigger_workflow_checks_live_date_before_dispatching(self):
        workflow = (ROOT / ".github" / "workflows" / "trigger-daily-brief.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn("ops/daily_trigger.py", workflow)
        self.assertIn("steps.freshness.outputs.needs_update == 'true'", workflow)

    def test_should_dispatch_only_when_live_brief_is_not_current(self):
        module = load_trigger_module()

        self.assertTrue(module.should_dispatch("2026-12-15", "2026-12-14"))
        self.assertTrue(module.should_dispatch("2026-12-15", ""))
        self.assertFalse(module.should_dispatch("2026-12-15", "2026-12-15"))
        self.assertFalse(module.should_dispatch("2026-12-15", "2026-12-16"))

    def test_live_date_fetch_retries_after_invalid_response(self):
        module = load_trigger_module()
        responses = [
            b'{"date": ""}',
            b'{"date": "2026-12-14"}',
        ]

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return self.body

        calls = 0

        def fake_open(*_args, **_kwargs):
            nonlocal calls
            body = responses[calls]
            calls += 1
            return Response(body)

        actual = module.fetch_live_date(
            "https://example.com/latest.json",
            opener=fake_open,
            attempts=2,
            retry_delay=0,
        )

        self.assertEqual(actual, "2026-12-14")
        self.assertEqual(calls, 2)


if __name__ == "__main__":
    unittest.main()
