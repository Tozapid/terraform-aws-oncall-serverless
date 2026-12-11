"""Who is on call: rotations, schedules and their overrides.

Pure functions over plain dicts, so the API, the engine and the tests count
the same way. Times are aware datetimes; the items keep them as ISO strings.

A rotation hands the shift from one participant to the next every `length`
hours, days or weeks, from `start`, a wall-clock time in its `timezone`:

    {"type": "hourly" | "daily" | "weekly", "length": 1, "start": "2026-01-05T09:00",
     "timezone": "Europe/Berlin", "participants": ["a@x", "b@x"], "offset": 0}

A daily or weekly hand-off keeps its wall-clock time across a change of
daylight saving time; an hourly one counts real hours. `offset` moves the
order without moving the hand-off times: "make active" sets it.

A schedule puts users and rotations on call by rules in its time zone:

    {"timezone": "Europe/Berlin", "rules": [
        {"target": {"type": "user" | "rotation", "id": "..."},
         "days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"}]}

Days are 0 (Monday) to 6. A rule whose end is before its start runs over
midnight and counts on the day it starts; start == end is the whole day.

An override of a schedule, from `start` to `end` (UTC):
    add      puts `user` on call as well;
    remove   takes `user` off;
    replace  puts `user` on call instead of `replace`, while `replace` is on call.
"""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
ROTATION_TYPES = ("hourly", "daily", "weekly")
OVERRIDE_TYPES = ("add", "remove", "replace")


def zone(name):
    try:
        return ZoneInfo(name or "UTC")
    except (KeyError, ValueError):
        return UTC


def parse_time(value):
    """An ISO time as an aware datetime in UTC; a naive one is taken as UTC."""
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def iso(moment):
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def local_start(rotation):
    """The first hand-off of a rotation as a wall-clock time (naive)."""
    return datetime.fromisoformat(str(rotation["start"])[:16]).replace(tzinfo=None, second=0, microsecond=0)


def wall(moment, tz):
    """A UTC moment as wall-clock time in tz (naive)."""
    return moment.astimezone(tz).replace(tzinfo=None)


def localize(naive, tz):
    """A wall-clock time in tz as a UTC moment. A time that a change of
    daylight saving time skips counts as the moment just after the gap."""
    moment = naive.replace(tzinfo=tz)
    back = moment.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
    if back != naive:
        moment = (naive + timedelta(hours=1)).replace(tzinfo=tz)
    return moment.astimezone(UTC)


def shift_days(rotation):
    length = max(1, int(rotation.get("length") or 1))
    return length * (7 if rotation.get("type") == "weekly" else 1)


