import itertools
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import fakes

os.environ.update(fakes.ENVIRONMENT)

import ingest  # noqa: E402
import oncall  # noqa: E402
import store  # noqa: E402

ME = "me@example.com"
OTHER = "other@example.com"
T0 = datetime(2026, 1, 6, 12, 0, tzinfo=timezone.utc)


def call(method, path, body=None, user=ME, admin=False, params=None, headers=None, raw=None):
    event = {"rawPath": path, "requestContext": {"http": {"method": method}}, "queryStringParameters": params,
             "headers": headers or {}}
    if user:
        event["requestContext"]["authorizer"] = {"jwt": {"claims": {
            "email": user, "email_verified": "true", **({"cognito:groups": "[admins]"} if admin else {})}}}
    if body is not None:
        event["body"] = json.dumps(body)
    if raw is not None:
        event["body"] = raw
    result = oncall.handler(event, None)
    data = result["body"]
    if result["headers"]["content-type"].startswith("application/json"):
        data = json.loads(data)
    return result["statusCode"], data


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.table, self.scheduler, self.lambdas = fakes.install()
        # A clock that moves a second at each look, so the log keeps its order.
        ticks = itertools.count()
        patcher = mock.patch("store.now", lambda: T0 + timedelta(seconds=next(ticks)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sent = []
        sender = mock.patch.dict(oncall.notify.SENDERS, {kind: (lambda kind: lambda value, message: self.sent.append((kind, value, message)))(kind)
                                                         for kind in oncall.notify.SENDERS})
        sender.start()
        self.addCleanup(sender.stop)
        self.assertEqual(call("GET", "/api/me")[0], 200)
        self.assertEqual(call("GET", "/api/me", user=OTHER)[0], 200)

    def policy(self, **extra):
        status, policy = call("POST", "/api/policies", {"name": "Default", "repeat": 0, "steps": [
            {"delay": 5, "targets": [{"type": "user", "id": ME}]}], **extra})
        self.assertEqual(status, 201, policy)
        return policy

    def service(self):
        status, service = call("POST", "/api/services", {"name": "API", "policy": self.policy()["id"]})
        self.assertEqual(status, 201, service)
        return service

    def test_first_sign_in_makes_a_profile_with_the_sign_in_email(self):
        status, me = call("GET", f"/api/users/{ME}")
        self.assertEqual(status, 200)
        self.assertEqual([(method["type"], method["value"], method["verified"]) for method in me["methods"]], [("email", ME, True)])
        self.assertEqual(len(me["rules"]), 1)
        # Somebody else sees that there is a method, not its address.
        status, seen = call("GET", f"/api/users/{ME}", user=OTHER)
        self.assertEqual(seen["methods"][0]["value"], "•••")
        self.assertEqual(seen["rules"], [])

    def test_policy_validation(self):
        status, answer = call("POST", "/api/policies", {"name": "x", "steps": [{"delay": 0, "targets": []}]})
        self.assertEqual((status, answer["code"], answer["detail"]), (400, "bad_field", "delay"))
        status, answer = call("POST", "/api/policies", {"name": "x", "steps": [{"delay": 5, "targets": [{"type": "user", "id": "nobody@example.com"}]}]})
        self.assertEqual(answer["code"], "unknown_user")

    def test_in_use_cannot_be_deleted(self):
        service = self.service()
        status, answer = call("DELETE", f"/api/policies/{service['policy']}")
        self.assertEqual((status, answer["code"], answer["detail"]), (409, "in_use", "API"))

    def test_integration_key_raises_dedups_and_closes(self):
        service = self.service()
        status, key = call("POST", f"/api/services/{service['id']}/keys", {"name": "Script", "type": "generic"})
        self.assertEqual(status, 201)
        token = key["url"].split("token=")[1]
        status, answer = call("POST", "/api/v2/generic/incoming", user=None, params={"token": token, "summary": "Disk full", "details": "/var"})
        self.assertEqual((status, answer["raised"]), (200, [1]))
        self.assertEqual(self.lambdas.invoked, [{"alert": 1}])
        status, answer = call("POST", "/api/v2/generic/incoming", user=None, params={"token": token, "summary": "Disk full", "details": "/var"})
        self.assertEqual(answer["raised"], [1])
        self.assertEqual(len(self.lambdas.invoked), 1)
        status, answer = call("POST", "/api/v2/generic/incoming", user=None,
                              params={"token": token, "summary": "Disk full", "details": "/var", "action": "close"})
        self.assertEqual(answer["closed"], [1])
        self.assertEqual(store.get_alert(1)["status"], "closed")
        # A wrong token, or the key of another kind.
        self.assertEqual(call("POST", "/api/v2/generic/incoming", user=None, params={"token": "x" * 32, "summary": "x"})[0], 401)
        self.assertEqual(call("POST", "/api/v2/grafana/incoming", user=None, params={"token": token}, raw="{}")[0], 401)

    def test_sns_key_confirms_binds_raises_and_closes(self):
        import sns_message
        import sns_message_test as signed

        sns_message._certificates.clear()
        fetch = signed.FakeFetch()
        patcher = mock.patch("sns_message.fetch", fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        service = self.service()
        status, key = call("POST", f"/api/services/{service['id']}/keys", {"name": "CloudWatch", "type": "sns"})
        self.assertEqual(status, 201, key)
        self.assertIn("/api/v2/sns/incoming?token=", key["url"])
        params = {"token": key["url"].split("token=")[1]}

        def post(message):
            return call("POST", "/api/v2/sns/incoming", user=None, params=params, raw=json.dumps(message),
                        headers={"Content-Type": "text/plain; charset=UTF-8"})

        status, answer = post(signed.confirmation())
        self.assertEqual((status, answer), (200, {"confirmed": True}))
        self.assertTrue(fetch.urls[-1].startswith("https://sns.eu-central-1.amazonaws.com/?Action=ConfirmSubscription"))
        status, detail = call("GET", f"/api/services/{service['id']}")
        self.assertEqual(detail["keys"][0]["topic"], signed.TOPIC)

        alarm = {"AlarmName": "api-5xx", "AlarmArn": "arn:aws:cloudwatch:eu-central-1:123456789012:alarm:api-5xx",
                 "NewStateValue": "ALARM", "NewStateReason": "Threshold crossed", "Region": "EU (Frankfurt)"}
        status, answer = post(signed.notification(json.dumps(alarm), subject='ALARM: "api-5xx"'))
        self.assertEqual(status, 200, answer)
        number = answer["raised"][0]
        status, alert = call("GET", f"/api/alerts/{number}")
        self.assertEqual((alert["summary"], alert["source"], alert["status"]), ("api-5xx", "sns", "triggered"))
        self.assertIn("Threshold crossed", alert["details"])
        # The same alarm again is the same alert; OK closes it.
        self.assertEqual(post(signed.notification(json.dumps(alarm)))[1]["raised"], [number])
        status, answer = post(signed.notification(json.dumps({**alarm, "NewStateValue": "OK"})))
        self.assertEqual(answer["closed"], [number])

        # Another topic, an unsigned or a changed message: refused.
        status, answer = post(signed.notification("x", topic="arn:aws:sns:eu-central-1:123456789012:other"))
        self.assertEqual((status, answer["code"]), (403, "other_topic"))
        status, answer = post({**signed.notification("Disk full"), "Message": "Changed"})
        self.assertEqual((status, answer["code"]), (403, "bad_sns"))
        status, answer = post({"Type": "Notification", "TopicArn": signed.TOPIC, "Message": "x"})
        self.assertEqual((status, answer["code"]), (403, "bad_sns"))

    def test_sns_channel_takes_only_allowed_topics(self):
        topic = "arn:aws:sns:eu-central-1:123456789012:ops"
        with mock.patch.dict(os.environ, {"SNS_TOPICS": topic}):
            status, me = call("GET", "/api/me")
            self.assertEqual((me["channels"]["sns"], me["sns_topics"]), (True, [topic]))
            status, answer = call("POST", "/api/channels", {"name": "Other", "type": "sns", "value": topic.replace("ops", "other")})
            self.assertEqual((status, answer["code"]), (400, "topic_not_allowed"))
            status, answer = call("POST", "/api/channels", {"name": "Bad", "type": "sns", "value": "ops"})
            self.assertEqual(answer["code"], "bad_topic")
            status, channel = call("POST", "/api/channels", {"name": "Ops bus", "type": "sns", "value": topic})
            self.assertEqual((status, channel["value"]), (201, topic))
            status, answer = call("POST", f"/api/channels/{channel['id']}/test")
            self.assertEqual(answer["status"], "sent")
        self.assertEqual(self.sent[-1][:2], ("sns", topic))
        self.assertFalse(call("GET", "/api/me")[1]["channels"]["sns"])

    def test_alert_actions_and_the_link_of_a_notification(self):
        service = self.service()
        status, alert = call("POST", "/api/alerts", {"service": service["id"], "summary": "Manual"})
        self.assertEqual((status, alert["status"]), (201, "triggered"))
        link = oncall.notify.act_link(alert, user=OTHER)
        token = link.rsplit("/", 1)[1]
        status, seen = call("GET", "/api/public/act", user=None, params={"token": token})
        self.assertEqual((status, seen["alert"]["summary"]), (200, "Manual"))
        status, done = call("POST", "/api/public/act", {"token": token, "action": "ack"}, user=None)
        self.assertEqual(done["alert"]["status"], "acked")
        self.assertEqual(done["alert"]["acked_by"], OTHER)
        status, alert = call("POST", f"/api/alerts/{alert['id']}/escalate")
        self.assertEqual(alert["status"], "triggered")
        status, alert = call("POST", f"/api/alerts/{alert['id']}/close")
        self.assertEqual(alert["status"], "closed")
        status, listed = call("GET", "/api/alerts", params={"status": "closed"})
        self.assertEqual([item["id"] for item in listed["items"]], [1])
        status, detail = call("GET", "/api/alerts/1")
        self.assertEqual([item["event"] for item in detail["logs"]], ["closed", "escalate", "acked", "created"])
        self.assertEqual(call("GET", "/api/public/act", user=None, params={"token": "y" * 32})[0], 404)

    def test_contact_method_needs_a_code(self):
        status, method = call("POST", f"/api/users/{ME}/methods", {"type": "email", "value": "pager@example.com"})
        self.assertEqual(status, 201)
        self.assertFalse(method["verified"])
        code = self.sent[-1][2]["body"].split("code: ")[1][:6]
        status, answer = call("POST", f"/api/users/{ME}/methods/{method['id']}/verify", {"code": "000000" if code != "000000" else "111111"})
        self.assertEqual(answer["code"], "bad_code")
        status, answer = call("POST", f"/api/users/{ME}/methods/{method['id']}/verify", {"code": code})
        self.assertEqual(answer, {"verified": True})
        # Nobody else changes them.
        self.assertEqual(call("POST", f"/api/users/{ME}/rules", {"cm": method["id"], "delay": 3}, user=OTHER)[0], 403)
        self.assertEqual(call("POST", f"/api/users/{ME}/rules", {"cm": method["id"], "delay": 3}, user=OTHER, admin=True)[0], 201)

    def test_rotation_schedule_and_calendar(self):
        status, rotation = call("POST", "/api/rotations", {"name": "Primary", "type": "weekly", "length": 1, "start": "2026-01-05T09:00",
                                                          "timezone": "Europe/Berlin", "participants": [OTHER, ME]})
        self.assertEqual(status, 201, rotation)
        status, detail = call("GET", f"/api/rotations/{rotation['id']}")
        self.assertEqual(detail["oncall"], OTHER)
        status, detail = call("POST", f"/api/rotations/{rotation['id']}/active", {"index": 1})
        self.assertEqual(detail["oncall"], ME)
        status, schedule = call("POST", "/api/schedules", {"name": "All day", "timezone": "UTC", "rules": [
            {"target": {"type": "rotation", "id": rotation["id"]}, "days": list(range(7)), "start": "00:00", "end": "00:00"}]})
        self.assertEqual(status, 201, schedule)
        status, override = call("POST", f"/api/schedules/{schedule['id']}/overrides", {
            "type": "replace", "user": OTHER, "replace": ME, "start": "2026-01-06T00:00:00Z", "end": "2026-01-07T00:00:00Z"})
        self.assertEqual(status, 201, override)
        status, detail = call("GET", f"/api/schedules/{schedule['id']}", params={"from": "2026-01-06T00:00:00Z", "days": "2"})
        self.assertEqual(detail["oncall"], [OTHER])
        self.assertEqual([(shift["user"], shift["start"]) for shift in detail["shifts"]],
                         [(OTHER, "2026-01-06T00:00:00Z"), (ME, "2026-01-07T00:00:00Z")])
        status, calendar = call("POST", f"/api/users/{ME}/calendar")
        token = calendar["calendar"].rsplit("/", 1)[1]
        status, feed = call("GET", f"/api/calendar/{token}", user=None)
        self.assertEqual(status, 200)
        self.assertIn("BEGIN:VEVENT", feed)
        self.assertIn("SUMMARY:On call: All day", feed)
        self.assertEqual(call("DELETE", f"/api/rotations/{rotation['id']}")[1]["code"], "in_use")

    def test_heartbeat_ping_sets_the_timer(self):
        service = self.service()
        status, monitor = call("POST", f"/api/services/{service['id']}/heartbeats", {"name": "cron", "interval": 10})
        self.assertEqual((status, monitor["state"]), (201, "inactive"))
        token = monitor["url"].rsplit("/", 1)[1]
        self.assertEqual(call("POST", f"/api/v2/heartbeat/{token}", user=None)[0], 200)
        self.assertEqual(len(self.scheduler.schedules), 1)
        self.assertEqual(call("GET", f"/api/v2/heartbeat/{token}", user=None)[0], 200)
        self.assertEqual(len(self.scheduler.schedules), 1)

    def test_admin_only(self):
        self.assertEqual(call("GET", "/api/admin/messages")[0], 403)
        self.assertEqual(call("GET", "/api/admin/messages", admin=True)[0], 200)

    def test_unauthenticated_page_api_is_refused(self):
        self.assertEqual(call("GET", "/api/services", user=None)[0], 403)


class IngestTest(unittest.TestCase):
    def event(self, body, params=None, content_type="application/json"):
        return {"body": json.dumps(body) if isinstance(body, dict) else body, "queryStringParameters": params,
                "headers": {"Content-Type": content_type}}

    def test_generic_from_a_form(self):
        signals = ingest.parse("generic", self.event("summary=Disk+full&details=%2Fvar&dedup=disk", content_type="application/x-www-form-urlencoded"))
        self.assertEqual(signals, [{"action": "trigger", "summary": "Disk full", "details": "/var", "dedup": "disk"}])

    def test_generic_needs_a_summary(self):
        with self.assertRaises(ingest.BadSignal):
            ingest.parse("generic", self.event({}))

    def test_grafana(self):
        firing = ingest.parse("grafana", self.event({"status": "firing", "title": "[FIRING:1] CPU high", "message": "cpu 95%", "groupKey": "g1"}))
        self.assertEqual(firing[0]["summary"], "CPU high")
        resolved = ingest.parse("grafana", self.event({"status": "resolved", "title": "[RESOLVED] CPU high", "groupKey": "g1"}))
        self.assertEqual((resolved[0]["action"], resolved[0]["dedup"]), ("close", firing[0]["dedup"]))

    def test_alertmanager(self):
        body = {"status": "firing", "groupKey": "{}:{alertname=\"Lag\"}", "commonLabels": {"alertname": "Lag", "severity": "critical"},
                "commonAnnotations": {"description": "replica behind"}, "alerts": [{}, {}]}
        signal = ingest.parse("alertmanager", self.event(body))[0]
        self.assertEqual(signal["summary"], "Lag")
        self.assertIn("severity=critical", signal["details"])
        self.assertIn("2 alerts in the group", signal["details"])

    def test_sns_payloads(self):
        def one(text, subject=None):
            return ingest.sns_signals({"Message": text, **({"Subject": subject} if subject else {})})

        self.assertEqual(one(json.dumps({"AlarmName": "x", "NewStateValue": "INSUFFICIENT_DATA"})), [])
        event = one(json.dumps({"detail-type": "EC2 Instance State-change Notification", "source": "aws.ec2",
                                "resources": ["arn:aws:ec2:eu-central-1:1:instance/i-1"], "detail": {"state": "stopped"}}))[0]
        self.assertEqual(event["summary"], "EC2 Instance State-change Notification: arn:aws:ec2:eu-central-1:1:instance/i-1")
        self.assertIn('"stopped"', event["details"])
        closing = one(json.dumps({"summary": "Queue", "dedup": "q", "action": "close"}))[0]
        self.assertEqual((closing["action"], closing["dedup"]), ("close", "q"))
        text = one("Backup failed\nexit code 2", subject="Backup")[0]
        self.assertEqual((text["summary"], text["details"]), ("Backup", "Backup failed\nexit code 2"))
        self.assertEqual(one("Only a line")[0]["summary"], "Only a line")

    def test_token_from_the_header(self):
        self.assertEqual(ingest.token_of({"headers": {"Authorization": "Bearer abc"}}), "abc")


class SeedTest(unittest.TestCase):
    """The examples of the static demo (seed/seed.json), which the browser
    keeps: the API takes them all, and every reference has its item."""

    def setUp(self):
        fakes.install()
        demo = mock.patch.dict(os.environ, {"DEMO": "true"})
        demo.start()
        self.addCleanup(demo.stop)

    def created(self, path, body, user=ME):
        status, item = call("POST", path, body, user=user, admin=True)
        self.assertEqual(status, 201, (path, body, item))
        return item

    def test_the_api_takes_every_example(self):
        seed = json.loads((Path(__file__).parent.parent / "seed" / "seed.json").read_text(encoding="utf-8").replace("{demo}", ME))
        ids = {}

        def target(item):
            return {"type": item["type"], "id": item["key"] if item["type"] == "user" else ids[item["type"], item["key"]]}

        for user in seed["users"]:
            self.assertEqual(call("GET", "/api/me", user=user["email"])[0], 200)
            base = f"/api/users/{user['email']}"
            methods = [self.created(base + "/methods", method)["id"] for method in user["methods"]]
            for rule in user["rules"]:
                self.created(base + "/rules", {"cm": methods[rule["method"]], "delay": rule["delay"]})
        for item in seed["channels"]:
            ids["channel", item["key"]] = self.created("/api/channels", item)["id"]
        for item in seed["rotations"]:
            self.assertIsInstance(item["start_days"], int)
            ids["rotation", item["key"]] = self.created("/api/rotations", {**item, "start": f"2026-01-05T{item['start_time']}"})["id"]
        for item in seed["schedules"]:
            rules = [{**rule, "target": target(rule["target"])} for rule in item["rules"]]
            ids["schedule", item["key"]] = self.created("/api/schedules", {**item, "rules": rules})["id"]
            for one in item["overrides"]:
                start, end = (store.iso(store.now() + timedelta(hours=one[key])) for key in ("start_hours", "end_hours"))
                self.created(f"/api/schedules/{ids['schedule', item['key']]}/overrides", {**one, "start": start, "end": end})
        for item in seed["policies"]:
            steps = [{**step, "targets": [target(one) for one in step["targets"]]} for step in item["steps"]]
            ids["policy", item["key"]] = self.created("/api/policies", {**item, "steps": steps})["id"]
        for item in seed["services"]:
            service = self.created("/api/services", {**item, "policy": ids["policy", item["policy"]]})["id"]
            ids["service", item["key"]] = service
            for part in ("keys", "heartbeats"):
                for one in item[part]:
                    self.created(f"/api/services/{service}/{part}", one)
        for item in seed["alerts"]:
            self.created("/api/alerts", {**item, "service": ids["service", item["service"]]})
            self.assertIn(item["status"], ("triggered", "acked", "closed"))
            if item["status"] != "triggered":
                self.assertIn(item["by"], [user["email"] for user in seed["users"]])


if __name__ == "__main__":
    unittest.main()
