"""The escalation engine.

It runs when something happens to an alert (the API starts it in the
background) and when a timer of EventBridge Scheduler it set fires
(store.set_timer). Each run looks at one alert, does what is due by now and
sets the timer for the next thing due, so that nothing runs while nothing is
due:

  {"alert": n}                      do what is due for alert n;
  {"alert": n, "escalate": true}    move it to the next step at once;
  {"alert": n, "update": "acked" | "closed", "by": email}
                                    tell the people it was sent to, by the
                                    contact methods that want status updates;
  {"heartbeat": id, "service": id}  a heartbeat monitor may have expired.

An alert that is triggered walks its escalation policy, as GoAlert does: a
step reaches its targets (users; the people on call in a rotation or a
schedule at the moment the step begins; channels), each user is notified by
their notification rules (a contact method after a delay from the start of
the step), and after the delay of the step without an acknowledgement the
next step begins. After the last step the policy starts again `repeat` times
and then stops. An acknowledged or closed alert stops, and so does every
alert of a service in maintenance mode, until the mode ends.

The state of the escalation lives in the alert ("esc"): the step and the
round, when the step began, the users and channels it reached, and the keys
of the notifications already sent. A run saves the new state on condition
that nobody changed the alert meanwhile, then sends: a run that loses the
race starts again from what the other one saved, so nothing goes twice.
"""

import logging
from datetime import timedelta

import notify
import store

logger = logging.getLogger()
logger.setLevel(logging.INFO)

MAX_STEPS_PER_RUN = 50


def handler(event, context):
    if "heartbeat" in event:
        return heartbeat_expired(str(event.get("service", "")), str(event["heartbeat"]))
    if "alert" in event:
        number = int(event["alert"])
        if event.get("update") in ("acked", "closed"):
            status_updates(number, event["update"], event.get("by", ""))
        return process(number, escalate=bool(event.get("escalate")))
    logger.warning("unknown event %s", event)
    return {}


# Alerts ----------------------------------------------------------------------

def process(number, escalate=False, moment=None):
    for _ in range(5):
        alert = store.get_alert(number)
        if not alert:
            return {"alert": number, "gone": True}
        if alert.get("status") != "triggered":
            store.clear_timer(alert.get("timer"))
            if alert.get("timer"):
                store.table().update_item(Key={"pk": store.alert_pk(number), "sk": "META"}, UpdateExpression="REMOVE timer")
            return {"alert": number, "status": alert.get("status")}
        current = moment or store.now()
        plan = Plan(store.plain(alert), current)
        plan.run(escalate)
        try:
            save(alert, plan)
        except Exception as exc:
            if store.conditional_failed(exc):
                escalate = False
                continue
            raise
        deliver(plan)
        timer = alert.get("timer")
        if plan.wake:
            timer = store.set_timer(f"alert-{number}", plan.wake, {"alert": number}, current=timer)
        else:
            store.clear_timer(timer)
            timer = None
        store.table().update_item(
            Key={"pk": store.alert_pk(number), "sk": "META"},
            UpdateExpression="SET timer = :t" if timer else "REMOVE timer",
            **({"ExpressionAttributeValues": {":t": timer}} if timer else {}),
        )
        return {"alert": number, "sent": len(plan.sends), "wake": store.iso(plan.wake) if plan.wake else None}
    logger.warning("alert %s kept changing; the next run picks it up", number)
    return {"alert": number, "busy": True}


def save(alert, plan):
    store.table().update_item(
        Key={"pk": store.alert_pk(alert["id"]), "sk": "META"},
        UpdateExpression="SET esc = :e, version = :next",
        ConditionExpression="version = :v AND #s = :t",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":e": plan.esc, ":v": alert.get("version", 0), ":next": int(alert.get("version", 0)) + 1, ":t": "triggered"},
    )
    for event, message, extra in plan.logs:
        store.alert_log(alert["id"], event, message, **extra)


