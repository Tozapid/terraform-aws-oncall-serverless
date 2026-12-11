import os
import unittest
from unittest import mock

import fakes

os.environ.update(fakes.ENVIRONMENT)
os.environ["DEMO_EMAIL"] = "demo@example.com"

import oncall  # noqa: E402
import reset  # noqa: E402
import store  # noqa: E402


class ResetTest(unittest.TestCase):
    def setUp(self):
        self.table, self.scheduler, _ = fakes.install()
        demo = mock.patch.dict(os.environ, {"DEMO": "true"})
        demo.start()
        self.addCleanup(demo.stop)

    def test_seed_is_written_and_consistent(self):
        self.table.put_item(Item={"pk": "LEFT#over", "sk": "META"})
        written = reset.write_seed(reset.load_seed("demo@example.com"), store.now())
        self.assertEqual(written, {"users": 5, "services": 3, "alerts": 5})
        count = len(self.table.items)
        self.assertEqual(reset.wipe_table(), count)
        self.assertEqual(self.table.items, {})

    def test_the_examples_read_back_through_the_api(self):
        reset.write_seed(reset.load_seed("demo@example.com"), store.now())
        statuses = sorted(item["status"] for item in self.table.items.values() if item["pk"].startswith("ALERT#") and item["sk"] == "META")
        self.assertEqual(statuses, ["acked", "acked", "closed", "closed", "triggered"])
        # The triggered example walks its policy: it has a timer and the
        # message log has what the demo did not send.
        triggered = next(item for item in self.table.items.values() if item.get("status") == "triggered")
        self.assertTrue(triggered.get("timer"))
        self.assertTrue(any(item["pk"] == "MSG" and item["status"] == "demo" for item in self.table.items.values()))
        claims = {"email": "demo@example.com", "email_verified": "true"}
        for path in ("/api/services", "/api/policies", "/api/rotations", "/api/schedules", "/api/oncall", "/api/alerts"):
            event = {"rawPath": path, "requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": claims}}}}
            result = oncall.handler(event, None)
            self.assertEqual(result["statusCode"], 200, (path, result["body"]))
        services = [item for item in self.table.items.values() if item.get("gsi1pk") == "SVC"]
        for service in services:
            event = {"rawPath": f"/api/services/{service['id']}", "requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": claims}}}}
            self.assertEqual(oncall.handler(event, None)["statusCode"], 200)

    def test_the_reset_is_armed_in_the_group_and_outlives_a_wipe(self):
        environment = {"RESET_SCHEDULE_NAME": "oncall-reset", "RESET_FUNCTION_ARN": "arn:aws:lambda:eu-central-1:1:function:oncall-reset",
                       "RESET_ROLE_ARN": "arn:aws:iam::1:role/oncall-reset-scheduler"}
        with mock.patch.dict(os.environ, environment), mock.patch.object(oncall, "_reset_armed_until", 0.0):
            oncall.arm_reset("POST", 200)
            self.assertEqual(self.scheduler.schedules["oncall-reset"]["GroupName"], "oncall")
            self.assertEqual(self.scheduler.schedules["oncall-reset"]["ActionAfterCompletion"], "DELETE")
            self.scheduler.create_schedule(Name="alert-1-step", GroupName="oncall")
            self.assertEqual(reset.wipe_timers(), 1)
            self.assertEqual(list(self.scheduler.schedules), ["oncall-reset"])


if __name__ == "__main__":
    unittest.main()
