"""What monitoring systems send to the integration keys of a service.

Each kind of key reads its own format into a list of signals, each
{"action": "trigger" | "close", "summary", "details", "dedup"}. The addresses
and parameters follow GoAlert's, so what already sends there can send here:

  generic        POST /api/v2/generic/incoming?token=<key>
                 summary, details, action=close, dedup as query parameters,
                 a form or a JSON object;
  grafana        POST /api/v2/grafana/incoming?token=<key>
                 the webhook of Grafana alerting (firing and resolved);
  alertmanager   POST /api/v2/prometheusalertmanager/incoming?token=<key>
                 the webhook receiver of Prometheus Alertmanager;
  sns            POST /api/v2/sns/incoming?token=<key>
                 an HTTPS subscription of an Amazon SNS topic: CloudWatch
                 alarms (ALARM raises, OK closes), EventBridge events, a JSON
                 object as the generic key takes it, or any text. The
                 signature of SNS and the subscription are handled by
                 sns_message and oncall.integration; sns_signals reads a
                 checked Notification.

The token may also come as "Authorization: Bearer <key>".
"""

import base64
import json
from urllib.parse import parse_qsl, quote

KEY_TYPES = ("generic", "grafana", "alertmanager", "sns")
PATHS = {"generic": "generic", "grafana": "grafana", "prometheusalertmanager": "alertmanager", "sns": "sns"}
SUMMARY_MAX = 200
DETAILS_MAX = 6000


class BadSignal(ValueError):
    pass


def body_text(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded") and raw:
        raw = base64.b64decode(raw).decode("utf-8", "replace")
    return raw


def headers(event):
    return {str(key).lower(): str(value) for key, value in (event.get("headers") or {}).items()}


def token_of(event):
    params = event.get("queryStringParameters") or {}
    if params.get("token"):
        return params["token"]
    auth = headers(event).get("authorization", "")
    for scheme in ("bearer ", "token "):
        if auth.lower().startswith(scheme):
            return auth[len(scheme):].strip()
    return ""


def json_body(event):
    raw = body_text(event)
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BadSignal("The body is not JSON") from exc
    if not isinstance(value, dict):
        raise BadSignal("A JSON object was expected")
    return value


def clip(text, limit):
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def signal(action, summary, details="", dedup=""):
    summary = clip(" ".join(str(summary or "").split()), SUMMARY_MAX)
    if not summary and action == "trigger":
        raise BadSignal("summary is required")
    return {"action": action, "summary": summary, "details": clip(details, DETAILS_MAX), "dedup": clip(dedup, 500)}


def generic(event):
    values = dict(event.get("queryStringParameters") or {})
    content_type = headers(event).get("content-type", "")
    raw = body_text(event)
    if raw.strip():
        if "json" in content_type or raw.lstrip().startswith("{"):
            values.update({key: value for key, value in json_body(event).items() if isinstance(value, (str, int, float))})
        else:
            values.update(dict(parse_qsl(raw, keep_blank_values=True)))
    action = "close" if str(values.get("action", "")).lower() in ("close", "resolve", "resolved") else "trigger"
    summary = values.get("summary", "")
    if action == "close" and not summary and not values.get("dedup"):
        raise BadSignal("summary or dedup is required to close")
    return [signal(action, summary, values.get("details", ""), str(values.get("dedup", "")))]


def labels_text(labels):
    return "\n".join(f"{key}={value}" for key, value in sorted((labels or {}).items()))


def grafana(event):
    body = json_body(event)
    status = str(body.get("status") or body.get("state") or "firing").lower()
    action = "close" if status in ("resolved", "ok") else "trigger"
    summary = body.get("title") or body.get("ruleName") or "Grafana alert"
    details = body.get("message") or ""
    if body.get("externalURL") or body.get("ruleUrl"):
        details = f"{details}\n\n{body.get('ruleUrl') or body.get('externalURL')}".strip()
    dedup = body.get("groupKey") or body.get("ruleId") or summary
    return [signal(action, summary.replace("[RESOLVED]", "").replace("[FIRING:1]", "").strip() or summary, details, f"grafana:{dedup}")]


def alertmanager(event):
    body = json_body(event)
    status = str(body.get("status") or "firing").lower()
    action = "close" if status == "resolved" else "trigger"
    labels = body.get("commonLabels") or {}
    annotations = body.get("commonAnnotations") or {}
    summary = annotations.get("summary") or labels.get("alertname") or "Alertmanager alert"
    parts = [annotations.get("description", ""), labels_text(labels)]
    alerts = body.get("alerts") or []
    if len(alerts) > 1:
        parts.append(f"{len(alerts)} alerts in the group")
    if body.get("externalURL"):
        parts.append(body["externalURL"])
    dedup = body.get("groupKey") or labels_text(labels) or summary
    return [signal(action, summary, "\n\n".join(part for part in parts if part), f"alertmanager:{dedup}")]


def sns_body(event):
    """The envelope of SNS: a JSON object, sent as text/plain."""
    try:
        value = json.loads(body_text(event))
    except json.JSONDecodeError as exc:
        raise BadSignal("The body is not a message of SNS") from exc
    if not isinstance(value, dict):
        raise BadSignal("The body is not a message of SNS")
    return value


def sns_signals(message):
    """The signals of a checked SNS Notification, by what it carries."""
    text = str(message.get("Message") or "")
    subject = str(message.get("Subject") or "")
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        body = None
    if isinstance(body, dict) and "AlarmName" in body and "NewStateValue" in body:
        return cloudwatch_alarm(body)
    if isinstance(body, dict) and "detail-type" in body and "source" in body:
        resources = ", ".join(str(item) for item in (body.get("resources") or [])[:3])
        summary = f"{body['detail-type']}" + (f": {resources}" if resources else "")
        return [signal("trigger", summary, json.dumps(body, indent=2, ensure_ascii=False, default=str), "")]
    if isinstance(body, dict) and "summary" in body:
        action = "close" if str(body.get("action", "")).lower() in ("close", "resolve", "resolved") else "trigger"
        return [signal(action, body.get("summary", ""), body.get("details", ""), str(body.get("dedup", "")))]
    first = next((line for line in text.splitlines() if line.strip()), "")
    summary = subject or first or "SNS message"
    return [signal("trigger", summary, text if text.strip() != summary.strip() else "", "")]


def cloudwatch_alarm(body):
    """ALARM raises, OK closes, INSUFFICIENT_DATA does neither."""
    state = str(body.get("NewStateValue", "")).upper()
    if state not in ("ALARM", "OK"):
        return []
    name = str(body.get("AlarmName", ""))
    region = str(body.get("Region", ""))
    parts = [body.get("AlarmDescription") or "", body.get("NewStateReason") or ""]
    if body.get("AlarmArn"):
        arn_region = str(body["AlarmArn"]).split(":")[3] if str(body["AlarmArn"]).count(":") >= 3 else ""
        if arn_region:
            parts.append(f"https://{arn_region}.console.aws.amazon.com/cloudwatch/home?region={arn_region}#alarmsV2:alarm/{quote(name)}")
    if region:
        parts.append(f"Region: {region}")
    dedup = "cloudwatch:" + str(body.get("AlarmArn") or name)
    return [signal("trigger" if state == "ALARM" else "close", name, "\n\n".join(str(part) for part in parts if part), dedup)]


PARSERS = {"generic": generic, "grafana": grafana, "alertmanager": alertmanager}


def parse(kind, event):
    return PARSERS[kind](event)