class Plan:
    """What a run of the engine does for one alert: the new state, the
    messages to send, the lines of the log, and when to run again."""

    def __init__(self, alert, moment):
        self.alert = alert
        self.now = moment
        self.esc = dict(alert.get("esc") or {})
        self.sends = []
        self.logs = []
        self.wake = None
        self.rules_cache = {}

    def log(self, event, message, **extra):
        self.logs.append((event, message, extra))

    def later(self, moment):
        if self.wake is None or moment < self.wake:
            self.wake = moment

    def run(self, escalate=False):
        service = store.entity("SVC", self.alert.get("service"))
        if not service:
            self.once("no_service", "The service of the alert is gone; nobody is notified")
            return
        until = service.get("maintenance_until")
        if until and store.parse(until) > self.now:
            self.once("maintenance", "The service is in maintenance mode; the escalation waits until it ends")
            self.later(store.parse(until))
            return
        policy = store.entity("POLICY", service.get("policy"))
        steps = store.plain(policy.get("steps") or []) if policy else []
        if not steps:
            self.once("no_policy", "The service has no escalation policy with steps; nobody is notified")
            return
        self.steps = steps
        self.repeat = int(policy.get("repeat") or 0)
        if not self.esc.get("started"):
            self.begin(0, 0, self.now)
        elif escalate:
            following = self.following() or (self.esc["step"], self.esc["cycle"] + 1)
            self.begin(*following, self.now)
        for _ in range(MAX_STEPS_PER_RUN):
            self.notify_step()
            if self.esc.get("done"):
                return
            step = self.steps[min(self.esc["step"], len(self.steps) - 1)]
            ends = store.parse(self.esc["started"]) + timedelta(minutes=max(1, int(step.get("delay") or 1)))
            if ends > self.now:
                self.later(ends)
                return
            following = self.following()
            if not following:
                self.esc["done"] = True
                self.log("exhausted", "The escalation policy has run its course; nobody else is notified")
                return
            self.begin(*following, ends)

    def once(self, event, message):
        """A line of the log that is written once per alert."""
        logged = set(self.esc.get("logged") or [])
        if event not in logged:
            logged.add(event)
            self.esc["logged"] = sorted(logged)
            self.log(event, message)

    def following(self):
        step, cycle = int(self.esc.get("step", 0)), int(self.esc.get("cycle", 0))
        if step + 1 < len(self.steps):
            return step + 1, cycle
        if cycle < self.repeat:
            return 0, cycle + 1
        return None

    def begin(self, step, cycle, moment):
        # The policy may have lost steps since the alert reached this one.
        step = min(int(step), len(self.steps) - 1)
        targets = self.steps[step].get("targets") or []
        users, channels = [], []
        for target in targets:
            if target.get("type") == "channel":
                channels.append(target.get("id"))
            else:
                users.extend(store.oncall_of(target, moment))
        users = [user for user in dict.fromkeys(users) if user]
        self.esc.update({"step": step, "cycle": cycle, "started": store.iso(moment), "users": users,
                         "channels": [one for one in dict.fromkeys(channels) if one], "channels_sent": False, "done": False})
        self.esc.setdefault("sent", [])
        round_text = f" (round {cycle + 1})" if cycle else ""
        who = ", ".join(users) if users else "nobody on call"
        self.log("escalated", f"Step {step + 1}{round_text}: {who}", step=step + 1)

    def rules_of(self, user):
        if user not in self.rules_cache:
            self.rules_cache[user] = user_rules(user)
        return self.rules_cache[user]

    def notify_step(self):
        started = store.parse(self.esc["started"])
        prefix = f"{self.esc['cycle']}.{self.esc['step']}"
        sent = set(self.esc.get("sent") or [])
        if not self.esc.get("channels_sent"):
            for channel_id in self.esc.get("channels") or []:
                channel = store.entity("CHAN", channel_id)
                if channel:
                    self.sends.append({"channel": store.plain(channel)})
            self.esc["channels_sent"] = True
        for user in self.esc.get("users") or []:
            rules = self.rules_of(user)
            if not rules and f"{prefix}.{user}.none" not in sent:
                sent.add(f"{prefix}.{user}.none")
                self.log("no_rules", f"{user} has no notification rules with a verified contact method", user=user)
            for rule, method in rules:
                key = f"{prefix}.{user}.{rule['id']}"
                if key in sent:
                    continue
                due = started + timedelta(minutes=int(rule.get("delay") or 0))
                if due <= self.now:
                    sent.add(key)
                    self.sends.append({"user": user, "method": method})
                else:
                    self.later(due)
        self.esc["sent"] = sorted(sent)


def user_rules(user):
    """The notification rules of a user whose contact method is verified,
    by delay: (rule, method) pairs."""
    items = store.plain(store.partition(f"USER#{user}"))
    methods = {item["id"]: item for item in items if item["sk"].startswith("CM#") and item.get("verified") and not item.get("disabled")}
    rules = [item for item in items if item["sk"].startswith("RULE#") and item.get("cm") in methods]
    rules.sort(key=lambda rule: (int(rule.get("delay") or 0), rule["id"]))
    return [(rule, methods[rule["cm"]]) for rule in rules]


# notified holds "<user>|<contact method>" and, for the channels that follow
# the status of an alert, "#channel|<channel>".
CHANNEL_MARK = "#channel"


