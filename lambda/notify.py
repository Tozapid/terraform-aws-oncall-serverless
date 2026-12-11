"""Sending: email through SES, SMS and voice calls through AWS End User
Messaging, Telegram through its Bot API, Slack and webhooks over HTTPS, and
Amazon SNS topics that the stack may publish to (SNS_TOPICS).

A way out is on when the stack set it up (the environment of the function);
the demo sends nothing and logs what it would have sent. Every message, sent
or not, goes into the message log (store.log_message).

A notification of an alert carries a link to /#/act/<token>: the page shows
the alert and acknowledges or closes it without a sign-in. The token is
stored with the alert and the user it was sent to, and expires.
"""

import json
import logging
import os
import urllib.request
from datetime import timedelta

import store

logger = logging.getLogger()

TYPES = ("email", "sms", "voice", "telegram", "webhook", "slack", "sns")
# What a user may add as a contact method, and a channel may be.
USER_TYPES = ("email", "sms", "voice", "telegram", "webhook")
CHANNEL_TYPES = ("slack", "telegram", "webhook", "sns")
# Channels that also get the status updates: machines that follow an alert.
STATUS_CHANNEL_TYPES = ("sns",)
LINK_DAYS = 30

_ses = None
_sms = None
_telegram_token = None
_sns = {}


def available(kind):
    """Whether this site can send this way."""
    if kind == "email":
        return bool(os.environ.get("SENDER"))
    if kind == "sms":
        return bool(os.environ.get("SMS_ORIGINATION"))
    if kind == "voice":
        return bool(os.environ.get("VOICE_ORIGINATION"))
    if kind == "telegram":
        return bool(os.environ.get("TELEGRAM_PARAMETER"))
    if kind in ("webhook", "slack"):
        return os.environ.get("WEBHOOKS", "true").lower() == "true"
    if kind == "sns":
        return bool(sns_topics())
    return False


def sns_topics():
    """The ARNs of the topics the stack may publish to."""
    return [topic.strip() for topic in os.environ.get("SNS_TOPICS", "").split(",") if topic.strip()]


def offered(kind):
    """Whether the page offers this way: the demo shows them all."""
    return store.demo() or available(kind) or kind in ("webhook", "slack")


# Messages --------------------------------------------------------------------

def act_link(alert, user="", channel=""):
    token = store.new_token()
    store.put_token(token, "act", expires=store.now() + timedelta(days=LINK_DAYS),
                    alert=int(alert["id"]), user=user, channel=channel)
    return f"{store.site_url()}/#/act/{token}"


def alert_url(alert):
    return f"{store.site_url()}/#/alerts/{int(alert['id'])}"


def alert_message(alert, link):
    number = int(alert["id"])
    summary = str(alert.get("summary", ""))
    service = str(alert.get("service_name", ""))
    details = str(alert.get("details", ""))
    return {
        "kind": "alert",
        "subject": f"[{service}] Alert #{number}: {summary}"[:200],
        "short": f"Alert #{number} [{service}]: {summary}"[:300],
        "body": "\n".join(part for part in [
            f"Alert #{number}: {summary}",
            f"Service: {service}",
            "",
            details,
            "",
            f"Acknowledge or close: {link}",
            f"Open: {alert_url(alert)}",
        ] if part is not None),
        "speech": f"This is an alert from {service}. {summary}. Open the link in your messages to acknowledge it.",
        "link": link,
        "open": alert_url(alert),
        "alert": alert,
    }


def status_message(alert, status, by):
    number = int(alert["id"])
    word = {"acked": "acknowledged", "closed": "closed"}.get(status, status)
    text = f"Alert #{number} [{alert.get('service_name', '')}] {word}" + (f" by {by}" if by else "") + f": {alert.get('summary', '')}"
    return {"kind": "status", "subject": text[:200], "short": text[:300], "body": f"{text}\n\nOpen: {alert_url(alert)}",
            "speech": text, "link": "", "open": alert_url(alert), "alert": alert, "status": status}


def plain_message(kind, text):
    return {"kind": kind, "subject": text[:200], "short": text[:300], "body": text, "speech": text, "link": "", "open": store.site_url()}


# Sending ---------------------------------------------------------------------

def send(kind, value, message, user=""):
    """Sends one message one way. Returns (status, error): sent, failed, demo
    or off. Logs it either way."""
    alert = message.get("alert")
    number = alert and alert.get("id")
    if store.demo():
        status, error = "demo", ""
    elif not available(kind):
        status, error = "off", "not set up on this site"
    else:
        try:
            SENDERS[kind](value, message)
            status, error = "sent", ""
        except Exception as exc:
            logger.warning("%s to %s failed: %s", kind, store.mask(kind, value), exc)
            status, error = "failed", describe(exc)
    store.log_message(message["kind"], kind, value, status, user=user, alert=number, error=error, text=message["short"])
    return status, error


def describe(exc):
    data = getattr(exc, "response", None)
    if isinstance(data, dict) and data.get("Error"):
        return f"{data['Error'].get('Code', '')}: {data['Error'].get('Message', '')}"[:300]
    return str(exc)[:300]


