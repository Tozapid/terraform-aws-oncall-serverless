"""Reset of the public demo: back to a fresh deployment.

- Every item of the table goes: the services, policies, rotations,
  schedules, channels, users' contact methods, alerts and the message log;
  so do the timers of the alerts and heartbeat monitors.
- The examples of seed.json are written again, with times counted from now,
  so the demo always looks current: who is on call follows the rotations
  that began two weeks ago, the overrides are around today, and the alerts
  were raised minutes and hours ago. The one triggered alert walks its
  escalation policy for real; the demo sends nothing and writes into the
  message log what it would have sent.
- The demo user gets the published password back, two-factor authentication
  off, the default language, the administrator role, and is signed out
  everywhere; any other user of Cognito is deleted. The other people of the
  examples exist only in the table.
"""

import json
import logging
import os
from datetime import timedelta
from pathlib import Path

import engine
import store

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Next to the code in the function's zip; in the repository, in seed/.
SEED = next(path for path in (Path(__file__).with_name("seed.json"), Path(__file__).parent.parent / "seed" / "seed.json")
            if path.exists())

_ssm = None
_cognito = None


def handler(event, context):
    owner = os.environ["DEMO_EMAIL"].lower()
    seed = load_seed(owner)
    moment = store.now()
    timers = wipe_timers()
    removed = wipe_table()
    written = write_seed(seed, moment)
    reset_users(owner)
    logger.info("reset: %s items and %s timers removed, %s written", removed, timers, json.dumps(written))
    return {"removed": removed, "timers": timers, **written}


def load_seed(owner):
    return json.loads(SEED.read_text(encoding="utf-8").replace("{demo}", owner))


def wipe_table():
    keys = []
    kwargs = {"ProjectionExpression": "pk, sk"}
    while True:
        page = store.table().scan(**kwargs)
        keys.extend({"pk": item["pk"], "sk": item["sk"]} for item in page.get("Items", []))
        if not page.get("LastEvaluatedKey"):
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    with store.table().batch_writer() as batch:
        for key in keys:
            batch.delete_item(Key=key)
    return len(keys)


def wipe_timers():
    group = store.env("SCHEDULE_GROUP")
    # The timer of the reset shares the group; it deletes itself when it has
    # run, and a reset after a deploy leaves a waiting one alone.
    keep = os.environ.get("RESET_SCHEDULE_NAME", "")
    names = []
    for page in store.scheduler().get_paginator("list_schedules").paginate(GroupName=group):
        names.extend(item["Name"] for item in page.get("Schedules", []) if item["Name"] != keep)
    for name in names:
        store.clear_timer(name)
    return len(names)


def entity(kind, item_id, name, fields, moment):
    stamp = store.iso(moment)
    return {"pk": f"{kind}#{item_id}", "sk": "META", "gsi1pk": kind, "gsi1sk": name.lower() + "#" + item_id,
            "id": item_id, "name": name, "description": fields.pop("description", ""), **fields,
            "created": stamp, "modified": stamp, "by": "seed"}


