"""On-call API.

The page calls /api/... through API Gateway with a Cognito token. Every user
may change the services, escalation policies, rotations, schedules and
channels, as in GoAlert; a user changes their own contact methods and
notification rules, an administrator anybody's. Administrators, members of
the Cognito group ADMIN_GROUP, also manage the accounts and read the message
log.

Without a token, each with a secret of its own (apigateway.tf):
  /api/v2/<kind>/incoming       the integration keys (ingest.py);
  /api/v2/heartbeat/<token>     the heartbeat monitors;
  /api/public/act               the links of the notifications: what the
                                alert is, acknowledge, close;
  /api/calendar/<token>.ics     a user's shifts as a calendar subscription.

The items are described in store.py, who is on call in oncall_time.py, the
escalations in engine.py.
"""

import html.parser
import json
import logging
import os
import re
import secrets
import string
import time
import urllib.request
from datetime import timedelta
from urllib.parse import unquote

import notify
import oncall_time
import store
from store import ApiError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

BODY_MAX = 200_000
NAME_MAX = 100
DESCRIPTION_MAX = 2000
SUMMARY_MAX = 200
DETAILS_MAX = 6000
STEPS_MAX = 20
TARGETS_MAX = 20
PARTICIPANTS_MAX = 100
RULES_MAX = 50
METHODS_MAX = 20
NOTIFY_RULES_MAX = 30
KEYS_MAX = 20
HEARTBEATS_MAX = 20
ALERTS_PAGE = 50
OPEN_ALERTS_MAX = 2000
CODE_MINUTES = 15
CODE_WAIT_SECONDS = 60
SHIFT_DAYS_MAX = 62
CALENDAR_DAYS = 60
PASSWORD_SYMBOLS = "!@#%&*-_=+"

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
ID_RE = re.compile(r"^[0-9a-f]{12}$")
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")
CHAT_RE = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$")
CLOCK_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
LOCAL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
ZONE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$")
TARGET_TYPES = ("user", "rotation", "schedule", "channel")
METHOD_NAMES = {"email": "Email", "sms": "SMS", "voice": "Voice call", "telegram": "Telegram", "webhook": "Webhook"}


def error(status, code, message, detail=""):
    return ApiError(status, code, message, detail)


# Entry -----------------------------------------------------------------------

def handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    parts = [unquote(part) for part in (event.get("rawPath") or "/").split("/") if part]
    try:
        if parts[:1] != ["api"]:
            raise error(404, "not_found", "Not found")
        if parts[1:2] == ["v2"]:
            result = integration(method, parts[2:], event)
        elif parts[1:2] == ["public"]:
            result = public_route(method, parts[2:], event)
        elif parts[1:2] == ["calendar"]:
            result = calendar_feed(parts[2:])
        else:
            result = route(method, parts[1:], event, actor(event))
    except ApiError as exc:
        result = response(exc.status, {"error": exc.message, "code": exc.code, **({"detail": exc.detail} if exc.detail else {})})
    except json.JSONDecodeError:
        result = response(400, {"error": "Invalid JSON", "code": "bad_json"})
    except Exception as exc:
        if store.conditional_failed(exc):
            result = response(409, {"error": "It has changed meanwhile. Reload and try again.", "code": "changed"})
        elif store.error_code(exc) == "UserNotFoundException":
            result = response(404, {"error": "No such user", "code": "user_not_found"})
        else:
            logger.exception("unhandled")
            result = response(500, {"error": "Internal error", "code": "internal"})
    arm_reset(method, result["statusCode"])
    logger.info("%s %s -> %s", method, event.get("rawPath"), result["statusCode"])
    return result


def route(method, parts, event, me):
    params = event.get("queryStringParameters") or {}
    head = parts[:1]
    if parts == ["me"] and method == "GET":
        return response(200, me_info(me, event))
    if parts == ["me"] and method == "PUT":
        return response(200, save_profile(me, body_json(event)))
    if parts == ["version"] and method == "GET":
        return response(200, version_info())
    if parts == ["oncall"] and method == "GET":
        return response(200, {"items": oncall_now()})
    if head == ["admin"]:
        if not is_admin(event):
            raise error(403, "admin_only", "Administrators only")
        return admin_route(method, parts[1:], params, event, me)
    if head == ["users"]:
        return users_route(method, parts[1:], event, me)
    if head == ["favorites"] and len(parts) == 2 and method in ("PUT", "DELETE"):
        return favorite(me, parts[1], method == "PUT")
    if head == ["alerts"]:
        return alerts_route(method, parts[1:], params, event, me)
    if head == ["services"]:
        return services_route(method, parts[1:], event, me)
    if head == ["policies"]:
        return entity_route("policy", method, parts[1:], event, me)
    if head == ["rotations"]:
        if len(parts) == 3 and parts[2] == "active" and method == "POST":
            return response(200, make_active(parts[1], body_json(event)))
        return entity_route("rotation", method, parts[1:], event, me)
    if head == ["schedules"]:
        if len(parts) >= 3 and parts[2] == "overrides":
            return overrides_route(method, parts[1], parts[3:], event, me)
        if len(parts) == 2 and method == "GET":
            return response(200, schedule_detail(parts[1], params))
        return entity_route("schedule", method, parts[1:], event, me)
    if head == ["channels"]:
        if len(parts) == 3 and parts[2] == "test" and method == "POST":
            return response(200, test_channel(parts[1]))
        return entity_route("channel", method, parts[1:], event, me)
    raise error(404, "not_found", "Not found")


# Me and the users --------------------------------------------------------------

def me_info(me, event):
    profile = ensure_profile(me)
    return {
        "email": me,
        "name": profile.get("name", ""),
        "timezone": profile.get("timezone", ""),
        "admin": is_admin(event),
        "demo": store.demo(),
        "channels": {kind: notify.offered(kind) for kind in notify.TYPES},
        "sns_topics": notify.sns_topics(),
        "favorites": favorites(me),
    }


def ensure_profile(email, name=""):
    profile = store.user_profile(email)
    if profile:
        return store.plain(profile)
    item = profile_item(email, name or email.split("@")[0], "")
    try:
        store.table().put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
    except Exception as exc:
        if not store.conditional_failed(exc):
            raise
        return store.plain(store.user_profile(email))
    # Their sign-in address is a verified contact method from the start.
    method_id = store.new_id()
    store.table().put_item(Item={"pk": f"USER#{email}", "sk": f"CM#{method_id}", "id": method_id, "type": "email",
                                 "name": "Sign-in email", "value": email, "verified": True, "status_updates": False,
                                 "created": store.iso()})
    rule_id = store.new_id()
    store.table().put_item(Item={"pk": f"USER#{email}", "sk": f"RULE#{rule_id}", "id": rule_id, "cm": method_id, "delay": 0})
    return store.plain(item)


def profile_item(email, name, zone):
    return {"pk": f"USER#{email}", "sk": "PROFILE", "gsi1pk": "USER", "gsi1sk": name.lower() + "#" + email,
            "email": email, "name": name, "timezone": zone, "created": store.iso()}


def save_profile(me, payload):
    profile = ensure_profile(me)
    name = clean_name(payload.get("name", profile.get("name")), "name")
    zone = payload.get("timezone", profile.get("timezone", ""))
    zone = clean_zone(zone) if zone else ""
    store.table().update_item(
        Key={"pk": f"USER#{me}", "sk": "PROFILE"},
        UpdateExpression="SET #n = :n, timezone = :z, gsi1sk = :g",
        ExpressionAttributeNames={"#n": "name"},
        ExpressionAttributeValues={":n": name, ":z": zone, ":g": name.lower() + "#" + me},
    )
    return {"email": me, "name": name, "timezone": zone}


def user_list():
    return [{"email": item["email"], "name": item.get("name", "")} for item in store.plain(store.listing("USER"))]


def known_user(email):
    email = clean_email(email)
    if not store.user_profile(email):
        raise error(400, "unknown_user", "No such user", email)
    return email