def send_email(address, message):
    global _ses
    if _ses is None:
        import boto3

        _ses = boto3.client("sesv2")
    _ses.send_email(
        FromEmailAddress=os.environ["SENDER"],
        Destination={"ToAddresses": [address]},
        Content={"Simple": {
            "Subject": {"Data": message["subject"], "Charset": "UTF-8"},
            "Body": {"Text": {"Data": message["body"], "Charset": "UTF-8"}},
        }},
    )


def sms_client():
    global _sms
    if _sms is None:
        import boto3

        _sms = boto3.client("pinpoint-sms-voice-v2")
    return _sms


def send_sms(number, message):
    text = message["short"] + (f" {message['link']}" if message.get("link") else "")
    sms_client().send_text_message(
        DestinationPhoneNumber=number,
        OriginationIdentity=os.environ["SMS_ORIGINATION"],
        MessageBody=text[:600],
        MessageType="TRANSACTIONAL",
    )


def send_voice(number, message):
    sms_client().send_voice_message(
        DestinationPhoneNumber=number,
        OriginationIdentity=os.environ["VOICE_ORIGINATION"],
        MessageBody=message["speech"][:500],
        MessageBodyTextType="TEXT",
        VoiceId="JOANNA",
    )


def telegram_token():
    global _telegram_token
    if _telegram_token is None:
        import boto3

        _telegram_token = boto3.client("ssm").get_parameter(Name=os.environ["TELEGRAM_PARAMETER"], WithDecryption=True)["Parameter"]["Value"]
    return _telegram_token


def send_telegram(chat_id, message):
    buttons = []
    if message.get("link"):
        buttons.append({"text": "Acknowledge / close", "url": message["link"]})
    if message.get("open") and message.get("kind") != "verify":
        buttons.append({"text": "Open", "url": message["open"]})
    payload = {"chat_id": chat_id, "text": message["body"] if message["kind"] != "alert" else message["short"] + "\n\n" + str(message["alert"].get("details", ""))[:3000],
               "disable_web_page_preview": True}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": [buttons]}
    post_json(f"https://api.telegram.org/bot{telegram_token()}/sendMessage", payload)


def webhook_payload(message):
    alert = message.get("alert") or {}
    return {
        "type": message["kind"],
        "text": message["short"],
        "alert": {
            "id": int(alert["id"]), "summary": alert.get("summary", ""), "details": alert.get("details", ""),
            "status": message.get("status") or alert.get("status", ""),
            "service": {"id": alert.get("service", ""), "name": alert.get("service_name", "")},
            "url": message.get("open", ""), "act_url": message.get("link", ""),
        } if alert else None,
    }


def send_webhook(url, message):
    post_json(url, webhook_payload(message))


def send_slack(url, message):
    text = message["short"]
    if message.get("link"):
        text += f"\n<{message['link']}|Acknowledge / close> · <{message['open']}|Open>"
    post_json(url, {"text": text})


def send_sns(topic, message):
    import boto3

    region = topic.split(":")[3]
    if region not in _sns:
        _sns[region] = boto3.client("sns", region_name=region)
    payload = json.dumps(webhook_payload(message), ensure_ascii=False, default=str)
    alert = message.get("alert") or {}
    attributes = {"type": {"DataType": "String", "StringValue": message["kind"]}}
    if alert:
        attributes["status"] = {"DataType": "String", "StringValue": message.get("status") or alert.get("status", "")}
        attributes["service"] = {"DataType": "String", "StringValue": alert.get("service_name") or "-"}
        attributes["alert"] = {"DataType": "Number", "StringValue": str(int(alert["id"]))}
    request = {
        "TopicArn": topic,
        # Machines get the JSON of a webhook; mail and SMS subscriptions text.
        "MessageStructure": "json",
        "Message": json.dumps({"default": payload, "email": message["body"], "email-json": payload, "sms": message["short"]}, ensure_ascii=False),
        "MessageAttributes": attributes,
    }
    subject = sns_subject(message["subject"])
    if subject:
        request["Subject"] = subject
    if topic.endswith(".fifo"):
        request["MessageGroupId"] = f"alert-{int(alert['id'])}" if alert else "oncall"
        request["MessageDeduplicationId"] = store.new_token()[:64]
    _sns[region].publish(**request)


def sns_subject(text):
    """A subject SNS takes: printable ASCII, one line, under 100 characters."""
    plain = "".join(char for char in str(text) if 32 <= ord(char) < 127).strip()
    return plain[:99].strip()


def post_json(url, payload):
    if not str(url).startswith("https://"):
        raise ValueError("only https:// addresses")
    request = urllib.request.Request(url, data=json.dumps(payload, default=str).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "oncall-serverless"})
    with urllib.request.urlopen(request, timeout=10) as answer:
        answer.read(10_000)


SENDERS = {
    "email": send_email,
    "sms": send_sms,
    "voice": send_voice,
    "telegram": send_telegram,
    "webhook": send_webhook,
    "slack": send_slack,
    "sns": send_sns,
}