def write_seed(seed, moment):
    put = store.table().put_item
    ids = {}

    def ref(kind, key):
        return ids[(kind, key)]

    for user in seed["users"]:
        email = user["email"]
        put(Item={"pk": f"USER#{email}", "sk": "PROFILE", "gsi1pk": "USER", "gsi1sk": user["name"].lower() + "#" + email,
                  "email": email, "name": user["name"], "timezone": user.get("timezone", ""), "created": store.iso(moment)})
        method_ids = []
        for method in user.get("methods", []):
            method_id = store.new_id()
            method_ids.append(method_id)
            put(Item={"pk": f"USER#{email}", "sk": f"CM#{method_id}", "id": method_id, "type": method["type"], "name": method["name"],
                      "value": method["value"], "verified": True, "status_updates": bool(method.get("status_updates")),
                      "created": store.iso(moment)})
        for rule in user.get("rules", []):
            rule_id = store.new_id()
            put(Item={"pk": f"USER#{email}", "sk": f"RULE#{rule_id}", "id": rule_id, "cm": method_ids[rule["method"]], "delay": rule["delay"]})

    for channel in seed["channels"]:
        ids[("channel", channel["key"])] = store.new_id()
        put(Item=entity("CHAN", ref("channel", channel["key"]), channel["name"], {"type": channel["type"], "value": channel["value"]}, moment))

    monday = (moment - timedelta(days=moment.weekday())).date()
    for rotation in seed["rotations"]:
        ids[("rotation", rotation["key"])] = store.new_id()
        start = f"{monday + timedelta(days=rotation['start_days'])}T{rotation['start_time']}"
        put(Item=entity("ROT", ref("rotation", rotation["key"]), rotation["name"], {
            "description": rotation.get("description", ""), "type": rotation["type"], "length": rotation["length"], "start": start,
            "timezone": rotation["timezone"], "participants": rotation["participants"], "offset": 0}, moment))

    def target(item):
        if item["type"] == "user":
            return {"type": "user", "id": item["key"]}
        return {"type": item["type"], "id": ref(item["type"], item["key"])}

    for schedule in seed["schedules"]:
        schedule_id = store.new_id()
        ids[("schedule", schedule["key"])] = schedule_id
        rules = [{**rule, "target": target(rule["target"])} for rule in schedule["rules"]]
        put(Item=entity("SCHED", schedule_id, schedule["name"], {"description": schedule.get("description", ""),
                                                                   "timezone": schedule["timezone"], "rules": rules}, moment))
        for override in schedule.get("overrides", []):
            override_id = store.new_id()
            start = moment + timedelta(hours=override["start_hours"])
            end = moment + timedelta(hours=override["end_hours"])
            put(Item={"pk": f"SCHED#{schedule_id}", "sk": f"OVR#{store.iso(end)[:19]}#{override_id}", "id": override_id,
                      "type": override["type"], "user": override["user"], "replace": override.get("replace", ""),
                      "start": store.iso(start), "end": store.iso(end), "by": "seed", "expires": store.epoch(end + timedelta(days=7))})

    for policy in seed["policies"]:
        ids[("policy", policy["key"])] = store.new_id()
        steps = [{"delay": step["delay"], "targets": [target(item) for item in step["targets"]]} for step in policy["steps"]]
        put(Item=entity("POLICY", ref("policy", policy["key"]), policy["name"], {
            "description": policy.get("description", ""), "repeat": policy["repeat"], "steps": steps}, moment))

    heartbeats = {}
    services = {}
    owner = os.environ["DEMO_EMAIL"].lower()
    for service in seed["services"]:
        service_id = store.new_id()
        ids[("service", service["key"])] = service_id
        item = entity("SVC", service_id, service["name"], {"description": service.get("description", ""),
                                                           "policy": ref("policy", service["policy"]), "maintenance_until": ""}, moment)
        put(Item=item)
        services[service["key"]] = item
        if service.get("favorite"):
            put(Item={"pk": f"USER#{owner}", "sk": f"FAV#{service_id}"})
        for key in service.get("keys", []):
            key_id, token = store.new_id(), store.new_token()
            put(Item={"pk": f"SVC#{service_id}", "sk": f"KEY#{key_id}", "id": key_id, "type": key["type"], "name": key["name"],
                      "token": token, "created": store.iso(moment)})
            store.put_token(token, "integration", service=service_id, key=key_id)
        for index, monitor in enumerate(service.get("heartbeats", [])):
            monitor_id, token = store.new_id(), store.new_token()
            heartbeats[f"{service['key']}:{index}"] = monitor_id
            fields = {"pk": f"SVC#{service_id}", "sk": f"HB#{monitor_id}", "id": monitor_id, "name": monitor["name"],
                      "interval": monitor["interval"], "token": token, "state": monitor["state"], "created": store.iso(moment)}
            if monitor["state"] != "inactive":
                fields["last_ping"] = store.iso(moment - timedelta(minutes=monitor["interval"] + 95))
            put(Item=fields)
            store.put_token(token, "heartbeat", service=service_id, heartbeat=monitor_id)

    alerts = 0
    for entry in seed["alerts"]:
        service = services[entry["service"]]
        dedup = entry.get("dedup", "")
        for name, monitor_id in heartbeats.items():
            dedup = dedup.replace("{hb:" + name + "}", monitor_id)
        alert = seed_alert(service, entry, dedup, moment)
        alerts += 1
        if alert.get("status") == "triggered":
            engine.process(int(alert["id"]))
    return {"users": len(seed["users"]), "services": len(seed["services"]), "alerts": alerts}