def shift_number(rotation, at):
    """The shift of the rotation at a moment, 0 the one from its start; a
    moment before the start is in a negative shift."""
    tz = zone(rotation.get("timezone"))
    start = local_start(rotation)
    if rotation.get("type") == "hourly":
        hours = (parse_time(at) - localize(start, tz)).total_seconds() / 3600
        return int(hours // max(1, int(rotation.get("length") or 1)))
    now = wall(parse_time(at), tz)
    days = (now.date() - start.date()).days
    if now.time() < start.time():
        days -= 1
    return days // shift_days(rotation)


def shift_start(rotation, number):
    """The moment shift `number` of the rotation begins."""
    tz = zone(rotation.get("timezone"))
    start = local_start(rotation)
    if rotation.get("type") == "hourly":
        return localize(start, tz) + timedelta(hours=number * max(1, int(rotation.get("length") or 1)))
    return localize(start + timedelta(days=number * shift_days(rotation)), tz)


def participant(rotation, number):
    people = rotation.get("participants") or []
    if not people:
        return None
    return people[(number + int(rotation.get("offset") or 0)) % len(people)]


def rotation_oncall(rotation, at):
    return participant(rotation, shift_number(rotation, at))


def active_offset(rotation, index, at):
    """The offset that puts participant `index` on call at `at`."""
    people = rotation.get("participants") or []
    if not people:
        return 0
    return (index - shift_number(rotation, at)) % len(people)


def rotation_shifts(rotation, start, end, limit=500):
    """The shifts of the rotation that overlap [start, end): user, start, end."""
    start, end = parse_time(start), parse_time(end)
    if not rotation.get("participants"):
        return []
    number = shift_number(rotation, start)
    shifts = []
    while len(shifts) < limit:
        begins, ends = shift_start(rotation, number), shift_start(rotation, number + 1)
        if begins >= end:
            break
        if ends > start:
            shifts.append({"user": participant(rotation, number), "start": iso(begins), "end": iso(ends)})
        number += 1
    return shifts


def parse_clock(value):
    hours, minutes = str(value or "00:00").split(":")[:2]
    return time(int(hours) % 24, int(minutes) % 60)


def rule_active(rule, local):
    """Whether a rule of a schedule counts at a wall-clock time."""
    days = set(int(day) for day in rule.get("days") or [])
    begins, ends = parse_clock(rule.get("start")), parse_clock(rule.get("end"))
    now = local.time()
    today = local.weekday()
    yesterday = (today - 1) % 7
    if begins == ends:
        if begins == time(0, 0):
            return today in days
        return (today in days and now >= begins) or (yesterday in days and now < begins)
    if begins < ends:
        return today in days and begins <= now < ends
    return (today in days and now >= begins) or (yesterday in days and now < ends)


def active_overrides(overrides, at):
    at = parse_time(at)
    return [one for one in overrides or [] if parse_time(one["start"]) <= at < parse_time(one["end"])]


def schedule_oncall(schedule, rotations, overrides, at):
    """The users on call in a schedule at a moment, in a stable order.

    rotations: the rotations the rules name, by id.
    """
    at = parse_time(at)
    local = wall(at, zone(schedule.get("timezone")))
    users = []
    for rule in schedule.get("rules") or []:
        if not rule_active(rule, local):
            continue
        target = rule.get("target") or {}
        if target.get("type") == "user":
            users.append(target.get("id"))
        elif target.get("type") == "rotation" and target.get("id") in rotations:
            users.append(rotation_oncall(rotations[target["id"]], at))
    users = [user for user in dict.fromkeys(users) if user]
    active = active_overrides(overrides, at)
    for one in active:
        if one.get("type") == "remove" and one.get("user") in users:
            users.remove(one["user"])
        elif one.get("type") == "replace" and one.get("replace") in users:
            users[users.index(one["replace"])] = one.get("user")
    for one in active:
        if one.get("type") == "add":
            users.append(one.get("user"))
    return [user for user in dict.fromkeys(users) if user]


def schedule_boundaries(schedule, rotations, overrides, start, end):
    """Every moment in [start, end) at which the people on call may change."""
    start, end = parse_time(start), parse_time(end)
    tz = zone(schedule.get("timezone"))
    moments = {start}
    first, last = wall(start, tz).date() - timedelta(days=1), wall(end, tz).date() + timedelta(days=1)
    day = first
    while day <= last:
        for rule in schedule.get("rules") or []:
            for clock in (rule.get("start"), rule.get("end")):
                moments.add(localize(datetime.combine(day, parse_clock(clock)), tz))
        day += timedelta(days=1)
    for rule in schedule.get("rules") or []:
        target = rule.get("target") or {}
        if target.get("type") == "rotation" and target.get("id") in rotations:
            for shift in rotation_shifts(rotations[target["id"]], start, end):
                moments.add(parse_time(shift["start"]))
    for one in overrides or []:
        moments.update((parse_time(one["start"]), parse_time(one["end"])))
    return sorted(moment for moment in moments if start <= moment < end)


def schedule_shifts(schedule, rotations, overrides, start, end):
    """The shifts of the schedule that overlap [start, end), by start: user,
    start, end. A shift that goes on past `end` ends there."""
    start, end = parse_time(start), parse_time(end)
    moments = schedule_boundaries(schedule, rotations, overrides, start, end) + [end]
    open_shifts = {}
    shifts = []
    for begins, ends in zip(moments, moments[1:]):
        users = schedule_oncall(schedule, rotations, overrides, begins)
        for user in list(open_shifts):
            if user not in users:
                shifts.append({"user": user, "start": iso(open_shifts.pop(user)), "end": iso(begins)})
        for user in users:
            open_shifts.setdefault(user, begins)
    for user, begins in open_shifts.items():
        shifts.append({"user": user, "start": iso(begins), "end": iso(end)})
    shifts.sort(key=lambda shift: (shift["start"], shift["user"]))
    return shifts


def next_handoff(rotation, at):
    return shift_start(rotation, shift_number(rotation, at) + 1)

