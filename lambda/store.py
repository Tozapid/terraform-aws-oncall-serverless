"""The table, the timers and what the API and the engine share.

One DynamoDB table (dynamodb.tf):

pk = SVC#<id>     sk = META       a service: name, description, policy,
                                  maintenance_until;
                  sk = KEY#<id>   an integration key: name, type, token;
                  sk = HB#<id>    a heartbeat monitor: name, interval
                                  (minutes), token, last_ping, state, timer;
pk = POLICY#<id>  sk = META       an escalation policy: repeat, steps
                                  [{delay (minutes), targets [{type, id}]}];
pk = ROT#<id>     sk = META       a rotation (oncall_time.py);
pk = SCHED#<id>   sk = META       a schedule: timezone, rules;
                  sk = OVR#<end>#<id>  an override: type, user, replace,
                                  start, end; it goes a week after its end;
pk = CHAN#<id>    sk = META       a channel: type (slack, webhook, telegram),
                                  value;
pk = USER#<email> sk = PROFILE    a user: name, timezone, calendar;
                  sk = CM#<id>    a contact method: type, name, value,
                                  verified, status_updates;
                  sk = RULE#<id>  a notification rule: cm, delay (minutes);
                  sk = FAV#<id>   a favourite service;
pk = ALERT#<n>    sk = META       an alert: service, summary, details, status
                                  (triggered, acked, closed), dedup, esc (the
                                  state of its escalation), notified, timer;
                  sk = LOG#<time>#<rand>  its log;
pk = COUNTER      sk = ALERT      the number of the last alert;
pk = DEDUP#<service>#<hash>       the open alert of a dedup key;
pk = TOKEN#<secret> sk = TOKEN    what a secret opens: an integration key, a
                                  heartbeat, a calendar, or the link of a
                                  notification (kind act, alert, user);
pk = MSG          sk = <time>#<rand>  the message log.

gsi1 lists the items of a kind: gsi1pk = SVC, POLICY, ROT, SCHED, CHAN, USER
with gsi1sk = the name, and gsi1pk = ALERT#open or ALERT#closed with gsi1sk =
the time the alert was raised and its number.
"""

import base64
import hashlib
import json
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

logger = logging.getLogger()
logger.setLevel(logging.INFO)

KINDS = {"service": "SVC", "policy": "POLICY", "rotation": "ROT", "schedule": "SCHED", "channel": "CHAN"}
ALERT_STATUSES = ("triggered", "acked", "closed")

_table = None
_scheduler = None
_lambda = None


class ApiError(Exception):
    def __init__(self, status, code, message, detail=""):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail


# Time ----------------------------------------------------------------------

def now():
    return datetime.now(timezone.utc)


def iso(moment=None):
    moment = moment or now()
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse(value):
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def epoch(moment):
    return int(moment.timestamp())


def days_env(name, default):
    try:
        return max(1, int(os.environ.get(name) or default))
    except ValueError:
        return default


# Ids and secrets -------------------------------------------------------------

def new_id():
    return secrets.token_hex(6)


def new_token():
    return secrets.token_urlsafe(24)


def short_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


# Values ----------------------------------------------------------------------