def seed_alert(service, entry, dedup, moment):
    """An alert raised entry["minutes_ago"], with the log of its escalation as
    the engine would have written it, then acknowledged or closed."""
    alert, _ = store.create_alert(store.plain(service), entry["summary"], entry["details"], source=entry["source"], dedup=dedup)
    number = int(alert["id"])
    raised = moment - timedelta(minutes=entry["minutes_ago"])
    store.table().update_item(
        Key={"pk": store.alert_pk(number), "sk": "META"},
        UpdateExpression="SET created = :c, modified = :c, gsi1sk = :g",
        ExpressionAttributeValues={":c": store.iso(raised), ":g": store.alert_index_key(store.iso(raised), number)},
    )
    for item in store.partition(store.alert_pk(number), "LOG#"):
        store.table().delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
    if entry["status"] == "triggered":
        log(number, raised, "created", f"Created via {entry['source']}")
        return store.get_alert(number)
    log(number, raised, "created", f"Created via {entry['source']}")
    log(number, raised, "escalated", f"Step 1: {entry['by']}", step=1)
    log(number, raised + timedelta(seconds=2), "notified", f"{entry['by']} by Email (email): demo", user=entry["by"])
    acked = raised + timedelta(minutes=3)
    alert = store.get_alert(number)
    store.update_alert_status(alert, "acked", by=entry["by"])
    fix_time(number, "acked", acked)
    if entry["status"] == "closed":
        closed = raised + timedelta(minutes=min(entry["minutes_ago"] - 1, 40))
        store.update_alert_status(store.get_alert(number), "closed", by=entry["by"])
        fix_time(number, "closed", closed)
    return store.get_alert(number)


def log(number, moment, event, message, **extra):
    item = {"pk": store.alert_pk(number), "sk": f"LOG#{store.iso(moment)}#{store.new_id()[:8]}", "at": store.iso(moment),
            "event": event, "message": message, **extra}
    store.table().put_item(Item=item)


def fix_time(number, event, moment):
    """Moves the log line and the time of an acknowledgement or close back to
    when the example says it happened."""
    for item in store.partition(store.alert_pk(number), "LOG#"):
        if item.get("event") == event and item["at"] > store.iso(moment):
            store.table().delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
            item.update({"sk": f"LOG#{store.iso(moment)}#{item['sk'][-8:]}", "at": store.iso(moment)})
            store.table().put_item(Item=item)
    store.table().update_item(Key={"pk": store.alert_pk(number), "sk": "META"},
                              UpdateExpression=f"SET {event} = :t, modified = :t", ExpressionAttributeValues={":t": store.iso(moment)})


# Cognito -------------------------------------------------------------------------

def cognito():
    global _cognito
    if _cognito is None:
        import boto3

        _cognito = boto3.client("cognito-idp")
    return _cognito


def demo_password():
    global _ssm
    if _ssm is None:
        import boto3

        _ssm = boto3.client("ssm")
    return _ssm.get_parameter(Name=os.environ["DEMO_PASSWORD_PARAMETER"], WithDecryption=True)["Parameter"]["Value"]


def reset_users(owner):
    pool = os.environ["USER_POOL_ID"]
    found = False
    for page in cognito().get_paginator("list_users").paginate(UserPoolId=pool):
        for user in page.get("Users", []):
            email = next((attr["Value"].lower() for attr in user.get("Attributes", []) if attr["Name"] == "email"), user["Username"])
            if email == owner:
                found = True
                continue
            cognito().admin_delete_user(UserPoolId=pool, Username=user["Username"])
    if not found:
        cognito().admin_create_user(UserPoolId=pool, Username=owner, MessageAction="SUPPRESS",
                                    UserAttributes=[{"Name": "email", "Value": owner}, {"Name": "email_verified", "Value": "true"}])
    cognito().admin_set_user_password(UserPoolId=pool, Username=owner, Password=demo_password(), Permanent=True)
    cognito().admin_enable_user(UserPoolId=pool, Username=owner)
    cognito().admin_set_user_mfa_preference(UserPoolId=pool, Username=owner,
                                            SoftwareTokenMfaSettings={"Enabled": False, "PreferredMfa": False})
    try:
        cognito().admin_delete_user_attributes(UserPoolId=pool, Username=owner, UserAttributeNames=["locale"])
    except Exception:
        logger.info("no language to take back")
    cognito().admin_add_user_to_group(UserPoolId=pool, Username=owner, GroupName=os.environ.get("ADMIN_GROUP", "admins"))
    cognito().admin_user_global_sign_out(UserPoolId=pool, Username=owner)