def users_route(method, parts, event, me):
    if not parts and method == "GET":
        return response(200, {"items": user_list()})
    if not parts:
        raise error(404, "not_found", "Not found")
    email = clean_email(parts[0])
    rest = parts[1:]
    if not rest and method == "GET":
        return response(200, user_detail(email, me, is_admin(event)))
    own = email == me
    if not (own or is_admin(event)):
        raise error(403, "not_yours", "Only the user or an administrator may change this")
    if not store.user_profile(email):
        raise error(404, "user_not_found", "No such user")
    if rest == ["methods"] and method == "POST":
        return response(201, create_method(email, body_json(event)))
    if len(rest) == 2 and rest[0] == "methods" and method == "PUT":
        return response(200, update_method(email, rest[1], body_json(event)))
    if len(rest) == 2 and rest[0] == "methods" and method == "DELETE":
        return response(200, delete_method(email, rest[1]))
    if len(rest) == 3 and rest[0] == "methods" and rest[2] == "code" and method == "POST":
        return response(200, send_code(email, rest[1]))
    if len(rest) == 3 and rest[0] == "methods" and rest[2] == "verify" and method == "POST":
        return response(200, verify_method(email, rest[1], body_json(event)))
    if len(rest) == 3 and rest[0] == "methods" and rest[2] == "test" and method == "POST":
        return response(200, test_method(email, rest[1]))
    if rest == ["rules"] and method == "POST":
        return response(201, create_rule(email, body_json(event)))
    if len(rest) == 2 and rest[0] == "rules" and method == "DELETE":
        store.table().delete_item(Key={"pk": f"USER#{email}", "sk": f"RULE#{clean_id(rest[1])}"})
        return response(200, {"deleted": rest[1]})
    if rest == ["calendar"] and method == "POST":
        if not own:
            raise error(403, "not_yours", "Only the user or an administrator may change this")
        return response(200, new_calendar(email))
    raise error(404, "not_found", "Not found")


def user_items(email):
    return store.plain(store.partition(f"USER#{email}"))


def user_detail(email, me, admin):
    items = user_items(email)
    profile = next((item for item in items if item["sk"] == "PROFILE"), None)
    if not profile:
        raise error(404, "user_not_found", "No such user")
    see = email == me or admin
    methods = [public_method(item, see) for item in items if item["sk"].startswith("CM#")]
    methods.sort(key=lambda item: item.get("created", ""))
    rules = [store.public(item) for item in items if item["sk"].startswith("RULE#")]
    rules.sort(key=lambda item: (item.get("delay", 0), item["id"]))
    detail = {
        "email": email,
        "name": profile.get("name", ""),
        "timezone": profile.get("timezone", ""),
        "methods": methods,
        "rules": rules if see else [],
        "editable": see,
        "oncall": user_oncall(email),
    }
    if email == me and profile.get("calendar"):
        detail["calendar"] = calendar_url(profile["calendar"])
    return detail


def public_method(item, see):
    method = store.public(item, ("pk", "sk", "code_hash", "code_expires", "code_sent"))
    if not see:
        method["value"] = store.mask(method["type"], method["value"]) if method["type"] != "email" else "•••"
    return method


def user_oncall(email):
    """Where a user is: on call now, the rotations they are in, the policies
    that reach them."""
    moment = store.now()
    rotations = store.plain(store.listing("ROT"))
    schedules = store.plain(store.listing("SCHED"))
    policies = store.plain(store.listing("POLICY"))
    in_rotations = [{"id": item["id"], "name": item["name"], "now": oncall_time.rotation_oncall(item, moment) == email}
                    for item in rotations if email in (item.get("participants") or [])]
    now_schedules = []
    for schedule in schedules:
        users = oncall_time.schedule_oncall(schedule, {item["id"]: item for item in rotations}, store.plain(store.overrides(schedule["id"])), moment)
        if email in users:
            now_schedules.append({"id": schedule["id"], "name": schedule["name"]})
    rotation_ids = {item["id"] for item in in_rotations}
    schedule_ids = {item["id"] for item in schedules if any(
        (rule.get("target") or {}).get("id") in rotation_ids | {email} for rule in schedule.get("rules") or [])}
    reach = []
    for policy in policies:
        for target in (target for step in policy.get("steps") or [] for target in step.get("targets") or []):
            if (target.get("type") == "user" and target.get("id") == email) or target.get("id") in rotation_ids | schedule_ids:
                reach.append({"id": policy["id"], "name": policy["name"]})
                break
    return {"schedules": now_schedules, "rotations": in_rotations, "policies": reach,
            "now": bool(now_schedules) or any(item["now"] for item in in_rotations)}


def oncall_now():
    """Everybody on call now and by what."""
    moment = store.now()
    rotations = {item["id"]: item for item in store.plain(store.listing("ROT"))}
    names = {item["email"]: item.get("name", "") for item in user_list()}
    found = {}
    for rotation in rotations.values():
        user = oncall_time.rotation_oncall(rotation, moment)
        if user:
            found.setdefault(user, {"rotations": [], "schedules": []})["rotations"].append({"id": rotation["id"], "name": rotation["name"]})
    for schedule in store.plain(store.listing("SCHED")):
        for user in oncall_time.schedule_oncall(schedule, rotations, store.plain(store.overrides(schedule["id"])), moment):
            found.setdefault(user, {"rotations": [], "schedules": []})["schedules"].append({"id": schedule["id"], "name": schedule["name"]})
    return [{"email": user, "name": names.get(user, ""), **where} for user, where in sorted(found.items())]


# Contact methods and notification rules ------------------------------------------

def clean_method_value(kind, value):
    value = str(value or "").strip()
    if kind == "email":
        return clean_email(value)
    if kind == "sns":
        import sns_message

        if not sns_message.TOPIC_RE.match(value):
            raise error(400, "bad_topic", "The ARN of an SNS topic is needed, such as arn:aws:sns:eu-central-1:123456789012:alerts")
        if not store.demo() and value not in notify.sns_topics():
            raise error(400, "topic_not_allowed", "This site may not publish to that topic; add it to sns_topic_arns", value)
        return value
    if kind in ("sms", "voice"):
        value = re.sub(r"[\s()\-.]", "", value)
        if not PHONE_RE.fullmatch(value):
            raise error(400, "bad_phone", "A phone number in international format, such as +491701234567")
        return value
    if kind == "telegram":
        if not CHAT_RE.fullmatch(value):
            raise error(400, "bad_chat", "A Telegram chat id (digits) or @channel name")
        return value
    return clean_url(value)


def clean_url(value):
    value = str(value or "").strip()
    if not value.startswith("https://") or len(value) > 2000 or any(ch.isspace() for ch in value):
        raise error(400, "bad_url", "An https:// address is needed")
    return value


def method_item(email, method_id):
    item = store.get(f"USER#{email}", f"CM#{clean_id(method_id)}")
    if not item:
        raise error(404, "method_not_found", "No such contact method")
    return item


def create_method(email, payload):
    kind = payload.get("type")
    if kind not in notify.USER_TYPES or not notify.offered(kind):
        raise error(400, "bad_method_type", "This kind of contact method is not offered here")
    if len([item for item in user_items(email) if item["sk"].startswith("CM#")]) >= METHODS_MAX:
        raise error(400, "too_many", "Too many items; delete one first")
    value = clean_method_value(kind, payload.get("value"))
    method_id = store.new_id()
    # A webhook needs no code; the sign-in email is the user's own.
    verified = store.demo() or kind == "webhook" or (kind == "email" and value == email)
    item = {"pk": f"USER#{email}", "sk": f"CM#{method_id}", "id": method_id, "type": kind,
            "name": clean_name(payload.get("name") or METHOD_NAMES[kind], "name"),
            "value": value, "verified": verified, "status_updates": bool(payload.get("status_updates")), "created": store.iso()}
    store.table().put_item(Item=item)
    result = public_method(item, True)
    if not verified:
        result["code"] = send_code(email, method_id)
    return result


def update_method(email, method_id, payload):
    item = method_item(email, method_id)
    if "name" in payload:
        item["name"] = clean_name(payload["name"], "name")
    if "status_updates" in payload:
        item["status_updates"] = clean_flag(payload["status_updates"])
    if "disabled" in payload:
        item["disabled"] = clean_flag(payload["disabled"])
    store.table().put_item(Item=item)
    return public_method(item, True)


def delete_method(email, method_id):
    method_item(email, method_id)
    with store.table().batch_writer() as batch:
        batch.delete_item(Key={"pk": f"USER#{email}", "sk": f"CM#{method_id}"})
        for rule in user_items(email):
            if rule["sk"].startswith("RULE#") and rule.get("cm") == method_id:
                batch.delete_item(Key={"pk": rule["pk"], "sk": rule["sk"]})
    return {"deleted": method_id}


def code_hash(email, method_id, code):
    import hashlib

    return hashlib.sha256(f"{email}|{method_id}|{code}".encode("utf-8")).hexdigest()