def plain(value):
    """An item of DynamoDB as JSON-ready values: Decimal to int or float, sets
    to sorted lists."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(plain(item) for item in value)
    return value


def public(item, hidden=("pk", "sk", "gsi1pk", "gsi1sk", "expires", "version")):
    return {key: value for key, value in plain(item or {}).items() if key not in hidden}


def demo():
    return os.environ.get("DEMO", "false").lower() == "true"


def site_url():
    return os.environ.get("SITE_URL", "").rstrip("/")


def env(name):
    value = os.environ.get(name)
    if not value:
        raise ApiError(500, "not_configured", "The service is not configured")
    return value


# Clients ---------------------------------------------------------------------

def table():
    global _table
    if _table is None:
        import boto3

        _table = boto3.resource("dynamodb").Table(env("TABLE_NAME"))
    return _table


def scheduler():
    global _scheduler
    if _scheduler is None:
        import boto3

        _scheduler = boto3.client("scheduler")
    return _scheduler


def lambda_client():
    global _lambda
    if _lambda is None:
        import boto3

        _lambda = boto3.client("lambda")
    return _lambda


def error_code(exc):
    data = getattr(exc, "response", None)
    return data.get("Error", {}).get("Code", "") if isinstance(data, dict) else ""


def conditional_failed(exc):
    code = error_code(exc)
    if code == "ConditionalCheckFailedException":
        return True
    if code != "TransactionCanceledException":
        return False
    return any(reason.get("Code") == "ConditionalCheckFailed" for reason in exc.response.get("CancellationReasons", []))


# Items -----------------------------------------------------------------------

def query_all(**kwargs):
    items = []
    while True:
        page = table().query(**kwargs)
        items.extend(page.get("Items", []))
        if not page.get("LastEvaluatedKey"):
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def partition(pk, prefix=None):
    from boto3.dynamodb.conditions import Key

    condition = Key("pk").eq(pk)
    if prefix:
        condition = condition & Key("sk").begins_with(prefix)
    return query_all(KeyConditionExpression=condition)


def listing(kind):
    """Every item of a kind (SVC, POLICY, ROT, SCHED, CHAN, USER) by name."""
    from boto3.dynamodb.conditions import Key

    return query_all(IndexName="gsi1", KeyConditionExpression=Key("gsi1pk").eq(kind))


def get(pk, sk="META", consistent=True):
    return table().get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=consistent).get("Item")


def entity(kind, item_id):
    if not item_id:
        return None
    return get(f"{kind}#{item_id}")


def user_profile(email):
    return get(f"USER#{email}", "PROFILE")


def users_by_email():
    return {item["email"]: item for item in listing("USER")}


def overrides(schedule_id):
    """The overrides of a schedule that have not ended."""
    from boto3.dynamodb.conditions import Key

    return query_all(KeyConditionExpression=Key("pk").eq(f"SCHED#{schedule_id}") & Key("sk").gt("OVR#" + iso()[:19]))


def schedule_rotations(schedule):
    ids = {rule["target"]["id"] for rule in schedule.get("rules") or [] if (rule.get("target") or {}).get("type") == "rotation"}
    rotations = {}
    for rotation_id in ids:
        item = entity("ROT", rotation_id)
        if item:
            rotations[rotation_id] = plain(item)
    return rotations


def oncall_of(target, at):
    """The users a target of an escalation step reaches at a moment."""
    import oncall_time

    kind, target_id = target.get("type"), target.get("id")
    if kind == "user":
        return [target_id]
    if kind == "rotation":
        rotation = entity("ROT", target_id)
        user = rotation and oncall_time.rotation_oncall(plain(rotation), at)
        return [user] if user else []
    if kind == "schedule":
        schedule = entity("SCHED", target_id)
        if not schedule:
            return []
        schedule = plain(schedule)
        return oncall_time.schedule_oncall(schedule, schedule_rotations(schedule), plain(overrides(target_id)), at)
    return []


# Alerts ----------------------------------------------------------------------

def alert_pk(number):
    return f"ALERT#{int(number)}"


def get_alert(number):
    return get(alert_pk(number))


def alert_index_key(created, number):
    return f"{created}#{int(number):010d}"


def next_alert_number():
    answer = table().update_item(
        Key={"pk": "COUNTER", "sk": "ALERT"},
        UpdateExpression="ADD #n :one",
        ExpressionAttributeNames={"#n": "n"},
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    return int(answer["Attributes"]["n"])


def alert_log(number, event, message, **extra):
    moment = iso()
    item = {"pk": alert_pk(number), "sk": f"LOG#{moment}#{secrets.token_hex(4)}", "at": moment, "event": event, "message": message}
    item.update({key: value for key, value in extra.items() if value not in (None, "")})
    table().put_item(Item=item)
    return item


def retention_expires():
    return epoch(now() + timedelta(days=days_env("ALERT_RETENTION", 180)))


def create_alert(service, summary, details="", source="manual", dedup="", by=""):
    """A new alert of a service, or the open alert of the same dedup key.
    Returns (alert, created)."""
    dedup = dedup or "auto:" + short_hash(summary + "\n" + details)
    dedup_pk = f"DEDUP#{service['id']}#{short_hash(dedup)}"
    existing = get(dedup_pk, "DEDUP")
    if existing:
        alert = get_alert(existing["alert"])
        if alert and alert.get("status") != "closed":
            return alert, False
    number = next_alert_number()
    moment = iso()
    alert = {
        "pk": alert_pk(number), "sk": "META",
        "gsi1pk": "ALERT#open", "gsi1sk": alert_index_key(moment, number),
        "id": number, "service": service["id"], "service_name": service.get("name", ""),
        "summary": summary, "details": details, "status": "triggered",
        "source": source, "dedup": dedup, "dedup_pk": dedup_pk,
        "created": moment, "modified": moment, "version": 0,
    }
    from boto3.dynamodb.types import TypeSerializer

    serializer = TypeSerializer()
    marshal = lambda item: {key: serializer.serialize(value) for key, value in item.items()}  # noqa: E731
    name = env("TABLE_NAME")
    try:
        client().transact_write_items(TransactItems=[
            {"Put": {"TableName": name, "Item": marshal({"pk": dedup_pk, "sk": "DEDUP", "alert": number}),
                     "ConditionExpression": "attribute_not_exists(pk) OR alert = :old",
                     "ExpressionAttributeValues": marshal({":old": int(existing["alert"]) if existing else -1})}},
            {"Put": {"TableName": name, "Item": marshal(alert)}},
        ])
    except Exception as exc:
        if not conditional_failed(exc):
            raise
        # Another request raised the same alert a moment ago.
        winner = get(dedup_pk, "DEDUP")
        alert = winner and get_alert(winner["alert"])
        if alert:
            return alert, False
        raise
    alert_log(number, "created", f"Created via {source}", who=by)
    return alert, True


def update_alert_status(alert, status, by="", via=""):
    """Acknowledge or close an alert. Returns the alert as it became, or None
    when it already was so."""
    number = int(alert["id"])
    if alert.get("status") == status or alert.get("status") == "closed":
        return None
    if status == "acked" and alert.get("status") != "triggered":
        return None
    moment = iso()
    names = {"#s": "status", "#m": "modified"}
    values = {":s": status, ":m": moment, ":old": alert["status"], ":by": by or via}
    expression = "SET #s = :s, #m = :m"
    if status == "acked":
        expression += ", acked_by = :by, acked = :m"
    else:
        expression += ", closed_by = :by, closed = :m, gsi1pk = :closed, expires = :exp"
        values.update({":closed": "ALERT#closed", ":exp": retention_expires()})
    answer = table().update_item(
        Key={"pk": alert_pk(number), "sk": "META"},
        UpdateExpression=expression,
        ConditionExpression="#s = :old",
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    updated = answer["Attributes"]
    word = "Acknowledged" if status == "acked" else "Closed"
    alert_log(number, status, f"{word}" + (f" by {by}" if by else "") + (f" ({via})" if via else ""), who=by)
    if status == "closed":
        close_leftovers(updated)
    return updated


def close_leftovers(alert):
    """A closed alert frees its dedup key, stops its timer, and its log
    expires with it."""
    if alert.get("dedup_pk"):
        try:
            table().delete_item(Key={"pk": alert["dedup_pk"], "sk": "DEDUP"},
                                ConditionExpression="alert = :a", ExpressionAttributeValues={":a": int(alert["id"])})
        except Exception as exc:
            if not conditional_failed(exc):
                raise
    clear_timer(alert.get("timer"))
    expires = retention_expires()
    with table().batch_writer() as batch:
        for item in partition(alert_pk(alert["id"]), "LOG#"):
            item["expires"] = expires
            batch.put_item(Item=item)


_client = None


def client():
    global _client
    if _client is None:
        import boto3

        _client = boto3.client("dynamodb")
    return _client


# The engine ------------------------------------------------------------------

def start_engine(payload):
    """Runs the engine in the background (engine.py)."""
    name = os.environ.get("ENGINE_FUNCTION")
    if not name:
        return
    try:
        lambda_client().invoke(FunctionName=name, InvocationType="Event", Payload=json.dumps(payload).encode("utf-8"))
    except Exception:
        logger.exception("the engine was not started for %s", payload)


def timer_name(prefix, moment):
    return f"{prefix}-{epoch(moment)}"


def set_timer(prefix, moment, payload, current=None):
    """A one-off timer of EventBridge Scheduler that runs the engine with
    payload at a moment, at the earliest in half a minute. Each timer has a
    name of its own, as Scheduler deletes a timer after it has fired, and an
    update in that moment would be deleted with it. Returns the name; the
    timer it replaces goes."""
    moment = max(moment, now() + timedelta(seconds=30))
    name = timer_name(prefix, moment)
    if name == current:
        return name
    scheduler().create_schedule(
        Name=name,
        GroupName=env("SCHEDULE_GROUP"),
        ScheduleExpression="at(%s)" % moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        ScheduleExpressionTimezone="UTC",
        FlexibleTimeWindow={"Mode": "OFF"},
        Target={
            "Arn": env("ENGINE_FUNCTION_ARN"),
            "RoleArn": env("ENGINE_ROLE_ARN"),
            "Input": json.dumps({**payload, "timer": name}),
            "RetryPolicy": {"MaximumRetryAttempts": 3, "MaximumEventAgeInSeconds": 3600},
        },
        ActionAfterCompletion="DELETE",
    )
    clear_timer(current)
    return name


def clear_timer(name):
    if not name:
        return
    try:
        scheduler().delete_schedule(Name=name, GroupName=env("SCHEDULE_GROUP"))
    except Exception as exc:
        if error_code(exc) not in ("ResourceNotFoundException",):
            logger.warning("timer %s not deleted: %s", name, exc)


# Tokens ----------------------------------------------------------------------

def put_token(token, kind, expires=None, **refs):
    item = {"pk": f"TOKEN#{token}", "sk": "TOKEN", "kind": kind, **refs}
    if expires:
        item["expires"] = epoch(expires)
    table().put_item(Item=item)
    return item


def get_token(token, kind):
    if not isinstance(token, str) or not 16 <= len(token) <= 64:
        return None
    item = get(f"TOKEN#{token}", "TOKEN", consistent=False)
    if not item or item.get("kind") != kind:
        return None
    if item.get("expires") and int(item["expires"]) < epoch(now()):
        return None
    return item


def drop_token(token):
    if token:
        table().delete_item(Key={"pk": f"TOKEN#{token}", "sk": "TOKEN"})


# The message log -------------------------------------------------------------

def log_message(kind, channel, destination, status, user="", alert=None, error="", text=""):
    moment = iso()
    table().put_item(Item={
        "pk": "MSG", "sk": f"{moment}#{secrets.token_hex(4)}", "at": moment,
        "kind": kind, "type": channel, "destination": mask(channel, destination),
        "status": status, "user": user, "alert": int(alert) if alert else 0,
        "error": str(error)[:500], "text": text[:300],
        "expires": epoch(now() + timedelta(days=days_env("MESSAGE_LOG_DAYS", 30))),
    })


def mask(channel, value):
    """A destination for the log: a phone number or chat id with most digits
    hidden, the host of a webhook."""
    value = str(value or "")
    if channel in ("sms", "voice", "telegram"):
        return value[:3] + "•" * max(0, len(value) - 5) + value[-2:] if len(value) > 5 else value
    if channel in ("webhook", "slack"):
        from urllib.parse import urlsplit

        return urlsplit(value).netloc or value[:40]
    return value


def encode_cursor(key):
    if not key:
        return None
    return base64.urlsafe_b64encode(json.dumps(plain(key)).encode("utf-8")).decode("ascii")


def decode_cursor(value, fields):
    if not value:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(value.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ApiError(400, "bad_cursor", "Invalid cursor") from exc
    if not isinstance(data, dict) or set(data) != set(fields):
        raise ApiError(400, "bad_cursor", "Invalid cursor")
    return data
