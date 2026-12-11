import base64
import os
import unittest

import fakes

os.environ.update(fakes.ENVIRONMENT)

import sns_message  # noqa: E402

# A test RSA key of two Mersenne primes: no cryptography package needed.
P, Q = 2 ** 521 - 1, 2 ** 607 - 1
N, E = P * Q, 65537
D = pow(E, -1, (P - 1) * (Q - 1))
TOPIC = "arn:aws:sns:eu-central-1:123456789012:alerts"
CERT_URL = "https://sns.eu-central-1.amazonaws.com/SimpleNotificationService-0000.pem"


def der(tag, content):
    size = len(content)
    if size < 0x80:
        head = bytes([size])
    else:
        raw = size.to_bytes((size.bit_length() + 7) // 8, "big")
        head = bytes([0x80 | len(raw)]) + raw
    return bytes([tag]) + head + content


def der_int(value):
    raw = value.to_bytes(value.bit_length() // 8 + 1, "big")
    return der(0x02, raw)


def certificate():
    """A certificate shaped as X.509 just enough for public_key."""
    algorithm = der(0x30, der(0x06, bytes.fromhex("2a864886f70d010101")) + der(0x05, b""))
    key = der(0x30, algorithm + der(0x03, b"\x00" + der(0x30, der_int(N) + der_int(E))))
    name = der(0x30, b"")
    tbs = der(0x30, der(0xA0, der_int(2)) + der_int(1) + algorithm + name + der(0x30, b"") + name + key)
    body = der(0x30, tbs + algorithm + der(0x03, b"\x00"))
    return ("-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(body).decode() + "-----END CERTIFICATE-----\n").encode()


def sign(message, version="1"):
    hasher, prefix = sns_message.DIGEST_INFO[version]
    digest = prefix + hasher(sns_message.string_to_sign(message)).digest()
    size = (N.bit_length() + 7) // 8
    padded = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    signature = pow(int.from_bytes(padded, "big"), D, N).to_bytes(size, "big")
    return {**message, "SignatureVersion": version, "SigningCertURL": CERT_URL, "Signature": base64.b64encode(signature).decode()}


def notification(text, subject=None, topic=TOPIC, version="1"):
    message = {"Type": "Notification", "MessageId": "m-1", "TopicArn": topic, "Message": text, "Timestamp": "2026-01-06T12:00:00.000Z"}
    if subject:
        message["Subject"] = subject
    return sign(message, version)


def confirmation(topic=TOPIC):
    url = f"https://sns.eu-central-1.amazonaws.com/?Action=ConfirmSubscription&TopicArn={topic}&Token=abc"
    return sign({"Type": "SubscriptionConfirmation", "MessageId": "m-0", "TopicArn": topic, "Token": "abc",
                 "Message": "You have chosen to subscribe", "SubscribeURL": url, "Timestamp": "2026-01-06T12:00:00.000Z"})


class FakeFetch:
    def __init__(self):
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        return certificate() if url.endswith(".pem") else b"<ConfirmSubscriptionResponse/>"


class SnsMessageTest(unittest.TestCase):
    def setUp(self):
        sns_message._certificates.clear()
        self.fetch = FakeFetch()

    def test_reads_the_key_of_the_certificate(self):
        self.assertEqual(sns_message.public_key(certificate()), (N, E))

    def test_both_signature_versions_pass(self):
        for version in ("1", "2"):
            message = notification("Disk full", version=version)
            self.assertIs(sns_message.check(message, get=self.fetch), message)
        # The certificate is fetched once.
        self.assertEqual(self.fetch.urls, [CERT_URL])

    def test_a_changed_message_fails(self):
        message = {**notification("Disk full"), "Message": "Disk fine"}
        with self.assertRaisesRegex(sns_message.BadMessage, "does not match"):
            sns_message.check(message, get=self.fetch)

    def test_the_certificate_has_to_come_from_sns(self):
        for url in ("https://evil.example.com/cert.pem", "http://sns.eu-central-1.amazonaws.com/x.pem",
                    "https://sns.us-east-1.amazonaws.com/x.pem", "https://sns.eu-central-1.amazonaws.com.evil.com/x.pem"):
            message = {**notification("x"), "SigningCertURL": url}
            with self.assertRaises(sns_message.BadMessage, msg=url):
                sns_message.check(message, get=self.fetch)
        self.assertEqual(self.fetch.urls, [])

    def test_confirm_fetches_only_the_url_of_sns(self):
        message = confirmation()
        sns_message.check(message, get=self.fetch)
        sns_message.confirm(message, get=self.fetch)
        self.assertEqual(self.fetch.urls[-1], message["SubscribeURL"])
        with self.assertRaises(sns_message.BadMessage):
            sns_message.confirm({**message, "SubscribeURL": "https://evil.example.com/?Action=ConfirmSubscription"}, get=self.fetch)