def send_code(email, method_id):
    item = method_item(email, method_id)
    if item.get("verified"):
        return {"sent": False, "verified": True}
    if item.get("code_sent") and time.time() - float(item["code_sent"]) < CODE_WAIT_SECONDS:
        raise error(429, "wait", "Wait a minute before the next code")
    code = f"{secrets.randbelow(1_000_000):06d}"
    store.table().update_item(
        Key={"pk": item["pk"], "sk": item["sk"]},
        UpdateExpression="SET code_hash = :h, code_expires = :e, code_sent = :s",
        ExpressionAttributeValues={":h": code_hash(email, method_id, code), ":e": int(time.time()) + CODE_MINUTES * 60, ":s": int(time.time())},
    )
    text = f"Your on-call verification code: {code}. It works for {CODE_MINUTES} minutes."
    status, problem = notify.send(item["type"], item["value"], notify.plain_message("verify", text), user=email)
    if status not in ("sent", "demo"):
        raise error(502, "not_sent", "The message was not sent", problem)
    return {"sent": True}


def verify_method(email, method_id, payload):
    item = method_item(email, method_id)
    code = str(payload.get("code") or "").strip()
    if not item.get("code_hash") or int(item.get("code_expires") or 0) < time.time():
        raise error(400, "code_expired", "The code has expired; send a new one")
    if not secrets.compare_digest(item["code_hash"], code_hash(email, method_id, code)):
        raise error(400, "bad_code", "Wrong code")
    store.table().update_item(
        Key={"pk": item["pk"], "sk": item["sk"]},
        UpdateExpression="SET verified = :t REMOVE code_hash, code_expires",
        ExpressionAttributeValues={":t": True},
    )
    return {"verified": True}


def test_method(email, method_id):
    item = method_item(email, method_id)
    if not item.get("verified"):
        raise error(400, "not_verified", "Verify the contact method first")
    if item.get("code_sent") and time.time() - float(item["code_sent"]) < CODE_WAIT_SECONDS:
        raise error(429, "wait", "Wait a minute before the next code")
    store.table().update_item(Key={"pk": item["pk"], "sk": item["sk"]}, UpdateExpression="SET code_sent = :s",
                              ExpressionAttributeValues={":s": int(time.time())})
    status, problem = notify.send(item["type"], item["value"], notify.plain_message("test", f"Test message from {store.site_url()}: this contact method works."), user=email)
    return {"status": status, "error": problem}


def create_rule(email, payload):
    method_id = clean_id(payload.get("cm"))
    method_item(email, method_id)
    delay = clean_int(payload.get("delay", 0), 0, 1440, "delay")
    rules = [item for item in user_items(email) if item["sk"].startswith("RULE#")]
    if len(rules) >= NOTIFY_RULES_MAX:
        raise error(400, "too_many", "Too many items; delete one first")
    if any(rule.get("cm") == method_id and int(rule.get("delay", 0)) == delay for rule in rules):
        raise error(409, "exists", "Such a rule is already there")
    rule_id = store.new_id()
    item = {"pk": f"USER#{email}", "sk": f"RULE#{rule_id}", "id": rule_id, "cm": method_id, "delay": delay}
    store.table().put_item(Item=item)
    return store.public(item)


def favorites(me):
    return [item["sk"][4:] for item in store.partition(f"USER#{me}", "FAV#")]


def favorite(me, service_id, on):
    service_id = clean_id(service_id)
    key = {"pk": f"USER#{me}", "sk": f"FAV#{service_id}"}
    if on:
        store.table().put_item(Item=key)
    else:
        store.table().delete_item(Key=key)
    return response(200, {"favorites": favorites(me)})


# Calendars ---------------------------------------------------------------------

def calendar_url(token):
    return f"{store.site_url()}/api/calendar/{token}.ics"


def new_calendar(email):
    profile = store.user_profile(email)
    store.drop_token(profile.get("calendar"))
    token = store.new_token()
    store.put_token(token, "calendar", user=email)
    store.table().update_item(Key={"pk": f"USER#{email}", "sk": "PROFILE"}, UpdateExpression="SET calendar = :c",
                              ExpressionAttributeValues={":c": token})
    return {"calendar": calendar_url(token)}


def user_shifts(email, start, end):
    rotations = {item["id"]: item for item in store.plain(store.listing("ROT"))}
    shifts = []
    for schedule in store.plain(store.listing("SCHED")):
        for shift in oncall_time.schedule_shifts(schedule, rotations, store.plain(store.overrides(schedule["id"])), start, end):
            if shift["user"] == email:
                shifts.append({**shift, "schedule": schedule["name"], "schedule_id": schedule["id"]})
    shifts.sort(key=lambda shift: shift["start"])
    return shifts


def calendar_feed(parts):
    token = parts[0][:-4] if len(parts) == 1 and parts[0].endswith(".ics") else ""
    found = store.get_token(token, "calendar")
    if not found:
        raise error(404, "not_found", "Not found")
    moment = store.now()
    shifts = user_shifts(found["user"], moment - timedelta(days=7), moment + timedelta(days=CALENDAR_DAYS))
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//oncall-serverless//EN", "CALSCALE:GREGORIAN",
             "X-WR-CALNAME:On call", "REFRESH-INTERVAL;VALUE=DURATION:PT1H"]
    for shift in shifts:
        uid = store.short_hash(f"{shift['schedule_id']}|{shift['start']}|{found['user']}")
        lines += ["BEGIN:VEVENT", f"UID:{uid}@oncall", f"DTSTAMP:{stamp}",
                  f"DTSTART:{ics_time(shift['start'])}", f"DTEND:{ics_time(shift['end'])}",
                  "SUMMARY:" + ics_text(f"On call: {shift['schedule']}"), "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return {"statusCode": 200, "headers": {"content-type": "text/calendar; charset=utf-8", "cache-control": "no-store"},
            "body": "\r\n".join(lines) + "\r\n"}


def ics_time(value):
    return store.parse(value).strftime("%Y%m%dT%H%M%SZ")


def ics_text(value):
    return str(value).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


# Alerts ------------------------------------------------------------------------

def alerts_route(method, parts, params, event, me):
    if not parts and method == "GET":
        return response(200, list_alerts(params))
    if not parts and method == "POST":
        return response(201, raise_alert(body_json(event), me))
    if parts == ["bulk"] and method == "POST":
        payload = body_json(event)
        ids = payload.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
            raise error(400, "bad_ids", "Pick up to 100 alerts")
        done = [act_on_alert(clean_number(number), payload.get("action"), me) for number in ids]
        return response(200, {"items": [store.public(item) for item in done if item]})
    if not parts:
        raise error(404, "not_found", "Not found")
    number = clean_number(parts[0])
    if len(parts) == 1 and method == "GET":
        return response(200, alert_detail(number))
    if len(parts) == 2 and method == "POST":
        alert = act_on_alert(number, parts[1], me)
        return response(200, store.public(alert or store.get_alert(number)))
    raise error(404, "not_found", "Not found")


def list_alerts(params):
    """Open alerts all at once, newest first; closed ones a page at a time."""
    from boto3.dynamodb.conditions import Attr, Key

    if params.get("status") != "closed":
        items = store.query_all(IndexName="gsi1", KeyConditionExpression=Key("gsi1pk").eq("ALERT#open"), ScanIndexForward=False)
        items = [store.public(item, ("pk", "sk", "gsi1pk", "gsi1sk", "expires", "version", "esc", "notified", "dedup_pk", "timer"))
                 for item in items[:OPEN_ALERTS_MAX]]
        return {"items": items, "cursor": None}
    kwargs = {"IndexName": "gsi1", "KeyConditionExpression": Key("gsi1pk").eq("ALERT#closed"), "ScanIndexForward": False, "Limit": ALERTS_PAGE}
    if params.get("service"):
        kwargs["FilterExpression"] = Attr("service").eq(clean_id(params["service"]))
    start = store.decode_cursor(params.get("cursor"), ("pk", "sk", "gsi1pk", "gsi1sk"))
    if start:
        kwargs["ExclusiveStartKey"] = start
    page = store.table().query(**kwargs)
    items = [store.public(item, ("pk", "sk", "gsi1pk", "gsi1sk", "expires", "version", "esc", "notified", "dedup_pk", "timer"))
             for item in page.get("Items", [])]
    return {"items": items, "cursor": store.encode_cursor(page.get("LastEvaluatedKey"))}