def deliver(plan):
    alert = plan.alert
    links = {}
    notified = set()
    for send in plan.sends:
        if "channel" in send:
            channel = send["channel"]
            link = notify.act_link(alert, channel=channel["id"])
            status, error = notify.send(channel["type"], channel["value"], notify.alert_message(alert, link))
            outcome = "notified" if status in ("sent", "demo") else "failed"
            store.alert_log(alert["id"], outcome, f"Channel {channel.get('name', '')} ({channel['type']}): {status}" + (f" — {error}" if error else ""),
                            channel=channel["id"])
            if status in ("sent", "demo") and channel["type"] in notify.STATUS_CHANNEL_TYPES:
                notified.add(f"{CHANNEL_MARK}|{channel['id']}")
            continue
        user, method = send["user"], send["method"]
        if user not in links:
            links[user] = notify.act_link(alert, user=user)
        status, error = notify.send(method["type"], method["value"], notify.alert_message(alert, links[user]), user=user)
        outcome = "notified" if status in ("sent", "demo") else "failed"
        label = method.get("name") or method["type"]
        store.alert_log(alert["id"], outcome, f"{user} by {label} ({method['type']}): {status}" + (f" — {error}" if error else ""), user=user)
        if status in ("sent", "demo"):
            notified.add(f"{user}|{method['id']}")
    if notified:
        store.table().update_item(
            Key={"pk": store.alert_pk(alert["id"]), "sk": "META"},
            UpdateExpression="ADD notified :n",
            ExpressionAttributeValues={":n": notified},
        )


def status_updates(number, status, by):
    """Tells the people an alert was sent to that it was acknowledged or
    closed, by each contact method of theirs that wants status updates."""
    alert = store.get_alert(number)
    if not alert:
        return
    alert = store.plain(alert)
    message = notify.status_message(alert, status, by)
    done = set()
    for entry in sorted(alert.get("notified") or []):
        user, method_id = entry.split("|", 1)
        if entry in done:
            continue
        if user == CHANNEL_MARK:
            channel = store.entity("CHAN", method_id)
            if channel and channel.get("type") in notify.STATUS_CHANNEL_TYPES:
                done.add(entry)
                channel = store.plain(channel)
                notify.send(channel["type"], channel["value"], message)
            continue
        if user == by:
            continue
        method = store.get(f"USER#{user}", f"CM#{method_id}")
        if not method or not method.get("status_updates") or not method.get("verified"):
            continue
        done.add(entry)
        method = store.plain(method)
        notify.send(method["type"], method["value"], message, user=user)
    if done:
        store.alert_log(number, "status_update", f"Status update sent to {len(done)} contact method(s) and channel(s)")


# Heartbeat monitors ----------------------------------------------------------

def heartbeat_expired(service_id, heartbeat_id, moment=None):
    """The timer of a heartbeat monitor fired: if no heartbeat came within the
    interval, the monitor is unhealthy and raises an alert; else the timer is
    set for the new end of the interval."""
    moment = moment or store.now()
    monitor = store.get(f"SVC#{service_id}", f"HB#{heartbeat_id}")
    if not monitor or monitor.get("state") in (None, "inactive") or not monitor.get("last_ping"):
        return {"heartbeat": heartbeat_id, "idle": True}
    due = store.parse(monitor["last_ping"]) + timedelta(minutes=int(monitor.get("interval") or 15))
    if due > moment:
        timer = store.set_timer(f"hb-{heartbeat_id}", due, {"heartbeat": heartbeat_id, "service": service_id}, current=monitor.get("timer"))
        store.table().update_item(Key={"pk": f"SVC#{service_id}", "sk": f"HB#{heartbeat_id}"},
                                  UpdateExpression="SET timer = :t", ExpressionAttributeValues={":t": timer})
        return {"heartbeat": heartbeat_id, "wake": store.iso(due)}
    if monitor.get("state") == "unhealthy":
        return {"heartbeat": heartbeat_id, "unhealthy": True}
    try:
        store.table().update_item(
            Key={"pk": f"SVC#{service_id}", "sk": f"HB#{heartbeat_id}"},
            UpdateExpression="SET #s = :u REMOVE timer",
            ConditionExpression="#s = :h AND last_ping = :p",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={":u": "unhealthy", ":h": "healthy", ":p": monitor["last_ping"]},
        )
    except Exception as exc:
        if store.conditional_failed(exc):
            return {"heartbeat": heartbeat_id, "pinged": True}
        raise
    service = store.entity("SVC", service_id)
    if not service:
        return {"heartbeat": heartbeat_id, "gone": True}
    minutes = int(monitor.get("interval") or 15)
    alert, _ = store.create_alert(
        store.plain(service),
        f"Heartbeat monitor '{monitor.get('name', '')}' expired",
        f"No heartbeat came for {minutes} minutes; the last one was at {monitor['last_ping']}.",
        source="heartbeat", dedup=f"heartbeat:{heartbeat_id}",
    )
    process(int(alert["id"]))
    return {"heartbeat": heartbeat_id, "alert": int(alert["id"])}
