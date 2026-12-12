"""Fakes of DynamoDB, EventBridge Scheduler and Lambda for the tests: enough
of each for the expressions that store.py, engine.py and oncall.py write."""

import copy
import re
from decimal import Decimal

from boto3.dynamodb.types import TypeDeserializer

import store


class ClientError(Exception):
    def __init__(self, code, reasons=None):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": code}}
        if reasons:
            self.response["CancellationReasons"] = reasons


def condition_match(condition, item):
    if condition is None:
        return True
    expression = condition.get_expression()
    operator, values = expression["operator"], expression["values"]
    if operator == "AND":
        return all(condition_match(value, item) for value in values)
    name, value = values[0].name, values[1] if len(values) > 1 else None
    current = item.get(name)
    if operator == "=":
        return current == value
    if operator == "begins_with":
        return str(current or "").startswith(value)
    if operator == ">":
        return current is not None and current > value
    raise AssertionError(operator)


def number(value):
    return Decimal(value) if isinstance(value, int) and not isinstance(value, bool) else value


def stored(item):
    """As DynamoDB keeps it: numbers as Decimal, lists of dicts too."""
    if isinstance(item, dict):
        return {key: stored(value) for key, value in item.items()}
    if isinstance(item, list):
        return [stored(value) for value in item]
    return number(item)


class FakeTable:
    def __init__(self):
        self.items = {}

    def key(self, item):
        return (item["pk"], item["sk"])

    def get_item(self, Key, ConsistentRead=False):
        item = self.items.get(self.key(Key))
        return {"Item": copy.deepcopy(item)} if item else {}

    def put_item(self, Item, ConditionExpression=None, **kwargs):
        current = self.items.get(self.key(Item))
        if ConditionExpression == "attribute_not_exists(pk)" and current is not None:
            raise ClientError("ConditionalCheckFailedException")
        self.items[self.key(Item)] = stored(copy.deepcopy(Item))

    def delete_item(self, Key, ConditionExpression=None, ExpressionAttributeValues=None, **kwargs):
        current = self.items.get(self.key(Key))
        if ConditionExpression and not self.check(ConditionExpression, current, {}, ExpressionAttributeValues or {}):
            raise ClientError("ConditionalCheckFailedException")
        self.items.pop(self.key(Key), None)

    def scan(self, **kwargs):
        return {"Items": [copy.deepcopy(item) for item in self.items.values()]}

    def query(self, KeyConditionExpression, IndexName=None, FilterExpression=None, ScanIndexForward=True, Limit=None,
              ExclusiveStartKey=None, **kwargs):
        items = [item for item in self.items.values() if condition_match(KeyConditionExpression, item)]
        sort = "gsi1sk" if IndexName else "sk"
        items = [item for item in items if sort in item]
        items.sort(key=lambda item: (item[sort], item["pk"]), reverse=not ScanIndexForward)
        if FilterExpression is not None:
            items = [item for item in items if condition_match(FilterExpression, item)]
        return {"Items": [copy.deepcopy(item) for item in items[:Limit or len(items)]]}

    def check(self, expression, item, names, values):
        def value_of(token):
            token = token.strip()
            if token.startswith(":"):
                return values[token]
            return (item or {}).get(names.get(token, token))

        for alternative in expression.split(" OR "):
            ok = True
            for part in alternative.split(" AND "):
                part = part.strip()
                if part.startswith("attribute_not_exists"):
                    ok = ok and item is None
                elif part.startswith("attribute_exists"):
                    ok = ok and item is not None
                else:
                    left, right = part.split(" = ")
                    ok = ok and item is not None and value_of(left) == number(value_of(right))
            if ok:
                return True
        return False

    def update_item(self, Key, UpdateExpression, ConditionExpression=None, ExpressionAttributeNames=None,
                    ExpressionAttributeValues=None, ReturnValues=None):
        names, values = ExpressionAttributeNames or {}, stored(ExpressionAttributeValues or {})
        current = self.items.get(self.key(Key))
        if ConditionExpression and not self.check(ConditionExpression, current, names, values):
            raise ClientError("ConditionalCheckFailedException")
        item = current if current is not None else dict(Key)
        for clause, body in re.findall(r"(SET|REMOVE|ADD)\s+(.*?)(?=\s+(?:SET|REMOVE|ADD)\s|$)", UpdateExpression):
            for part in [piece.strip() for piece in body.split(",")]:
                if clause == "SET":
                    name, value = [side.strip() for side in part.split(" = ")]
                    item[names.get(name, name)] = copy.deepcopy(values[value])
                elif clause == "REMOVE":
                    item.pop(names.get(part, part), None)
                else:
                    name, value = part.split()
                    name = names.get(name, name)
                    if isinstance(values[value], set):
                        item[name] = set(item.get(name) or set()) | values[value]
                    else:
                        item[name] = item.get(name, Decimal(0)) + values[value]
        self.items[self.key(Key)] = item
        return {"Attributes": copy.deepcopy(item)}

    def batch_writer(self):
        table = self

        class Batch:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def put_item(self, Item):
                table.put_item(Item=Item)

            def delete_item(self, Key):
                table.delete_item(Key=Key)

        return Batch()