def raise_alert(payload, me):
    service = entity_or_404("service", payload.get("service"))
    summary = clean_line(payload.get("summary"), SUMMARY_MAX, "summary")
    details = clean_text(payload.get("details"), DETAILS_MAX)
    alert, _ = store.create_alert(store.plain(service), summary, details, source="manual", dedup="manual:" + store.new_id(), by=me)
    store.start_engine({"alert": int(alert["id"])})
    return store.public(alert)


def act_on_alert(number, action, me, via=""):
    alert = store.get_alert(number)
    if not alert:
        raise error(404, "alert_not_found", "No such alert")
    if action in ("ack", "close"):
        status = "acked" if action == "ack" else "closed"
        updated = store.update_alert_status(alert, status, by=me, via=via)
        if updated:
            store.start_engine({"alert": number, "update": status, "by": me})
        return updated
    if action == "escalate":
        if alert.get("status") == "closed":
            raise error(400, "closed", "The alert is closed")
        if alert.get("status") == "acked":
            store.table().update_item(
                Key={"pk": store.alert_pk(number), "sk": "META"},
                UpdateExpression="SET #s = :t, modified = :m REMOVE acked_by, acked",
                ConditionExpression="#s = :a",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":t": "triggered", ":a": "acked", ":m": store.iso()},
            )
        store.alert_log(number, "escalate", f"Escalated by {me}" if me else "Escalated", who=me)
        store.start_engine({"alert": number, "escalate": True})
        return store.get_alert(number)
    raise error(400, "bad_action", "The action is ack, close or escalate")


def alert_detail(number):
    alert = store.get_alert(number)
    if not alert:
        raise error(404, "alert_not_found", "No such alert")
    alert = store.plain(alert)
    logs = [store.public(item) for item in store.plain(store.partition(store.alert_pk(number), "LOG#"))]
    logs.sort(key=lambda item: item["at"], reverse=True)
    service = store.entity("SVC", alert.get("service"))
    policy = service and store.entity("POLICY", service.get("policy"))
    esc = alert.get("esc") or {}
    detail = store.public(alert, ("pk", "sk", "gsi1pk", "gsi1sk", "expires", "version", "esc", "dedup_pk", "timer", "notified"))
    detail.update({
        "logs": logs,
        "policy": {"id": policy["id"], "name": policy["name"], "steps": len(policy.get("steps") or [])} if policy else None,
        "escalation": {"step": esc.get("step", 0) + 1, "round": esc.get("cycle", 0) + 1, "started": esc.get("started"),
                       "users": esc.get("users", []), "done": esc.get("done", False)} if esc.get("started") else None,
        "next": alert_next(alert),
    })
    return detail


def alert_next(alert):
    """When the timer of the alert fires, from its name."""
    timer = alert.get("timer") or ""
    if alert.get("status") != "triggered" or "-" not in timer:
        return None
    try:
        from datetime import datetime, timezone

        return store.iso(datetime.fromtimestamp(int(timer.rsplit("-", 1)[1]), tz=timezone.utc))
    except ValueError:
        return None


# Services ----------------------------------------------------------------------

def services_route(method, parts, event, me):
    if not parts and method == "GET":
        return response(200, {"items": service_list(me)})
    if len(parts) == 1 and method == "GET":
        return response(200, service_detail(parts[0], me))
    if len(parts) == 1 and method == "DELETE":
        return response(200, delete_service(parts[0]))
    if len(parts) <= 1:
        return entity_route("service", method, parts, event, me)
    service = entity_or_404("service", parts[0])
    rest = parts[1:]
    payload = body_json(event)
    if rest == ["keys"] and method == "POST":
        return response(201, create_key(service, payload))
    if len(rest) == 2 and rest[0] == "keys" and method == "DELETE":
        return response(200, delete_key(service, rest[1]))
    if rest == ["heartbeats"] and method == "POST":
        return response(201, create_heartbeat(service, payload))
    if len(rest) == 2 and rest[0] == "heartbeats" and method == "PUT":
        return response(200, update_heartbeat(service, rest[1], payload))
    if len(rest) == 2 and rest[0] == "heartbeats" and method == "DELETE":
        return response(200, delete_heartbeat(service, rest[1]))
    if rest == ["maintenance"] and method == "PUT":
        return response(200, maintenance(service, payload, me))
    raise error(404, "not_found", "Not found")


def service_list(me):
    services = store.plain(store.listing("SVC"))
    policies = {item["id"]: item["name"] for item in store.plain(store.listing("POLICY"))}
    from boto3.dynamodb.conditions import Key

    open_alerts = store.query_all(IndexName="gsi1", KeyConditionExpression=Key("gsi1pk").eq("ALERT#open"),
                                  ProjectionExpression="service, #s", ExpressionAttributeNames={"#s": "status"})
    counts = {}
    for alert in open_alerts:
        count = counts.setdefault(alert["service"], {"triggered": 0, "acked": 0})
        count[alert["status"]] = count.get(alert["status"], 0) + 1
    favs = set(favorites(me))
    return [{**store.public(item), "policy_name": policies.get(item.get("policy"), ""), "alerts": counts.get(item["id"], {"triggered": 0, "acked": 0}),
             "favorite": item["id"] in favs} for item in services]


def key_url(key):
    path = {"generic": "generic", "grafana": "grafana", "alertmanager": "prometheusalertmanager", "sns": "sns"}[key["type"]]
    return f"{store.site_url()}/api/v2/{path}/incoming?token={key['token']}"


def heartbeat_url(monitor):
    return f"{store.site_url()}/api/v2/heartbeat/{monitor['token']}"


def service_detail(service_id, me):
    service = store.plain(entity_or_404("service", service_id))
    items = store.plain(store.partition(f"SVC#{service['id']}"))
    keys = [{**store.public(item), "url": key_url(item)} for item in items if item["sk"].startswith("KEY#")]
    monitors = [{**store.public(item, ("pk", "sk", "timer")), "url": heartbeat_url(item)} for item in items if item["sk"].startswith("HB#")]
    policy = store.entity("POLICY", service.get("policy"))
    steps = []
    moment = store.now()
    if policy:
        for index, step in enumerate(store.plain(policy.get("steps") or [])):
            users = []
            for target in step.get("targets") or []:
                users.extend(store.oncall_of(target, moment))
            steps.append({"step": index + 1, "delay": step.get("delay"), "users": list(dict.fromkeys(users)),
                          "targets": describe_targets(step.get("targets") or [])})
    return {**store.public(service), "keys": sorted(keys, key=lambda key: key.get("created", "")),
            "heartbeats": sorted(monitors, key=lambda monitor: monitor.get("created", "")),
            "policy_name": policy["name"] if policy else "", "oncall": steps, "favorite": service["id"] in favorites(me)}


def create_key(service, payload):
    kind = payload.get("type")
    if kind not in ("generic", "grafana", "alertmanager", "sns"):
        raise error(400, "bad_key_type", "The type is generic, grafana, alertmanager or sns")
    if len(store.partition(f"SVC#{service['id']}", "KEY#")) >= KEYS_MAX:
        raise error(400, "too_many", "Too many items; delete one first")
    key_id, token = store.new_id(), store.new_token()
    item = {"pk": f"SVC#{service['id']}", "sk": f"KEY#{key_id}", "id": key_id, "type": kind,
            "name": clean_name(payload.get("name"), "name"), "token": token, "created": store.iso()}
    store.put_token(token, "integration", service=service["id"], key=key_id)
    store.table().put_item(Item=item)
    return {**store.public(item), "url": key_url(item)}


def delete_key(service, key_id):
    item = store.get(f"SVC#{service['id']}", f"KEY#{clean_id(key_id)}")
    if not item:
        raise error(404, "not_found", "Not found")
    store.drop_token(item.get("token"))
    store.table().delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
    return {"deleted": key_id}


def create_heartbeat(service, payload):
    if len(store.partition(f"SVC#{service['id']}", "HB#")) >= HEARTBEATS_MAX:
        raise error(400, "too_many", "Too many items; delete one first")
    monitor_id, token = store.new_id(), store.new_token()
    item = {"pk": f"SVC#{service['id']}", "sk": f"HB#{monitor_id}", "id": monitor_id, "name": clean_name(payload.get("name"), "name"),
            "interval": clean_int(payload.get("interval", 15), 1, 10080, "interval"), "token": token, "state": "inactive",
            "created": store.iso()}
    store.put_token(token, "heartbeat", service=service["id"], heartbeat=monitor_id)
    store.table().put_item(Item=item)
    return {**store.public(item), "url": heartbeat_url(item)}


