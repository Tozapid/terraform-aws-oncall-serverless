"""Messages of Amazon SNS to an HTTPS subscription: their signature and the
confirmation of the subscription.

SNS signs each message with the key of a certificate it serves from
https://sns.<region>.amazonaws.com/. The certificate is fetched only from
there, over TLS that urllib checks, which makes it trusted, as the SDKs of AWS
do it. The Lambda runtime has no cryptography package, so the RSA check
(PKCS #1 v1.5 with SHA-1 for SignatureVersion 1 and SHA-256 for 2) is done
here: a modular exponentiation and a comparison. The certificate is read just
far enough to find its public key.

A subscription is confirmed by a GET of its SubscribeURL, which must be the
ConfirmSubscription action of SNS in the region of the topic.
"""

import base64
import hashlib
import re
import urllib.request
from urllib.parse import parse_qs, urlsplit

TYPES = ("Notification", "SubscriptionConfirmation", "UnsubscribeConfirmation")
TOPIC_RE = re.compile(r"^arn:aws(?:-[a-z]+)*:sns:([a-z0-9-]+):(\d{12}):([A-Za-z0-9_-]{1,256}(?:\.fifo)?)$")
HOST_RE = re.compile(r"^sns\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?$")
# The fields signed, in order, by the type of the message.
SIGNED = {
    "Notification": ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type"),
    "SubscriptionConfirmation": ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type"),
    "UnsubscribeConfirmation": ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type"),
}
# DER of the DigestInfo before the hash (RFC 8017, 9.2).
DIGEST_INFO = {
    "1": (hashlib.sha1, bytes.fromhex("3021300906052b0e03021a05000414")),
    "2": (hashlib.sha256, bytes.fromhex("3031300d060960864801650304020105000420")),
}

_certificates = {}


class BadMessage(ValueError):
    pass


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "oncall-serverless"})
    with urllib.request.urlopen(request, timeout=10) as answer:
        return answer.read(100_000)


def topic_region(topic):
    found = TOPIC_RE.match(str(topic or ""))
    if not found:
        raise BadMessage("TopicArn is not the ARN of an SNS topic")
    return found.group(1)


def sns_url(url, region, path=None):
    """Whether url is https://sns.<region>.amazonaws.com/..."""
    parts = urlsplit(str(url or ""))
    host = HOST_RE.match(parts.hostname or "")
    if parts.scheme != "https" or not host or host.group(1) != region or parts.port not in (None, 443) or parts.username:
        return False
    return path is None or bool(re.fullmatch(path, parts.path))


def check(message, get=None):
    """The message if SNS sent and signed it; else BadMessage."""
    get = get or fetch
    if not isinstance(message, dict) or message.get("Type") not in TYPES:
        raise BadMessage("Not a message of SNS")
    region = topic_region(message.get("TopicArn"))
    version = str(message.get("SignatureVersion", ""))
    if version not in DIGEST_INFO:
        raise BadMessage("Unknown SignatureVersion")
    url = message.get("SigningCertURL") or message.get("SigningCertUrl") or ""
    if not sns_url(url, region, r"/[A-Za-z0-9._/-]+\.pem"):
        raise BadMessage("The certificate is not one of SNS")
    try:
        signature = base64.b64decode(message.get("Signature") or "", validate=True)
    except ValueError as exc:
        raise BadMessage("The signature is not base64") from exc
    if url not in _certificates:
        _certificates[url] = public_key(get(url))
    if not verify(_certificates[url], version, string_to_sign(message), signature):
        raise BadMessage("The signature does not match")
    return message


def string_to_sign(message):
    lines = []
    for field in SIGNED[message["Type"]]:
        if field in message and message[field] is not None:
            lines.append(f"{field}\n{message[field]}\n")
    return "".join(lines).encode("utf-8")


def verify(key, version, data, signature):
    modulus, exponent = key
    size = (modulus.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    value = int.from_bytes(signature, "big")
    if value >= modulus:
        return False
    hasher, prefix = DIGEST_INFO[version]
    digest = prefix + hasher(data).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return pow(value, exponent, modulus).to_bytes(size, "big") == expected


# The certificate -----------------------------------------------------------------

def der_items(data):
    """The (tag, value) items of a DER sequence's content."""
    items, at = [], 0
    while at < len(data):
        tag, length = data[at], data[at + 1]
        at += 2
        if length & 0x80:
            count = length & 0x7F
            if not 1 <= count <= 4:
                raise BadMessage("The certificate cannot be read")
            length = int.from_bytes(data[at:at + count], "big")
            at += count
        if at + length > len(data):
            raise BadMessage("The certificate cannot be read")
        items.append((tag, data[at:at + length]))
        at += length
    return items


def public_key(pem):
    """(modulus, exponent) of the RSA key of a PEM certificate."""
    text = pem.decode("ascii", "replace") if isinstance(pem, bytes) else str(pem)
    found = re.search(r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", text, re.S)
    if not found:
        raise BadMessage("The certificate cannot be read")
    try:
        der = base64.b64decode("".join(found.group(1).split()))
        certificate = der_items(der_items(der)[0][1])
        tbs = der_items(certificate[0][1])
        # version [0] is optional; then serial, algorithm, issuer, validity,
        # subject and the key.
        fields = tbs[1:] if tbs[0][0] == 0xA0 else tbs
        key_info = der_items(fields[5][1])
        bits = key_info[1][1]
        rsa = der_items(der_items(bits[1:])[0][1])
        return int.from_bytes(rsa[0][1], "big"), int.from_bytes(rsa[1][1], "big")
    except (IndexError, ValueError) as exc:
        raise BadMessage("The certificate cannot be read") from exc


# The subscription ---------------------------------------------------------------

def confirm(message, get=None):
    """Confirms the subscription of a checked SubscriptionConfirmation."""
    get = get or fetch
    url = message.get("SubscribeURL") or ""
    region = topic_region(message.get("TopicArn"))
    query = parse_qs(urlsplit(url).query)
    if not sns_url(url, region, r"/?") or query.get("Action") != ["ConfirmSubscription"] or query.get("TopicArn") != [message["TopicArn"]]:
        raise BadMessage("SubscribeURL is not the confirmation of SNS")
    get(url)
