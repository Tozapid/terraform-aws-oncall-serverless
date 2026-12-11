import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fakes

os.environ.update(fakes.ENVIRONMENT)

import engine  # noqa: E402
import store  # noqa: E402

T0 = datetime(2026, 1, 6, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment

    def advance(self, minutes):
        self.moment += timedelta(minutes=minutes)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.table, self.scheduler, self.lambdas = fakes.install()
        self.clock = Clock(T0)
        patcher = mock.patch("store.now", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sent = []
        sender = mock.patch.dict(engine.notify.SENDERS, {kind: self.recorder(kind) for kind in engine.notify.SENDERS})
        sender.start()
        self.addCleanup(sender.stop)
        self.user("ann@example.com", [("email", "ann@example.com", 0), ("webhook", "https://hooks.example.com/ann", 2)])
        self.user("ben@example.com", [("email", "ben@example.com", 0)])
        self.put_entity("CHAN", "c00000000001", "Ops", type="slack", value="https://hooks.slack.com/x")
        self.put_entity("POLICY", "p00000000001", "Default", repeat=1, steps=[
            {"delay": 5, "targets": [{"type": "user", "id": "ann@example.com"}]},
            {"delay": 10, "targets": [{"type": "user", "id": "ben@example.com"}, {"type": "channel", "id": "c00000000001"}]},
        ])
        self.service = self.put_entity("SVC", "s00000000001", "API", policy="p00000000001", maintenance_until="")

    def recorder(self, kind):
        def record(value, message):
            self.sent.append((kind, value, message["kind"], self.clock().isoformat()))
        return record

    def put_entity(self, kind, item_id, name, **fields):
        item = {"pk": f"{kind}#{item_id}", "sk": "META", "gsi1pk": kind, "gsi1sk": name.lower(), "id": item_id, "name": name, **fields}
        self.table.put_item(Item=item)
        return item

    def user(self, email, methods):
        self.table.put_item(Item={"pk": f"USER#{email}", "sk": "PROFILE", "gsi1pk": "USER", "gsi1sk": email, "email": email, "name": email})
        for index, (kind, value, delay) in enumerate(methods):
            method_id = f"m{index:011d}"
            self.table.put_item(Item={"pk": f"USER#{email}", "sk": f"CM#{method_id}", "id": method_id, "type": kind, "value": value,
                                      "verified": True, "status_updates": True, "name": kind})
            self.table.put_item(Item={"pk": f"USER#{email}", "sk": f"RULE#r{index:011d}", "id": f"r{index:011d}", "cm": method_id, "delay": delay})

    def raise_alert(self, summary="Down"):
        alert, created = store.create_alert(store.plain(self.service), summary, "details")
        self.assertTrue(created)
        return int(alert["id"])

    def run_until(self, number, minutes):
        """Fires the timers of the alert as Scheduler would, for that long."""
        end = self.clock.moment + timedelta(minutes=minutes)
        while True:
            alert = store.get_alert(number)
            timer = alert.get("timer")
            if not timer:
                return
            due = datetime.fromtimestamp(int(timer.rsplit("-", 1)[1]), tz=timezone.utc)
            if due > end:
                return
            self.clock.moment = due
            del self.scheduler.schedules[timer]
            engine.handler({"alert": number, "timer": timer}, None)

    def kinds(self):
        return [(kind, value) for kind, value, _, _ in self.sent]

    def test_walks_the_policy_and_repeats(self):
        number = self.raise_alert()
        engine.handler({"alert": number}, None)
        self.assertEqual(self.kinds(), [("email", "ann@example.com")])
        self.run_until(number, 4)
        self.assertEqual(self.kinds()[1:], [("webhook", "https://hooks.example.com/ann")])
        self.run_until(number, 60)
        kinds = self.kinds()
        # Step 2 at 5 minutes: Ben and the channel; then the second round at
        # 15 minutes; then the policy is done.
        self.assertEqual(kinds[2:4], [("slack", "https://hooks.slack.com/x"), ("email", "ben@example.com")])
        self.assertEqual(kinds[4:], [("email", "ann@example.com"), ("webhook", "https://hooks.example.com/ann"),
                                     ("slack", "https://hooks.slack.com/x"), ("email", "ben@example.com")])
        alert = store.get_alert(number)
        self.assertTrue(alert["esc"]["done"])
        self.assertNotIn("timer", alert)
        self.assertEqual(self.scheduler.schedules, {})
        events = [item["event"] for item in store.partition(store.alert_pk(number), "LOG#")]
        self.assertIn("exhausted", events)

    def test_acknowledged_alert_stops_and_sends_status_updates(self):
        number = self.raise_alert()
        engine.handler({"alert": number}, None)
        self.assertEqual(len(self.scheduler.schedules), 1)
        store.update_alert_status(store.get_alert(number), "acked", by="ben@example.com")
        engine.handler({"alert": number, "update": "acked", "by": "ben@example.com"}, None)
        self.assertEqual(self.scheduler.schedules, {})
        self.assertEqual([entry[2] for entry in self.sent], ["alert", "status"])
        self.run_until(number, 60)
        self.assertEqual(len(self.sent), 2)

    @mock.patch.dict(os.environ, {"SNS_TOPICS": "arn:aws:sns:eu-central-1:123456789012:ops"})
    def test_sns_channel_gets_the_alert_and_its_status(self):
        self.put_entity("CHAN", "c00000000002", "Bus", type="sns", value="arn:aws:sns:eu-central-1:123456789012:ops")
        self.put_entity("POLICY", "p00000000001", "Default", repeat=0, steps=[
            {"delay": 5, "targets": [{"type": "channel", "id": "c00000000002"}, {"type": "channel", "id": "c00000000001"}]}])
        number = self.raise_alert()
        engine.handler({"alert": number}, None)
        self.assertEqual(sorted(kind for kind, _, _, _ in self.sent), ["slack", "sns"])
        store.update_alert_status(store.get_alert(number), "closed", by="ann@example.com")
        engine.handler({"alert": number, "update": "closed", "by": "ann@example.com"}, None)
        # Only SNS follows the status; Slack gets no second post.
        self.assertEqual([(kind, what) for kind, _, what, _ in self.sent[2:]], [("sns", "status")])

    def test_sns_publish_request(self):
        published = []
        client = mock.Mock(publish=lambda **request: published.append(request))
        with mock.patch.dict(engine.notify._sns, {"eu-central-1": client}):
            alert = {"id": 7, "summary": "Disk full", "details": "", "service": "s1", "service_name": "Payments API", "status": "triggered"}
            engine.notify.send_sns("arn:aws:sns:eu-central-1:123456789012:ops.fifo", engine.notify.alert_message(alert, "https://x/#/act/t"))
        request = published[0]
        body = json.loads(request["Message"])
        self.assertEqual(json.loads(body["default"])["alert"]["id"], 7)
        self.assertEqual(request["MessageAttributes"]["status"]["StringValue"], "triggered")
        self.assertEqual(request["MessageGroupId"], "alert-7")
        self.assertTrue(request["Subject"].startswith("[Payments API] Alert #7"))
        self.assertEqual(engine.notify.sns_subject("Тест ✓ alert\nnext"), "alertnext")

    def test_no_double_send_when_two_runs_meet(self):
        number = self.raise_alert()
        engine.handler({"alert": number}, None)
        engine.handler({"alert": number}, None)
        self.assertEqual(len(self.sent), 1)

    def test_escalate_moves_on_at_once(self):
        number = self.raise_alert()
        engine.handler({"alert": number}, None)
        engine.handler({"alert": number, "escalate": True}, None)
        self.assertEqual(self.kinds()[1:], [("slack", "https://hooks.slack.com/x"), ("email", "ben@example.com")])
        self.assertEqual(store.get_alert(number)["esc"]["step"], 1)

    def test_maintenance_mode_waits(self):
        until = T0 + timedelta(minutes=30)
        self.table.items[("SVC#s00000000001", "META")]["maintenance_until"] = store.iso(until)
        number = self.raise_alert()
        engine.handler({"alert": number}, None)
        self.assertEqual(self.sent, [])
        self.run_until(number, 31)
        self.assertEqual(self.kinds(), [("email", "ann@example.com")])

    def test_schedule_target_resolves_who_is_on_call(self):
        self.put_entity("SCHED", "h00000000001", "Office", timezone="UTC", rules=[
            {"target": {"type": "user", "id": "ben@example.com"}, "days": [1], "start": "09:00", "end": "18:00"}])
        self.table.items[("POLICY#p00000000001", "META")]["steps"][0]["targets"] = [{"type": "schedule", "id": "h00000000001"}]
        number = self.raise_alert()
        engine.handler({"alert": number}, None)
        self.assertEqual(self.kinds(), [("email", "ben@example.com")])

    def test_demo_sends_nothing_but_logs(self):
        with mock.patch.dict(os.environ, {"DEMO": "true"}):
            number = self.raise_alert()
            engine.handler({"alert": number}, None)
        self.assertEqual(self.sent, [])
        log = [item for item in self.table.items.values() if item["pk"] == "MSG"]
        self.assertEqual([item["status"] for item in log], ["demo"])

    def test_heartbeat_expires_into_an_alert(self):
        self.table.put_item(Item={"pk": "SVC#s00000000001", "sk": "HB#b00000000001", "id": "b00000000001", "name": "cron",
                                  "interval": 10, "state": "healthy", "last_ping": store.iso(T0)})
        self.clock.advance(5)
        result = engine.handler({"heartbeat": "b00000000001", "service": "s00000000001"}, None)
        self.assertIn("wake", result)
        self.clock.advance(6)
        result = engine.handler({"heartbeat": "b00000000001", "service": "s00000000001"}, None)
        alert = store.get_alert(result["alert"])
        self.assertEqual(alert["source"], "heartbeat")
        self.assertEqual(self.kinds(), [("email", "ann@example.com")])
        # Once unhealthy, it raises no second alert.
        self.assertTrue(engine.handler({"heartbeat": "b00000000001", "service": "s00000000001"}, None)["unhealthy"])


if __name__ == "__main__":
    unittest.main()