def update_heartbeat(service, monitor_id, payload):
    item = store.get(f"SVC#{service['id']}", f"HB#{clean_id(monitor_id)}")
    if not item:
        raise error(404, "not_found", "Not found")
    if "name" in payload:
        item["name"] = clean_name(payload["name"], "name")
    if "interval" in payload:
        item["interval"] = clean_int(payload["interval"], 1, 10080, "interval")
    store.table().put_item(Item=item)
    return {**store.public(item, ("pk", "sk", "timer")), "url": heartbeat_url(item)}


def delete_heartbeat(service, monitor_id):
    item = store.get(f"SVC#{service['id']}", f"HB#{clean_id(monitor_id)}")
    if not item:
        raise error(404, "not_found", "Not found")
    store.drop_token(item.get("token"))
    store.clear_timer(item.get("timer"))
    store.table().delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
    return {"deleted": monitor_id}


def maintenance(service, payload, me):
    minutes = clean_int(payload.get("minutes", 0), 0, 7 * 24 * 60, "minutes")
    until = store.iso(store.now() + timedelta(minutes=minutes)) if minutes else ""
    store.table().update_item(Key={"pk": service["pk"], "sk": "META"}, UpdateExpression="SET maintenance_until = :u",
                              ExpressionAttributeValues={":u": until})
    # Open alerts wait for the end of the mode, or go on when it is turned off.
    kick_open_alerts(service["id"])
    return {"maintenance_until": until}


def kick_open_alerts(service_id):
    from boto3.dynamodb.conditions import Attr, Key

    for alert in store.query_all(IndexName="gsi1", KeyConditionExpression=Key("gsi1pk").eq("ALERT#open"),
                                 FilterExpression=Attr("service").eq(service_id) & Attr("status").eq("triggered"), ProjectionExpression="id"):
        store.start_engine({"alert": int(alert["id"])})


def delete_service(service_id):
    service = entity_or_404("service", service_id)
    from boto3.dynamodb.conditions import Attr, Key

    for alert in store.query_all(IndexName="gsi1", KeyConditionExpression=Key("gsi1pk").eq("ALERT#open"),
                                 FilterExpression=Attr("service").eq(service["id"])):
        store.update_alert_status(alert, "closed", via="service deleted")
    for item in store.partition(f"SVC#{service['id']}"):
        store.drop_token(item.get("token"))
        store.clear_timer(item.get("timer"))
        store.table().delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
    return {"deleted": service["id"]}


# Services, policies, rotations, schedules and channels ------------------------------

KIND_NAMES = {"service": "SVC", "policy": "POLICY", "rotation": "ROT", "schedule": "SCHED", "channel": "CHAN"}


def entity_or_404(kind, item_id):
    item_id = clean_id(item_id)
    item = store.entity(KIND_NAMES[kind], item_id)
    if not item:
        raise error(404, f"{kind}_not_found", f"No such {kind}")
    return item


def entity_route(kind, method, parts, event, me):
    prefix = KIND_NAMES[kind]
    if not parts and method == "GET":
        items = [store.public(item) for item in store.plain(store.listing(prefix))]
        if kind == "rotation":
            moment = store.now()
            for item in items:
                item["oncall"] = oncall_time.rotation_oncall(item, moment)
        if kind == "channel":
            items = [public_channel(item) for item in items]
        return response(200, {"items": items})
    if not parts and method == "POST":
        fields = clean_entity(kind, body_json(event), None)
        item_id = store.new_id()
        moment = store.iso()
        item = {"pk": f"{prefix}#{item_id}", "sk": "META", "gsi1pk": prefix, "gsi1sk": fields["name"].lower() + "#" + item_id,
                "id": item_id, **fields, "created": moment, "modified": moment, "by": me}
        store.table().put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
        return response(201, store.public(item))
    if len(parts) != 1:
        raise error(404, "not_found", "Not found")
    old = entity_or_404(kind, parts[0])
    if method == "GET":
        return response(200, entity_detail(kind, store.plain(old)))
    if method == "PUT":
        fields = clean_entity(kind, body_json(event), store.plain(old))
        item = {**old, **fields, "gsi1sk": fields["name"].lower() + "#" + old["id"], "modified": store.iso(), "by": me}
        store.table().put_item(Item=item)
        if kind == "service" and fields.get("policy") != old.get("policy"):
            kick_open_alerts(old["id"])
        return response(200, entity_detail(kind, store.plain(item)))
    if method == "DELETE":
        in_use(kind, old["id"])
        store.table().delete_item(Key={"pk": old["pk"], "sk": "META"})
        if kind == "schedule":
            for item in store.partition(old["pk"], "OVR#"):
                store.table().delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
        return response(200, {"deleted": old["id"]})
    raise error(404, "not_found", "Not found")


def clean_entity(kind, payload, old):
    fields = {
        "name": clean_name(payload.get("name", (old or {}).get("name")), "name"),
        "description": clean_text(payload.get("description", (old or {}).get("description", "")), DESCRIPTION_MAX),
    }
    get_value = lambda key, default=None: payload.get(key, (old or {}).get(key, default))  # noqa: E731
    if kind == "service":
        policy = get_value("policy", "")
        if policy:
            entity_or_404("policy", policy)
        fields["policy"] = policy or ""
        fields["maintenance_until"] = (old or {}).get("maintenance_until", "")
    elif kind == "policy":
        fields["repeat"] = clean_int(get_value("repeat", 0), 0, 5, "repeat")
        fields["steps"] = clean_steps(get_value("steps", []))
    elif kind == "rotation":
        rotation_type = get_value("type", "weekly")
        if rotation_type not in oncall_time.ROTATION_TYPES:
            raise error(400, "bad_field", "A field is not valid", "type")
        start = str(get_value("start", "") or "")
        if not LOCAL_RE.fullmatch(start):
            raise error(400, "bad_field", "A field is not valid", "start")
        participants = get_value("participants", [])
        if not isinstance(participants, list) or len(participants) > PARTICIPANTS_MAX:
            raise error(400, "bad_field", "A field is not valid", "participants")
        known = {user["email"] for user in user_list()}
        participants = [clean_email(user) for user in participants]
        if any(user not in known for user in participants):
            raise error(400, "unknown_user", "No such user")
        fields.update({"type": rotation_type, "length": clean_int(get_value("length", 1), 1, 1000, "length"), "start": start,
                       "timezone": clean_zone(get_value("timezone", "UTC")), "participants": participants,
                       "offset": int((old or {}).get("offset", 0)) if old and participants == old.get("participants") else 0})
    elif kind == "schedule":
        fields["timezone"] = clean_zone(get_value("timezone", "UTC"))
        fields["rules"] = clean_rules(get_value("rules", []))
    elif kind == "channel":
        channel_type = get_value("type")
        if channel_type not in notify.CHANNEL_TYPES or not notify.offered(channel_type):
            raise error(400, "bad_channel_type", "This kind of channel is not offered here")
        value = payload.get("value")
        if old and (value in (None, "") or value == public_channel(old).get("value")):
            value = old["value"]
        fields.update({"type": channel_type, "value": clean_method_value(channel_type, value)})
    return fields


def clean_steps(steps):
    if not isinstance(steps, list) or len(steps) > STEPS_MAX:
        raise error(400, "bad_field", "A field is not valid", "steps")
    clean = []
    for step in steps:
        if not isinstance(step, dict):
            raise error(400, "bad_field", "A field is not valid", "steps")
        targets = step.get("targets") or []
        if not isinstance(targets, list) or len(targets) > TARGETS_MAX:
            raise error(400, "bad_field", "A field is not valid", "targets")
        clean.append({"delay": clean_int(step.get("delay", 15), 1, 1440, "delay"), "targets": [clean_target(target, TARGET_TYPES) for target in targets]})
    return clean


def clean_target(target, types):
    if not isinstance(target, dict) or target.get("type") not in types:
        raise error(400, "bad_target", "A target is not valid")
    if target["type"] == "user":
        return {"type": "user", "id": known_user(target.get("id"))}
    entity_or_404(target["type"], target.get("id"))
    return {"type": target["type"], "id": target["id"]}


def clean_rules(rules):
    if not isinstance(rules, list) or len(rules) > RULES_MAX:
        raise error(400, "bad_field", "A field is not valid", "rules")
    clean = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise error(400, "bad_field", "A field is not valid", "rules")
        days = rule.get("days")
        if not isinstance(days, list) or not days or any(day not in range(7) for day in days):
            raise error(400, "bad_field", "A field is not valid", "days")
        for key in ("start", "end"):
            if not CLOCK_RE.fullmatch(str(rule.get(key, ""))):
                raise error(400, "bad_field", "A field is not valid", key)
        clean.append({"target": clean_target(rule.get("target"), ("user", "rotation")), "days": sorted(set(days)),
                      "start": rule["start"], "end": rule["end"]})
    return clean