class FakeClient:
    """transact_write_items of the dynamodb client over the fake table."""

    def __init__(self, fake):
        self.fake = fake
        self.deserializer = TypeDeserializer()

    def plain(self, data):
        return {key: self.deserializer.deserialize(value) for key, value in data.items()}

    def transact_write_items(self, TransactItems):
        writes = []
        for entry in TransactItems:
            put = entry["Put"]
            item = self.plain(put["Item"])
            if put.get("ConditionExpression"):
                current = self.fake.items.get(self.fake.key(item))
                values = self.plain(put.get("ExpressionAttributeValues") or {})
                if not self.fake.check(put["ConditionExpression"], current, {}, values):
                    raise ClientError("TransactionCanceledException", [{"Code": "ConditionalCheckFailed"}])
            writes.append(item)
        for item in writes:
            self.fake.items[self.fake.key(item)] = item


class FakeScheduler:
    def __init__(self):
        self.schedules = {}
        self.deleted = []

    def create_schedule(self, Name, **kwargs):
        if Name in self.schedules:
            raise ClientError("ConflictException")
        self.schedules[Name] = kwargs

    def delete_schedule(self, Name, GroupName):
        if Name not in self.schedules:
            raise ClientError("ResourceNotFoundException")
        self.deleted.append(Name)
        del self.schedules[Name]

    def get_paginator(self, operation):
        assert operation == "list_schedules"
        fake = self

        class Paginator:
            def paginate(self, GroupName):
                yield {"Schedules": [{"Name": name} for name, kwargs in fake.schedules.items() if kwargs.get("GroupName") == GroupName]}

        return Paginator()


class FakeLambda:
    def __init__(self):
        self.invoked = []

    def invoke(self, FunctionName, InvocationType, Payload):
        import json

        self.invoked.append(json.loads(Payload))


ENVIRONMENT = {
    "TABLE_NAME": "oncall",
    "SITE_URL": "https://oncall.example.com",
    "SCHEDULE_GROUP": "oncall",
    "ENGINE_FUNCTION": "oncall-engine",
    "ENGINE_FUNCTION_ARN": "arn:aws:lambda:eu-central-1:1:function:oncall-engine",
    "ENGINE_ROLE_ARN": "arn:aws:iam::1:role/oncall-engine-scheduler",
    "SENDER": "alert@oncall.example.com",
    "SMS_ORIGINATION": "",
    "VOICE_ORIGINATION": "",
    "TELEGRAM_PARAMETER": "",
    "WEBHOOKS": "true",
    "DEMO": "false",
    "USER_POOL_ID": "pool",
    "ADMIN_GROUP": "admins",
    "RELEASES_REPOSITORY": "",
}


def install():
    """Fresh fakes in store; returns them."""
    table = FakeTable()
    store._table = table
    store._client = FakeClient(table)
    store._scheduler = FakeScheduler()
    store._lambda = FakeLambda()
    return table, store._scheduler, store._lambda