def public_channel(item):
    channel = store.public(item)
    if channel.get("type") in ("slack", "webhook"):
        # The address of a webhook is its secret.
        channel["value"] = store.mask(channel["type"], channel["value"]) + "/…"
    return channel


def describe_targets(targets):
    names = {}
    for target in targets:
        if target["type"] == "user":
            profile = store.user_profile(target["id"])
            names[target["id"]] = (profile or {}).get("name") or target["id"]
        else:
            item = store.entity(KIND_NAMES[target["type"]], target["id"])
            names[target["id"]] = (item or {}).get("name", "?")
    return [{**target, "name": names[target["id"]]} for target in targets]


def entity_detail(kind, item):
    detail = store.public(item)
    moment = store.now()
    if kind == "policy":
        detail["steps"] = [{**step, "targets": describe_targets(step.get("targets") or [])} for step in item.get("steps") or []]
        detail["services"] = [{"id": svc["id"], "name": svc["name"]} for svc in store.plain(store.listing("SVC")) if svc.get("policy") == item["id"]]
    elif kind == "rotation":
        detail["oncall"] = oncall_time.rotation_oncall(item, moment)
        detail["shifts"] = oncall_time.rotation_shifts(item, moment, moment + timedelta(days=60), limit=12)
        detail["next_handoff"] = oncall_time.iso(oncall_time.next_handoff(item, moment)) if item.get("participants") else None
    elif kind == "schedule":
        detail["rules"] = [{**rule, "target": describe_targets([rule["target"]])[0]} for rule in item.get("rules") or []]
    elif kind == "channel":
        detail = public_channel(item)
    detail["used_by"] = users_of(kind, item["id"])
    return detail


def users_of(kind, item_id):
    """The policies whose steps name a rotation, schedule, channel or user, and
    the schedules whose rules name a rotation."""
    used = []
    for policy in store.plain(store.listing("POLICY")):
        if any(target.get("type") == kind and target.get("id") == item_id
               for step in policy.get("steps") or [] for target in step.get("targets") or []):
            used.append({"kind": "policy", "id": policy["id"], "name": policy["name"]})
    if kind in ("rotation", "user"):
        for schedule in store.plain(store.listing("SCHED")):
            if any((rule.get("target") or {}).get("type") == kind and rule["target"].get("id") == item_id for rule in schedule.get("rules") or []):
                used.append({"kind": "schedule", "id": schedule["id"], "name": schedule["name"]})
    if kind == "user":
        for rotation in store.plain(store.listing("ROT")):
            if item_id in (rotation.get("participants") or []):
                used.append({"kind": "rotation", "id": rotation["id"], "name": rotation["name"]})
    if kind == "policy":
        for service in store.plain(store.listing("SVC")):
            if service.get("policy") == item_id:
                used.append({"kind": "service", "id": service["id"], "name": service["name"]})
    return used


def in_use(kind, item_id):
    used = users_of(kind, item_id)
    if used:
        raise error(409, "in_use", "It is in use", ", ".join(item["name"] for item in used))


def make_active(rotation_id, payload):
    rotation = entity_or_404("rotation", rotation_id)
    people = rotation.get("participants") or []
    index = clean_int(payload.get("index"), 0, max(0, len(people) - 1), "index")
    offset = oncall_time.active_offset(store.plain(rotation), index, store.now())
    store.table().update_item(Key={"pk": rotation["pk"], "sk": "META"}, UpdateExpression="SET #o = :o, modified = :m",
                              ExpressionAttributeNames={"#o": "offset"}, ExpressionAttributeValues={":o": offset, ":m": store.iso()})
    return entity_detail("rotation", store.plain({**rotation, "offset": offset}))


def schedule_detail(schedule_id, params):
    schedule = store.plain(entity_or_404("schedule", schedule_id))
    detail = entity_detail("schedule", schedule)
    days = clean_int(params.get("days", 14), 1, SHIFT_DAYS_MAX, "days")
    start = store.parse(params["from"]) if params.get("from") else store.now().replace(hour=0, minute=0, second=0, microsecond=0)
    rotations = store.schedule_rotations(schedule)
    found = store.plain(store.overrides(schedule["id"]))
    detail["overrides"] = sorted((store.public(item) for item in found), key=lambda item: item["start"])
    detail["shifts"] = oncall_time.schedule_shifts(schedule, rotations, found, start, start + timedelta(days=days))
    detail["oncall"] = oncall_time.schedule_oncall(schedule, rotations, found, store.now())
    detail["from"] = store.iso(start)
    return detail


def overrides_route(method, schedule_id, rest, event, me):
    schedule = entity_or_404("schedule", schedule_id)
    if not rest and method == "POST":
        payload = body_json(event)
        kind = payload.get("type")
        if kind not in oncall_time.OVERRIDE_TYPES:
            raise error(400, "bad_field", "A field is not valid", "type")
        user = known_user(payload.get("user"))
        replace = known_user(payload.get("replace")) if kind == "replace" else ""
        try:
            start, end = store.parse(payload.get("start")), store.parse(payload.get("end"))
        except (TypeError, ValueError) as exc:
            raise error(400, "bad_field", "A field is not valid", "start") from exc
        if end <= start or end <= store.now() or end - start > timedelta(days=366):
            raise error(400, "bad_period", "The end has to be after the start, in the future and within a year")
        override_id = store.new_id()
        end_text = store.iso(end)
        item = {"pk": schedule["pk"], "sk": f"OVR#{end_text[:19]}#{override_id}", "id": override_id, "type": kind, "user": user,
                "replace": replace, "start": store.iso(start), "end": end_text, "by": me,
                "expires": store.epoch(end + timedelta(days=7))}
        store.table().put_item(Item=item)
        return response(201, store.public(item))
    if len(rest) == 1 and method == "DELETE":
        override_id = clean_id(rest[0])
        for item in store.partition(schedule["pk"], "OVR#"):
            if item.get("id") == override_id:
                store.table().delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
                return response(200, {"deleted": override_id})
        raise error(404, "not_found", "Not found")
    raise error(404, "not_found", "Not found")


def test_channel(channel_id):
    channel = store.plain(entity_or_404("channel", channel_id))
    status, problem = notify.send(channel["type"], channel["value"], notify.plain_message("test", f"Test message from {store.site_url()} to the channel {channel['name']}."))
    return {"status": status, "error": problem}


# Integrations, heartbeats and the links of the notifications -------------------------

def integration(method, parts, event):
    import ingest

    if len(parts) == 2 and parts[0] == "heartbeat" and method in ("GET", "POST"):
        return heartbeat_ping(parts[1])
    if len(parts) != 2 or parts[1] != "incoming" or parts[0] not in ingest.PATHS or method != "POST":
        raise error(404, "not_found", "Not found")
    kind = ingest.PATHS[parts[0]]
    token = store.get_token(ingest.token_of(event), "integration")
    key = token and store.get(f"SVC#{token['service']}", f"KEY#{token['key']}")
    if not key or key.get("type") != kind:
        raise error(401, "bad_token", "Unknown integration key")
    service = store.plain(store.entity("SVC", token["service"]) or {})
    if not service:
        raise error(401, "bad_token", "Unknown integration key")
    try:
        if kind == "sns":
            signals = sns_incoming(key, event)
            if signals is None:
                return response(200, {"confirmed": True})
        else:
            signals = ingest.parse(kind, event)
    except ingest.BadSignal as exc:
        raise error(400, "bad_signal", str(exc)) from exc
    via = f"{kind} key {key.get('name', '')}"
    raised, closed = [], []
    for signal in signals:
        if signal["action"] == "close":
            dedup = signal["dedup"] or "auto:" + store.short_hash(signal["summary"] + "\n" + signal["details"])
            found = store.get(f"DEDUP#{service['id']}#{store.short_hash(dedup)}", "DEDUP")
            alert = found and store.get_alert(found["alert"])
            if alert and store.update_alert_status(alert, "closed", via=via):
                store.start_engine({"alert": int(alert["id"]), "update": "closed", "by": ""})
                closed.append(int(alert["id"]))
            continue
        alert, created = store.create_alert(service, signal["summary"], signal["details"], source=kind, dedup=signal["dedup"])
        if created:
            store.start_engine({"alert": int(alert["id"])})
        raised.append(int(alert["id"]))
    return response(200, {"raised": raised, "closed": closed})


def sns_incoming(key, event):
    """A message of SNS to a key of the type sns: checked by its signature.
    The first confirmed subscription binds the key to its topic; messages of
    other topics are refused. Returns the signals of a Notification, or None
    for a confirmation."""
    import ingest
    import sns_message

    message = ingest.sns_body(event)
    try:
        sns_message.check(message)
    except sns_message.BadMessage as exc:
        raise error(403, "bad_sns", "The message is not signed by SNS", str(exc)) from exc
    topic = message["TopicArn"]
    if key.get("topic") and key["topic"] != topic:
        raise error(403, "other_topic", "This key takes the messages of another topic", key["topic"])
    if message["Type"] == "SubscriptionConfirmation":
        try:
            sns_message.confirm(message)
        except sns_message.BadMessage as exc:
            raise error(400, "bad_sns", "The message is not signed by SNS", str(exc)) from exc
        store.table().update_item(Key={"pk": key["pk"], "sk": key["sk"]}, UpdateExpression="SET topic = :t, confirmed = :c",
                                  ExpressionAttributeValues={":t": topic, ":c": store.iso()})
        logger.info("SNS subscription of %s confirmed for key %s", topic, key["id"])
        return None
    if message["Type"] == "UnsubscribeConfirmation":
        return None
    if not key.get("topic"):
        # Raw delivery or a lost confirmation: bind to the first topic seen.
        store.table().update_item(Key={"pk": key["pk"], "sk": key["sk"]}, UpdateExpression="SET topic = :t",
                                  ExpressionAttributeValues={":t": topic})
    return ingest.sns_signals(message)


def heartbeat_ping(token_text):
    token = store.get_token(token_text, "heartbeat")
    monitor = token and store.get(f"SVC#{token['service']}", f"HB#{token['heartbeat']}")
    if not monitor:
        raise error(404, "not_found", "Not found")
    moment = store.now()
    was = monitor.get("state")
    store.table().update_item(Key={"pk": monitor["pk"], "sk": monitor["sk"]}, UpdateExpression="SET last_ping = :p, #s = :h",
                              ExpressionAttributeNames={"#s": "state"}, ExpressionAttributeValues={":p": store.iso(moment), ":h": "healthy"})
    if was != "healthy":
        due = moment + timedelta(minutes=int(monitor.get("interval") or 15))
        timer = store.set_timer(f"hb-{monitor['id']}", due, {"heartbeat": monitor["id"], "service": token["service"]}, current=monitor.get("timer"))
        store.table().update_item(Key={"pk": monitor["pk"], "sk": monitor["sk"]}, UpdateExpression="SET timer = :t",
                                  ExpressionAttributeValues={":t": timer})
    if was == "unhealthy":
        found = store.get(f"DEDUP#{token['service']}#{store.short_hash('heartbeat:' + monitor['id'])}", "DEDUP")
        alert = found and store.get_alert(found["alert"])
        if alert and store.update_alert_status(alert, "closed", via="heartbeat received"):
            store.start_engine({"alert": int(alert["id"]), "update": "closed", "by": ""})
    return response(200, {"ok": True})


def public_route(method, parts, event):
    if parts != ["act"]:
        raise error(404, "not_found", "Not found")
    if method == "GET":
        token = store.get_token((event.get("queryStringParameters") or {}).get("token"), "act")
    elif method == "POST":
        payload = body_json(event)
        token = store.get_token(payload.get("token"), "act")
    else:
        raise error(404, "not_found", "Not found")
    if not token:
        raise error(404, "link_expired", "The link has expired or is not valid")
    alert = store.get_alert(token["alert"])
    if not alert:
        raise error(404, "alert_not_found", "No such alert")
    if method == "POST":
        action = payload.get("action")
        if action not in ("ack", "close"):
            raise error(400, "bad_action", "The action is ack, close or escalate")
        via = "link"
        if token.get("channel"):
            channel = store.entity("CHAN", token["channel"])
            via = f"link in channel {(channel or {}).get('name', '')}"
        alert = act_on_alert(int(token["alert"]), action, token.get("user", ""), via=via) or store.get_alert(token["alert"])
    alert = store.plain(alert)
    return response(200, {"alert": {key: alert.get(key) for key in ("id", "summary", "details", "status", "service_name", "created", "acked_by", "closed_by")},
                          "user": token.get("user", "")})


# Administration ------------------------------------------------------------------

def admin_route(method, parts, params, event, me):
    if parts == ["messages"] and method == "GET":
        return response(200, message_log(params))
    if parts != ["users"]:
        raise error(404, "not_found", "Not found")
    if method == "GET":
        return list_accounts(me)
    if store.demo():
        raise error(403, "demo_readonly", "Not available in the demo")
    if method == "POST":
        return create_account(body_json(event))
    if method == "PUT":
        return update_account(body_json(event), me)
    if method == "DELETE":
        return delete_account(params.get("email"), me)
    raise error(404, "not_found", "Not found")


def message_log(params):
    from boto3.dynamodb.conditions import Key

    kwargs = {"KeyConditionExpression": Key("pk").eq("MSG"), "ScanIndexForward": False, "Limit": 100}
    start = store.decode_cursor(params.get("cursor"), ("pk", "sk"))
    if start:
        kwargs["ExclusiveStartKey"] = start
    page = store.table().query(**kwargs)
    return {"items": [store.public(item) for item in page.get("Items", [])], "cursor": store.encode_cursor(page.get("LastEvaluatedKey"))}


def cognito():
    import boto3

    global _cognito
    if _cognito is None:
        _cognito = boto3.client("cognito-idp")
    return _cognito


_cognito = None


def list_accounts(me):
    pool = store.env("USER_POOL_ID")
    admins = set()
    for page in cognito().get_paginator("list_users_in_group").paginate(UserPoolId=pool, GroupName=admin_group()):
        admins.update(user_email(user) for user in page.get("Users", []))
    users = []
    for page in cognito().get_paginator("list_users").paginate(UserPoolId=pool):
        for user in page.get("Users", []):
            email = user_email(user)
            detail = cognito().admin_get_user(UserPoolId=pool, Username=user.get("Username"))
            users.append({
                "email": email,
                "status": user.get("UserStatus", ""),
                "enabled": bool(user.get("Enabled", True)),
                "created": store.iso(user["UserCreateDate"]) if user.get("UserCreateDate") else "",
                "admin": email in admins,
                "mfa": "SOFTWARE_TOKEN_MFA" in (detail.get("UserMFASettingList") or []),
                "self": email == me,
            })
    users.sort(key=lambda user: user["email"])
    return response(200, {"items": users})


def create_account(payload):
    email = clean_email(payload.get("email"))
    name = clean_name(payload.get("name") or email.split("@")[0], "name")
    password = temporary_password()
    try:
        cognito().admin_create_user(
            UserPoolId=store.env("USER_POOL_ID"),
            Username=email,
            UserAttributes=[{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}],
            TemporaryPassword=password,
            DesiredDeliveryMediums=["EMAIL"],
        )
    except Exception as exc:
        if store.error_code(exc) == "UsernameExistsException":
            raise error(409, "user_exists", "This user already exists") from exc
        raise
    if payload.get("admin"):
        cognito().admin_add_user_to_group(UserPoolId=store.env("USER_POOL_ID"), Username=email, GroupName=admin_group())
    ensure_profile(email, name)
    return response(200, {"email": email, "temporary_password": password, "emailed": True})


def update_account(payload, me):
    email = clean_email(payload.get("email"))
    pool = store.env("USER_POOL_ID")
    own = email == me
    result = {"email": email}
    if "enabled" in payload:
        if own and not payload["enabled"]:
            raise error(400, "not_yourself", "You cannot do this to your own account")
        (cognito().admin_enable_user if payload["enabled"] else cognito().admin_disable_user)(UserPoolId=pool, Username=email)
    if "admin" in payload:
        if own and not payload["admin"]:
            raise error(400, "not_yourself", "You cannot do this to your own account")
        if payload["admin"]:
            cognito().admin_add_user_to_group(UserPoolId=pool, Username=email, GroupName=admin_group())
        else:
            cognito().admin_remove_user_from_group(UserPoolId=pool, Username=email, GroupName=admin_group())
    if payload.get("reset_mfa"):
        cognito().admin_set_user_mfa_preference(UserPoolId=pool, Username=email,
                                                SoftwareTokenMfaSettings={"Enabled": False, "PreferredMfa": False})
    if payload.get("reset_password"):
        password = temporary_password()
        cognito().admin_set_user_password(UserPoolId=pool, Username=email, Password=password, Permanent=False)
        result["temporary_password"] = password
    return response(200, result)


def delete_account(email, me):
    email = clean_email(email)
    if email == me:
        raise error(400, "not_yourself", "You cannot do this to your own account")
    in_use("user", email)
    cognito().admin_delete_user(UserPoolId=store.env("USER_POOL_ID"), Username=email)
    profile = store.user_profile(email)
    store.drop_token((profile or {}).get("calendar"))
    with store.table().batch_writer() as batch:
        for item in store.partition(f"USER#{email}"):
            batch.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
    return response(200, {"deleted": email})


def temporary_password():
    alphabet = string.ascii_letters + string.digits + PASSWORD_SYMBOLS
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(16))
        if (any(c.islower() for c in password) and any(c.isupper() for c in password)
                and any(c.isdigit() for c in password) and any(c in PASSWORD_SYMBOLS for c in password)):
            return password


def user_email(user):
    for attribute in user.get("Attributes", []):
        if attribute.get("Name") == "email":
            return attribute.get("Value", "").lower()
    return user.get("Username", "")


def admin_group():
    return os.environ.get("ADMIN_GROUP", "admins")


def is_admin(event):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    groups = claims.get("cognito:groups") or []
    if isinstance(groups, str):
        # API Gateway passes a list claim as a string such as "[admins other]".
        groups = groups.strip("[]").replace(",", " ").split()
    return admin_group() in groups


# The email in the ID token names the user. Only a verified email counts: an
# unverified one could be any address.
def actor(event):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    email = str(claims.get("email") or "").lower()
    if not email or str(claims.get("email_verified")).lower() != "true":
        raise error(403, "email_not_verified", "Email not verified")
    return email


# Values --------------------------------------------------------------------------

def body_json(event):
    import base64

    raw = event.get("body") or ""
    if event.get("isBase64Encoded") and raw:
        raw = base64.b64decode(raw).decode("utf-8")
    if not raw:
        return {}
    if len(raw) > BODY_MAX:
        raise error(413, "too_large", "Request too large")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise error(400, "bad_json_object", "A JSON object was expected")
    return value


def response(status, payload):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"},
        "body": json.dumps(store.plain(payload), ensure_ascii=False),
    }


def clean_email(value):
    email = str(value or "").strip().lower()
    if not EMAIL_RE.fullmatch(email) or len(email) > 254:
        raise error(400, "bad_email", "An email address is needed")
    return email


def clean_id(value):
    value = str(value or "")
    if not ID_RE.fullmatch(value):
        raise error(404, "not_found", "Not found")
    return value


def clean_number(value):
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise error(404, "alert_not_found", "No such alert") from exc
    if number < 1:
        raise error(404, "alert_not_found", "No such alert")
    return number


def clean_name(value, field):
    name = " ".join(str(value or "").split())
    if not name or len(name) > NAME_MAX:
        raise error(400, "bad_name", "A name of up to 100 characters is needed", field)
    return name


def clean_line(value, limit, field):
    text = " ".join(str(value or "").split())
    if not text or len(text) > limit:
        raise error(400, "bad_field", "A field is not valid", field)
    return text


def clean_text(value, limit):
    text = str(value or "").replace("\r\n", "\n").strip()
    if len(text) > limit:
        raise error(400, "too_large", "Request too large")
    return text


def clean_int(value, low, high, field):
    if isinstance(value, bool):
        raise error(400, "bad_field", "A field is not valid", field)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise error(400, "bad_field", "A field is not valid", field) from exc
    if not low <= number <= high:
        raise error(400, "bad_field", "A field is not valid", field)
    return number


def clean_flag(value):
    if not isinstance(value, bool):
        raise error(400, "bad_flag", "A switch must be true or false")
    return value


def clean_zone(value):
    value = str(value or "")
    if not ZONE_RE.fullmatch(value) or len(value) > 64:
        raise error(400, "bad_zone", "Unknown time zone")
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(value)
    except (KeyError, ValueError) as exc:
        raise error(400, "bad_zone", "Unknown time zone") from exc
    return value


# The version of the site and the releases after it -----------------------------------

RELEASES_SECONDS = 3600
# Tags are vX.Y.Z.
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
ATOM = "{http://www.w3.org/2005/Atom}"
_releases = None


def version_info():
    current = os.environ.get("VERSION", "")
    repository = os.environ.get("RELEASES_REPOSITORY", "")
    info = {"version": current, "repository": repository, "url": f"https://github.com/{repository}/releases" if repository else None,
            "latest": None, "newer": [], "checked_at": None, "error": None}
    if not repository:
        return info
    try:
        releases, checked_at = github_releases(repository)
    except Exception:
        logger.exception("releases of %s not read", repository)
        info["error"] = "unavailable"
        return info
    info["checked_at"] = checked_at
    info["latest"] = releases[0]["version"] if releases else None
    info["newer"] = [release for release in releases if version_key(release["version"]) > version_key(current)]
    return info


def version_key(value):
    match = VERSION_RE.match(value or "")
    return tuple(int(part) for part in match.groups()) if match else ()


def github_releases(repository):
    global _releases
    moment = time.time()
    if _releases and _releases[0] == repository and moment - _releases[1] < RELEASES_SECONDS:
        return _releases[2], _releases[3]
    try:
        request = urllib.request.Request(
            f"https://github.com/{repository}/releases.atom",
            headers={"Accept": "application/atom+xml", "User-Agent": "release-check (+https://github.com/" + repository + ")"},
        )
        with urllib.request.urlopen(request, timeout=5) as answer:
            releases = parse_releases(answer.read(2_000_000))
    except Exception:
        if _releases and _releases[0] == repository:
            return _releases[2], _releases[3]
        raise
    checked_at = store.iso()
    _releases = (repository, moment, releases, checked_at)
    return releases, checked_at


def parse_releases(feed):
    import xml.etree.ElementTree as ElementTree

    releases = []
    for entry in ElementTree.fromstring(feed).findall(ATOM + "entry"):
        link = entry.find(ATOM + "link")
        url = link.get("href", "") if link is not None else ""
        version = unquote(url.rstrip("/").rsplit("/", 1)[-1])
        if not version_key(version):
            continue
        releases.append({
            "version": version,
            "title": (entry.findtext(ATOM + "title") or version).strip(),
            "date": (entry.findtext(ATOM + "updated") or "")[:10],
            "url": url,
            "notes": release_notes(entry.findtext(ATOM + "content") or "")[:4000],
        })
    releases.sort(key=lambda release: version_key(release["version"]), reverse=True)
    return releases


class ReleaseNotes(html.parser.HTMLParser):
    BREAKS = {"p", "div", "br", "ul", "ol", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.parts.append("\n• ")
        elif tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.BREAKS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def release_notes(value):
    parser = ReleaseNotes()
    parser.feed(value)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


# The demo reset (reset.tf): the first change through the API starts a one-off
# schedule of EventBridge Scheduler, which calls the reset function
# RESET_DELAY_HOURS later and then deletes itself; while it waits, further
# changes start none. A demo nobody changes is not reset at all.
_reset_armed_until = 0.0


def arm_reset(method, status):
    global _reset_armed_until
    name = os.environ.get("RESET_SCHEDULE_NAME")
    if not name or method in ("GET", "HEAD", "OPTIONS") or not 200 <= status < 300 or time.time() < _reset_armed_until:
        return
    at = store.now() + timedelta(hours=float(os.environ.get("RESET_DELAY_HOURS") or 6))
    try:
        store.scheduler().create_schedule(
            Name=name,
            GroupName=os.environ["SCHEDULE_GROUP"],
            ScheduleExpression="at(%s)" % at.strftime("%Y-%m-%dT%H:%M:%S"),
            ScheduleExpressionTimezone="UTC",
            FlexibleTimeWindow={"Mode": "OFF"},
            Target={"Arn": os.environ["RESET_FUNCTION_ARN"], "RoleArn": os.environ["RESET_ROLE_ARN"], "Input": json.dumps({"reason": "changes"})},
            ActionAfterCompletion="DELETE",
        )
        _reset_armed_until = at.timestamp()
    except Exception as exc:
        if store.error_code(exc) == "ConflictException":
            # A reset is already waiting; look again in ten minutes.
            _reset_armed_until = time.time() + 600
        else:
            logger.exception("the demo reset was not scheduled")
