// The API of the static demo: lambda/oncall.py, engine.py and oncall_time.py
// as the page sees them, over the examples of seed/seed.json. The escalations
// run in the browser of the visitor and send nothing: the message log shows
// what would have gone out.
(function () {
  "use strict";

  const { site, serve, ApiError, refuse, wallClock, hex } = window.StaticDemo;

  const MINUTE = 60 * 1000;
  const HOUR = 60 * MINUTE;
  const DAY = 24 * HOUR;

  const ID = /^[0-9a-f]{12}$/;
  const EMAIL = /^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$/;
  const PHONE = /^\+[1-9]\d{6,14}$/;
  const CHAT = /^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$/;
  const CLOCK = /^([01]\d|2[0-3]):[0-5]\d$/;
  const LOCAL = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;
  const ZONE = /^[A-Za-z][A-Za-z0-9_+-]*(\/[A-Za-z0-9_+-]+){0,2}$/;
  const TOPIC = /^arn:aws[a-z-]*:sns:[a-z0-9-]+:\d{12}:[A-Za-z0-9_-]{1,256}(\.fifo)?$/;
  const METHOD_NAMES = { email: "Email", sms: "SMS", voice: "Voice call", telegram: "Telegram", webhook: "Webhook" };
  const CHANNEL_TYPES = ["slack", "telegram", "webhook", "sns"];
  const KEY_PATHS = { generic: "generic", grafana: "grafana", alertmanager: "prometheusalertmanager", sns: "sns" };
  const KINDS = ["service", "policy", "rotation", "schedule", "channel"];
  const PLURALS = { services: "service", policies: "policy", rotations: "rotation", schedules: "schedule", channels: "channel" };
  // What the items hold and their answers do not.
  const HIDDEN = { service: ["keys", "heartbeats"], schedule: ["overrides"], alert: ["esc", "notified", "wake", "logs"], method: ["code_sent"] };

  const fail = (status, code, message, detail = "") => { throw new ApiError(status, code, message, detail); };
  const notFound = () => fail(404, "not_found", "Not found");
  const badField = (field) => fail(400, "bad_field", "A field is not valid", field);
  const stamp = (moment = Date.now()) => new Date(moment).toISOString();
  const seconds = (moment) => stamp(moment).replace(/\.\d+Z$/, "Z");
  const newId = () => hex(6);
  const token = () => btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(24)))).replace(/\+/g, "-").replace(/\//g, "_");
  const without = (item, hidden) => Object.fromEntries(Object.entries(item).filter(([key]) => !(hidden || []).includes(key)));
  const unique = (list) => [...new Set(list.filter(Boolean))];
  const compare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  const address = () => location.origin;

  let data = null;

  // Values ---------------------------------------------------------------------

  function cleanEmail(value) {
    const email = String(value || "").trim().toLowerCase();
    if (!EMAIL.test(email)) fail(400, "bad_email", "An email address is needed");
    return email;
  }

  function cleanName(value, field = "name") {
    const name = String(value || "").split(/\s+/).filter(Boolean).join(" ");
    if (!name || name.length > 100) fail(400, "bad_name", "A name of up to 100 characters is needed", field);
    return name;
  }

  function cleanText(value, limit) {
    const text = String(value || "").replace(/\r\n/g, "\n").trim();
    if (text.length > limit) fail(400, "too_large", "Request too large");
    return text;
  }

  function cleanInt(value, low, high, field) {
    const number = typeof value === "number" || /^\s*-?\d+\s*$/.test(value) ? Math.trunc(Number(value)) : NaN;
    if (!(number >= low && number <= high)) badField(field);
    return number;
  }

  function cleanFlag(value) {
    if (typeof value !== "boolean") fail(400, "bad_flag", "A switch must be true or false");
    return value;
  }

  function cleanZone(value) {
    const zone = String(value || "");
    try {
      if (!ZONE.test(zone)) throw new RangeError();
      wallClock(new Date(), zone);
    } catch (error) {
      fail(400, "bad_zone", "Unknown time zone");
    }
    return zone;
  }

  function cleanValue(kind, value) {
    const text = String(value || "").trim();
    if (kind === "email") return cleanEmail(text);
    if (kind === "sns") {
      if (!TOPIC.test(text)) fail(400, "bad_topic", "The ARN of an SNS topic is needed, such as arn:aws:sns:eu-central-1:123456789012:alerts");
      return text;
    }
    if (kind === "sms" || kind === "voice") {
      const number = text.replace(/[\s().-]/g, "");
      if (!PHONE.test(number)) fail(400, "bad_phone", "A phone number in international format, such as +491701234567");
      return number;
    }
    if (kind === "telegram") {
      if (!CHAT.test(text)) fail(400, "bad_chat", "A Telegram chat id (digits) or @channel name");
      return text;
    }
    if (!/^https:\/\/\S+$/.test(text) || text.length > 2000) fail(400, "bad_url", "An https:// address is needed");
    return text;
  }

  function mask(kind, value) {
    if (["sms", "voice", "telegram"].includes(kind)) {
      return value.length > 5 ? value.slice(0, 3) + "•".repeat(value.length - 5) + value.slice(-2) : value;
    }
    if (kind === "webhook" || kind === "slack") {
      try {
        return new URL(value).host;
      } catch (error) {
        return value.slice(0, 40);
      }
    }
    return value;
  }

  // Who is on call (oncall_time.py) ----------------------------------------------

  // A wall-clock time is the number Date.UTC makes of it.
  function wall(moment, zone) {
    const clock = wallClock(new Date(moment), zone || "UTC");
    return Date.UTC(clock.year, clock.month - 1, clock.day, clock.hour, clock.minute) + (moment % MINUTE);
  }

  // A time that a change of daylight saving time skips counts as the moment
  // just after the gap, one that comes twice as the first.
  function localize(naive, zone) {
    const found = unique([naive - DAY, naive + DAY].map((near) => naive - (wall(near, zone) - near)))
      .filter((moment) => wall(moment, zone) === naive);
    return found.length ? Math.min(...found) : localize(naive + HOUR, zone);
  }

  const midnight = (naive) => Math.floor(naive / DAY) * DAY;
  // 0 is Monday; 1 January 1970 was a Thursday.
  const weekday = (naive) => (((Math.floor(naive / DAY) + 3) % 7) + 7) % 7;
  const clockMs = (value) => {
    const [hours, minutes] = String(value || "00:00").split(":").map(Number);
    return hours * HOUR + minutes * MINUTE;
  };
  const localStart = (rotation) => Date.parse(`${rotation.start.slice(0, 16)}:00Z`);
  const shiftDays = (rotation) => rotation.length * (rotation.type === "weekly" ? 7 : 1);

  function shiftNumber(rotation, at) {
    const start = localStart(rotation);
    if (rotation.type === "hourly") return Math.floor((at - localize(start, rotation.timezone)) / HOUR / rotation.length);
    const now = wall(at, rotation.timezone);
    const days = (midnight(now) - midnight(start)) / DAY - (now % DAY < start % DAY ? 1 : 0);
    return Math.floor(days / shiftDays(rotation));
  }

  function shiftStart(rotation, number) {
    const start = localStart(rotation);
    if (rotation.type === "hourly") return localize(start, rotation.timezone) + number * rotation.length * HOUR;
    return localize(start + number * shiftDays(rotation) * DAY, rotation.timezone);
  }

  function participant(rotation, number) {
    const people = rotation.participants;
    if (!people.length) return null;
    return people[(((number + (rotation.offset || 0)) % people.length) + people.length) % people.length];
  }

  const rotationOncall = (rotation, at) => (rotation.participants.length ? participant(rotation, shiftNumber(rotation, at)) : null);

  function rotationShifts(rotation, start, end, limit = 500) {
    const shifts = [];
    if (!rotation.participants.length) return shifts;
    for (let number = shiftNumber(rotation, start); shifts.length < limit; number += 1) {
      const [begins, ends] = [shiftStart(rotation, number), shiftStart(rotation, number + 1)];
      if (begins >= end) break;
      if (ends > start) shifts.push({ user: participant(rotation, number), start: seconds(begins), end: seconds(ends) });
    }
    return shifts;
  }

  function ruleActive(rule, local) {
    const [begins, ends, now] = [clockMs(rule.start), clockMs(rule.end), local % DAY];
    const today = rule.days.includes(weekday(local));
    const yesterday = rule.days.includes(weekday(local - DAY));
    if (begins < ends) return today && begins <= now && now < ends;
    if (begins === ends && !begins) return today;
    return (today && now >= begins) || (yesterday && now < ends);
  }

  function scheduleOncall(schedule, at) {
    const local = wall(at, schedule.timezone);
    let users = unique(schedule.rules.filter((rule) => ruleActive(rule, local)).map(({ target }) => {
      if (target.type === "user") return target.id;
      const rotation = find("rotation", target.id);
      return rotation && rotationOncall(rotation, at);
    }));
    const active = overrides(schedule).filter((one) => Date.parse(one.start) <= at && at < Date.parse(one.end));
    active.forEach((one) => {
      if (one.type === "remove") users = users.filter((user) => user !== one.user);
      if (one.type === "replace") users = users.map((user) => (user === one.replace ? one.user : user));
    });
    return unique([...users, ...active.filter((one) => one.type === "add").map((one) => one.user)]);
  }

  function scheduleShifts(schedule, start, end) {
    const zone = schedule.timezone;
    const moments = new Set([start]);
    const clocks = unique(schedule.rules.flatMap((rule) => [rule.start, rule.end]));
    for (let day = midnight(wall(start, zone)) - DAY; day <= midnight(wall(end, zone)) + DAY; day += DAY) {
      clocks.forEach((clock) => moments.add(localize(day + clockMs(clock), zone)));
    }
    schedule.rules.forEach(({ target }) => {
      const rotation = target.type === "rotation" && find("rotation", target.id);
      if (rotation) rotationShifts(rotation, start, end).forEach((shift) => moments.add(Date.parse(shift.start)));
    });
    overrides(schedule).forEach((one) => { moments.add(Date.parse(one.start)); moments.add(Date.parse(one.end)); });
    const sorted = [...moments].filter((moment) => start <= moment && moment < end).sort((a, b) => a - b);
    const open = new Map();
    const shifts = [];
    sorted.forEach((begins) => {
      const users = scheduleOncall(schedule, begins);
      [...open].forEach(([user, since]) => {
        if (users.includes(user)) return;
        shifts.push({ user, start: seconds(since), end: seconds(begins) });
        open.delete(user);
      });
      users.forEach((user) => { if (!open.has(user)) open.set(user, begins); });
    });
    open.forEach((since, user) => shifts.push({ user, start: seconds(since), end: seconds(end) }));
    return shifts.sort((a, b) => compare(a.start, b.start) || compare(a.user, b.user));
  }

  // Items ------------------------------------------------------------------------

  const find = (kind, id) => data[kind].find((item) => item.id === id);
  const listing = (kind) => [...data[kind]].sort((a, b) => compare(`${a.name.toLowerCase()}#${a.id}`, `${b.name.toLowerCase()}#${b.id}`));
  const overrides = (schedule) => schedule.overrides.filter((one) => Date.parse(one.end) > Date.now());
  const userList = () => Object.values(data.users).sort((a, b) => compare(`${a.name.toLowerCase()}#${a.email}`, `${b.name.toLowerCase()}#${b.email}`));
  const me = () => data.users[site.email];

  function findOr404(kind, id) {
    if (!ID.test(id || "")) notFound();
    return find(kind, id) || fail(404, `${kind}_not_found`, `No such ${kind}`);
  }

  function knownUser(email) {
    const clean = cleanEmail(email);
    if (!data.users[clean]) fail(400, "unknown_user", "No such user", clean);
    return clean;
  }

  function oncallOf(target, at) {
    if (target.type === "user") return [target.id];
    const item = target.type === "channel" ? null : find(target.type, target.id);
    if (!item) return [];
    return target.type === "rotation" ? [rotationOncall(item, at)] : scheduleOncall(item, at);
  }

  const describe = (targets) => targets.map((target) => {
    const item = target.type === "user" ? data.users[target.id] : find(target.type, target.id);
    return { ...target, name: item ? item.name : target.type === "user" ? target.id : "?" };
  });

  function cleanTarget(target, types) {
    if (!target || !types.includes(target.type)) fail(400, "bad_target", "A target is not valid");
    if (target.type === "user") return { type: "user", id: knownUser(target.id) };
    return { type: target.type, id: findOr404(target.type, target.id).id };
  }

  function cleanSteps(steps) {
    if (!Array.isArray(steps) || steps.length > 20) badField("steps");
    return steps.map((step) => {
      const targets = step.targets || [];
      if (!Array.isArray(targets) || targets.length > 20) badField("targets");
      return { delay: cleanInt(step.delay ?? 15, 1, 1440, "delay"), targets: targets.map((target) => cleanTarget(target, ["user", "rotation", "schedule", "channel"])) };
    });
  }

  function cleanRules(rules) {
    if (!Array.isArray(rules) || rules.length > 50) badField("rules");
    return rules.map((rule) => {
      const days = rule.days;
      if (!Array.isArray(days) || !days.length || days.some((day) => ![0, 1, 2, 3, 4, 5, 6].includes(day))) badField("days");
      ["start", "end"].forEach((key) => { if (!CLOCK.test(rule[key] || "")) badField(key); });
      return { target: cleanTarget(rule.target, ["user", "rotation"]), days: unique(days.map((day) => day + 1)).map((day) => day - 1).sort(), start: rule.start, end: rule.end };
    });
  }

  function cleanItem(kind, body, old) {
    const value = (key, otherwise) => body[key] ?? (old || {})[key] ?? otherwise;
    const fields = { name: cleanName(value("name")), description: cleanText(value("description", ""), 2000) };
    if (kind === "service") {
      fields.policy = value("policy", "") ? findOr404("policy", value("policy")).id : "";
      fields.maintenance_until = (old || {}).maintenance_until || "";
    } else if (kind === "policy") {
      fields.repeat = cleanInt(value("repeat", 0), 0, 5, "repeat");
      fields.steps = cleanSteps(value("steps", []));
    } else if (kind === "rotation") {
      const type = value("type", "weekly");
      const start = String(value("start", ""));
      const participants = value("participants", []);
      if (!["hourly", "daily", "weekly"].includes(type)) badField("type");
      if (!LOCAL.test(start) || Number.isNaN(Date.parse(`${start}:00Z`))) badField("start");
      if (!Array.isArray(participants) || participants.length > 100) badField("participants");
      Object.assign(fields, {
        type, start, length: cleanInt(value("length", 1), 1, 1000, "length"), timezone: cleanZone(value("timezone", "UTC")),
        participants: participants.map(knownUser),
      });
      fields.offset = old && String(fields.participants) === String(old.participants) ? old.offset || 0 : 0;
    } else if (kind === "schedule") {
      fields.timezone = cleanZone(value("timezone", "UTC"));
      fields.rules = cleanRules(value("rules", []));
    } else {
      const type = value("type");
      if (!CHANNEL_TYPES.includes(type)) fail(400, "bad_channel_type", "This kind of channel is not offered here");
      const kept = old && (!body.value || body.value === publicChannel(old).value);
      Object.assign(fields, { type, value: cleanValue(type, kept ? old.value : body.value) });
    }
    return fields;
  }

  // The address of a webhook is its secret.
  const publicChannel = (item) => (["slack", "webhook"].includes(item.type) ? { ...item, value: `${mask(item.type, item.value)}/…` } : { ...item });

  // The items that name this one.
  function usedBy(kind, id) {
    const is = (target) => target.type === kind && target.id === id;
    const names = (used, test) => listing(used).filter(test).map((item) => ({ kind: used, id: item.id, name: item.name }));
    return [
      ...names("policy", (policy) => policy.steps.some((step) => step.targets.some(is))),
      ...(kind === "rotation" || kind === "user" ? names("schedule", (schedule) => schedule.rules.some((rule) => is(rule.target))) : []),
      ...(kind === "policy" ? names("service", (service) => service.policy === id) : []),
    ];
  }

  function detailOf(kind, item) {
    const moment = Date.now();
    let detail = without(item, HIDDEN[kind]);
    if (kind === "policy") {
      detail.steps = item.steps.map((step) => ({ ...step, targets: describe(step.targets) }));
      detail.services = listing("service").filter((service) => service.policy === item.id).map(({ id, name }) => ({ id, name }));
    } else if (kind === "rotation") {
      detail.oncall = rotationOncall(item, moment);
      detail.shifts = rotationShifts(item, moment, moment + 60 * DAY, 12);
      detail.next_handoff = item.participants.length ? seconds(shiftStart(item, shiftNumber(item, moment) + 1)) : null;
    } else if (kind === "schedule") {
      detail.rules = item.rules.map((rule) => ({ ...rule, target: describe([rule.target])[0] }));
    } else if (kind === "channel") {
      detail = publicChannel(item);
    }
    return { ...detail, used_by: usedBy(kind, item.id) };
  }

  function itemRoute(kind, method, id, body) {
    if (!id && method === "GET") {
      return { items: listing(kind).map((item) => {
        if (kind === "rotation") return { ...item, oncall: rotationOncall(item, Date.now()) };
        return kind === "channel" ? publicChannel(item) : without(item, HIDDEN[kind]);
      }) };
    }
    if (!id && method === "POST") {
      const at = stamp();
      const item = { id: newId(), ...cleanItem(kind, body), created: at, modified: at, by: site.email };
      if (kind === "service") Object.assign(item, { keys: [], heartbeats: [] });
      if (kind === "schedule") item.overrides = [];
      data[kind].push(item);
      return [201, without(item, HIDDEN[kind])];
    }
    const item = findOr404(kind, id);
    if (method === "GET") return detailOf(kind, item);
    if (method === "PUT") {
      const policy = item.policy;
      Object.assign(item, cleanItem(kind, body, item), { modified: stamp(), by: site.email });
      if (kind === "service" && item.policy !== policy) wakeAlerts(item.id);
      return detailOf(kind, item);
    }
    if (method === "DELETE") {
      const used = usedBy(kind, item.id);
      if (used.length) fail(409, "in_use", "It is in use", used.map((one) => one.name).join(", "));
      data[kind] = data[kind].filter((one) => one !== item);
      return { deleted: item.id };
    }
    return notFound();
  }

  // Messages: nothing leaves the browser ---------------------------------------------

  function send(kind, type, value, text, at, { user = "", alert = 0 } = {}) {
    data.messages.unshift({ at: stamp(at), kind, type, destination: mask(type, value), status: "demo", user, alert, error: "", text: text.slice(0, 300) });
    data.messages.length = Math.min(data.messages.length, 1000);
  }

  // Alerts and their escalation (engine.py) ---------------------------------------------

  const openAlerts = () => data.alerts.filter((alert) => alert.status !== "closed").reverse();

  // Lines of one moment keep their order.
  function log(alert, at, event, message, extra = {}) {
    const last = alert.logs.length ? Date.parse(alert.logs[alert.logs.length - 1].at) : 0;
    alert.logs.push({ at: stamp(Math.max(at, last + 1)), event, message, ...without(extra, Object.keys(extra).filter((key) => !extra[key])) });
  }

  function createAlert(service, summary, details, source, dedup, at = Date.now(), who = "") {
    const open = data.alerts.find((alert) => alert.service === service.id && alert.dedup === dedup && alert.status !== "closed");
    if (open) return open;
    data.counter += 1;
    const alert = {
      id: data.counter, service: service.id, service_name: service.name, summary, details, status: "triggered", source, dedup,
      created: stamp(at), modified: stamp(at), esc: {}, notified: [], wake: null, logs: [],
    };
    data.alerts.push(alert);
    log(alert, at, "created", `Created via ${source}`, { who });
    return alert;
  }

  function setStatus(alert, status, by, via = "", at = Date.now()) {
    if (alert.status === status || alert.status === "closed") return;
    Object.assign(alert, { status, modified: stamp(at), wake: null });
    Object.assign(alert, status === "acked" ? { acked_by: by || via, acked: stamp(at) } : { closed_by: by || via, closed: stamp(at) });
    log(alert, at, status, (status === "acked" ? "Acknowledged" : "Closed") + (by ? ` by ${by}` : "") + (via ? ` (${via})` : ""), { who: by });
    statusUpdates(alert, status, by, at);
  }

  // Tells the people an alert was sent to what became of it.
  function statusUpdates(alert, status, by, at) {
    const text = `Alert #${alert.id} [${alert.service_name}] ${status === "acked" ? "acknowledged" : "closed"}${by ? ` by ${by}` : ""}: ${alert.summary}`;
    let sent = 0;
    unique(alert.notified).sort().forEach((entry) => {
      const [user, id] = entry.split("|");
      if (user === "#channel") {
        const channel = find("channel", id);
        if (!channel || channel.type !== "sns") return;
        send("status", channel.type, channel.value, text, at, { alert: alert.id });
      } else {
        const method = user !== by && data.users[user] && data.users[user].methods.find((one) => one.id === id);
        if (!method || !method.status_updates || !method.verified) return;
        send("status", method.type, method.value, text, at, { user, alert: alert.id });
      }
      sent += 1;
    });
    if (sent) log(alert, at, "status_update", `Status update sent to ${sent} contact method(s) and channel(s)`);
  }

  // One run of the engine for an alert: what is due at a moment, and when to
  // run again.
  function escalate(alert, at, next = false) {
    const esc = alert.esc;
    const later = (moment) => { alert.wake = alert.wake === null ? moment : Math.min(alert.wake, moment); };
    const once = (event, message) => {
      esc.logged = esc.logged || [];
      if (esc.logged.includes(event)) return;
      esc.logged.push(event);
      log(alert, at, event, message);
    };
    alert.wake = null;
    if (alert.status !== "triggered") return;
    const service = find("service", alert.service);
    if (!service) return void once("no_service", "The service of the alert is gone; nobody is notified");
    if (service.maintenance_until && Date.parse(service.maintenance_until) > at) {
      once("maintenance", "The service is in maintenance mode; the escalation waits until it ends");
      later(Date.parse(service.maintenance_until));
      return;
    }
    const policy = find("policy", service.policy);
    const steps = policy ? policy.steps : [];
    if (!steps.length) return void once("no_policy", "The service has no escalation policy with steps; nobody is notified");

    const following = () => {
      if (esc.step + 1 < steps.length) return [esc.step + 1, esc.cycle];
      return esc.cycle < policy.repeat ? [0, esc.cycle + 1] : null;
    };
    const begin = (number, cycle, moment) => {
      const step = Math.min(number, steps.length - 1);
      const targets = steps[step].targets;
      const users = unique(targets.filter((target) => target.type !== "channel").flatMap((target) => oncallOf(target, moment)));
      Object.assign(esc, {
        step, cycle, users, started: stamp(moment), done: false, sent: esc.sent || [], channels_sent: false,
        channels: unique(targets.filter((target) => target.type === "channel").map((target) => target.id)),
      });
      log(alert, moment, "escalated", `Step ${step + 1}${cycle ? ` (round ${cycle + 1})` : ""}: ${users.join(", ") || "nobody on call"}`, { step: step + 1 });
    };
    const short = `Alert #${alert.id} [${alert.service_name}]: ${alert.summary}`;
    const notify = () => {
      const started = Date.parse(esc.started);
      if (!esc.channels_sent) {
        esc.channels.map((id) => find("channel", id)).filter(Boolean).forEach((channel) => {
          send("alert", channel.type, channel.value, short, at, { alert: alert.id });
          log(alert, at, "notified", `Channel ${channel.name} (${channel.type}): demo`, { channel: channel.id });
          if (channel.type === "sns") alert.notified.push(`#channel|${channel.id}`);
        });
        esc.channels_sent = true;
      }
      esc.users.forEach((user) => {
        const { methods, rules } = data.users[user] || { methods: [], rules: [] };
        const usable = sortRules(rules).map((rule) => [rule, methods.find((one) => one.id === rule.cm && one.verified && !one.disabled)]).filter(([, method]) => method);
        const prefix = `${esc.cycle}.${esc.step}.${user}`;
        if (!usable.length && !esc.sent.includes(`${prefix}.none`)) {
          esc.sent.push(`${prefix}.none`);
          log(alert, at, "no_rules", `${user} has no notification rules with a verified contact method`, { user });
        }
        usable.forEach(([rule, method]) => {
          const key = `${prefix}.${rule.id}`;
          if (esc.sent.includes(key)) return;
          const due = started + rule.delay * MINUTE;
          if (due > at) return void later(due);
          esc.sent.push(key);
          send("alert", method.type, method.value, short, at, { user, alert: alert.id });
          log(alert, at, "notified", `${user} by ${method.name} (${method.type}): demo`, { user });
          alert.notified.push(`${user}|${method.id}`);
        });
      });
    };

    if (!esc.started) begin(0, 0, at);
    else if (next) begin(...(following() || [esc.step, esc.cycle + 1]), at);
    for (let run = 0; run < 50; run += 1) {
      notify();
      if (esc.done) return;
      const ends = Date.parse(esc.started) + steps[Math.min(esc.step, steps.length - 1)].delay * MINUTE;
      if (ends > at) return void later(ends);
      const step = following();
      if (!step) {
        esc.done = true;
        log(alert, at, "exhausted", "The escalation policy has run its course; nobody else is notified");
        return;
      }
      begin(...step, ends);
    }
  }

  const sortRules = (rules) => [...rules].sort((a, b) => a.delay - b.delay || compare(a.id, b.id));

  function wakeAlerts(service) {
    openAlerts().filter((alert) => alert.service === service && alert.status === "triggered").forEach((alert) => escalate(alert, Date.now()));
  }

  // The timers of the escalations: before every answer, all that came due
  // since the last one happens at its own time.
  function catchUp() {
    const now = Date.now();
    for (let run = 0; run < 500; run += 1) {
      const due = data.alerts.filter((alert) => alert.wake !== null && alert.wake <= now).sort((a, b) => a.wake - b.wake)[0];
      if (!due) return;
      escalate(due, due.wake);
    }
  }

  function act(id, action) {
    const alert = data.alerts.find((one) => one.id === Number(id)) || fail(404, "alert_not_found", "No such alert");
    if (action === "ack" || action === "close") {
      setStatus(alert, action === "ack" ? "acked" : "closed", site.email);
    } else if (action === "escalate") {
      if (alert.status === "closed") fail(400, "closed", "The alert is closed");
      if (alert.status === "acked") {
        Object.assign(alert, { status: "triggered", modified: stamp() });
        delete alert.acked_by;
        delete alert.acked;
      }
      log(alert, Date.now(), "escalate", `Escalated by ${site.email}`, { who: site.email });
      escalate(alert, Date.now(), true);
    } else {
      fail(400, "bad_action", "The action is ack, close or escalate");
    }
    return without(alert, HIDDEN.alert);
  }

  function alertDetail(id) {
    const alert = data.alerts.find((one) => one.id === Number(id)) || fail(404, "alert_not_found", "No such alert");
    const service = find("service", alert.service);
    const policy = service && find("policy", service.policy);
    const { esc } = alert;
    return {
      ...without(alert, HIDDEN.alert),
      logs: [...alert.logs].reverse(),
      policy: policy ? { id: policy.id, name: policy.name, steps: policy.steps.length } : null,
      escalation: esc.started ? { step: esc.step + 1, round: esc.cycle + 1, started: esc.started, users: esc.users, done: esc.done } : null,
      next: alert.status === "triggered" && alert.wake ? seconds(alert.wake) : null,
    };
  }

  function page(items, cursor, size) {
    const start = Number(cursor) || 0;
    return { items: items.slice(start, start + size), cursor: items.length > start + size ? String(start + size) : null };
  }

  function alertsRoute({ method, parts, query, body }) {
    const [, id, action] = parts;
    if (!id && method === "GET") {
      if (query.get("status") !== "closed") return { items: openAlerts().sort((a, b) => compare(b.created, a.created)).map((alert) => without(alert, HIDDEN.alert)), cursor: null };
      const closed = data.alerts.filter((alert) => alert.status === "closed" && (!query.get("service") || alert.service === query.get("service")));
      return page(closed.sort((a, b) => compare(b.created, a.created)).map((alert) => without(alert, HIDDEN.alert)), query.get("cursor"), 50);
    }
    if (!id && method === "POST") {
      const service = findOr404("service", body.service);
      const summary = String(body.summary || "").split(/\s+/).filter(Boolean).join(" ");
      if (!summary || summary.length > 200) badField("summary");
      const alert = createAlert(service, summary, cleanText(body.details, 6000), "manual", `manual:${newId()}`, Date.now(), site.email);
      escalate(alert, Date.now());
      return [201, without(alert, HIDDEN.alert)];
    }
    if (id === "bulk" && method === "POST") {
      if (!Array.isArray(body.ids) || !body.ids.length || body.ids.length > 100) fail(400, "bad_ids", "Pick up to 100 alerts");
      return { items: body.ids.map((one) => act(one, body.action)) };
    }
    if (!action && method === "GET") return alertDetail(id);
    if (action && method === "POST") return act(id, action);
    return notFound();
  }

  // Services ---------------------------------------------------------------------------

  const keyAnswer = (key) => ({ ...key, url: `${address()}/api/v2/${KEY_PATHS[key.type]}/incoming?token=${key.token}` });
  const monitorAnswer = (monitor) => ({ ...monitor, url: `${address()}/api/v2/heartbeat/${monitor.token}` });

  function serviceDetail(service) {
    const policy = find("policy", service.policy);
    const now = Date.now();
    return {
      ...without(service, HIDDEN.service),
      keys: service.keys.map(keyAnswer),
      heartbeats: service.heartbeats.map(monitorAnswer),
      policy_name: policy ? policy.name : "",
      oncall: policy ? policy.steps.map((step, index) => ({
        step: index + 1, delay: step.delay, targets: describe(step.targets),
        users: unique(step.targets.flatMap((target) => oncallOf(target, now))),
      })) : [],
      favorite: me().favorites.includes(service.id),
    };
  }

  function servicesRoute({ method, parts, body }) {
    const [, id, part, child] = parts;
    if (!id && method === "GET") {
      const count = (service, status) => data.alerts.filter((alert) => alert.service === service.id && alert.status === status).length;
      return { items: listing("service").map((service) => ({
        ...without(service, HIDDEN.service),
        policy_name: (find("policy", service.policy) || { name: "" }).name,
        alerts: { triggered: count(service, "triggered"), acked: count(service, "acked") },
        favorite: me().favorites.includes(service.id),
      })) };
    }
    if (!id || (!part && method === "PUT")) return itemRoute("service", method, id, body);
    const service = findOr404("service", id);
    if (!part && method === "GET") return serviceDetail(service);
    if (!part && method === "DELETE") {
      openAlerts().filter((alert) => alert.service === service.id).forEach((alert) => setStatus(alert, "closed", "", "service deleted"));
      data.service = data.service.filter((one) => one !== service);
      Object.values(data.users).forEach((user) => { user.favorites = user.favorites.filter((one) => one !== service.id); });
      return { deleted: service.id };
    }
    if (part === "maintenance" && method === "PUT") {
      const minutes = cleanInt(body.minutes ?? 0, 0, 7 * 24 * 60, "minutes");
      service.maintenance_until = minutes ? stamp(Date.now() + minutes * MINUTE) : "";
      wakeAlerts(service.id);
      return { maintenance_until: service.maintenance_until };
    }
    if (part !== "keys" && part !== "heartbeats") return notFound();
    const answer = part === "keys" ? keyAnswer : monitorAnswer;
    if (!child && method === "POST") {
      if (part === "keys" && !KEY_PATHS[body.type]) fail(400, "bad_key_type", "The type is generic, grafana, alertmanager or sns");
      if (service[part].length >= 20) fail(400, "too_many", "Too many items; delete one first");
      const item = { id: newId(), name: cleanName(body.name), token: token(), created: stamp() };
      Object.assign(item, part === "keys" ? { type: body.type } : { interval: cleanInt(body.interval ?? 15, 1, 10080, "interval"), state: "inactive" });
      service[part].push(item);
      return [201, answer(item)];
    }
    const item = service[part].find((one) => one.id === child) || notFound();
    if (method === "DELETE") {
      service[part] = service[part].filter((one) => one !== item);
      return { deleted: child };
    }
    if (method === "PUT" && part === "heartbeats") {
      if ("name" in body) item.name = cleanName(body.name);
      if ("interval" in body) item.interval = cleanInt(body.interval, 1, 10080, "interval");
      return answer(item);
    }
    return notFound();
  }

  // Schedules, rotations and channels -----------------------------------------------------

  function scheduleDetail(schedule, query) {
    const start = query.get("from") ? Date.parse(query.get("from")) : midnight(Date.now());
    if (Number.isNaN(start)) badField("from");
    return {
      ...detailOf("schedule", schedule),
      overrides: overrides(schedule).sort((a, b) => compare(a.start, b.start)),
      shifts: scheduleShifts(schedule, start, start + cleanInt(query.get("days") || 14, 1, 62, "days") * DAY),
      oncall: scheduleOncall(schedule, Date.now()),
      from: stamp(start),
    };
  }

  function createOverride(schedule, body) {
    if (!["add", "remove", "replace"].includes(body.type)) badField("type");
    const user = knownUser(body.user);
    const replace = body.type === "replace" ? knownUser(body.replace) : "";
    const [start, end] = [Date.parse(body.start), Date.parse(body.end)];
    if (Number.isNaN(start) || Number.isNaN(end)) badField("start");
    if (end <= start || end <= Date.now() || end - start > 366 * DAY) fail(400, "bad_period", "The end has to be after the start, in the future and within a year");
    const item = { id: newId(), type: body.type, user, replace, start: stamp(start), end: stamp(end), by: site.email };
    schedule.overrides.push(item);
    return [201, item];
  }

  function itemsRoute(kind, { method, parts, query, body }) {
    const [, id, part, child] = parts;
    if (kind === "schedule" && id && !part && method === "GET") return scheduleDetail(findOr404(kind, id), query);
    if (!part) return itemRoute(kind, method, id, body);
    const item = findOr404(kind, id);
    if (kind === "rotation" && part === "active" && method === "POST") {
      const people = item.participants.length;
      const index = cleanInt(body.index, 0, Math.max(0, people - 1), "index");
      const now = Date.now();
      item.offset = people ? (((index - shiftNumber(item, now)) % people) + people) % people : 0;
      item.modified = stamp(now);
      return detailOf(kind, item);
    }
    if (kind === "schedule" && part === "overrides" && !child && method === "POST") return createOverride(item, body);
    if (kind === "schedule" && part === "overrides" && child && method === "DELETE") {
      if (!item.overrides.some((one) => one.id === child)) notFound();
      item.overrides = item.overrides.filter((one) => one.id !== child);
      return { deleted: child };
    }
    if (kind === "channel" && part === "test" && method === "POST") {
      send("test", item.type, item.value, `Test message from ${address()} to the channel ${item.name}.`, Date.now());
      return { status: "demo", error: "" };
    }
    return notFound();
  }

  // Users -----------------------------------------------------------------------------------

  function userOncall(email) {
    const now = Date.now();
    const rotations = listing("rotation").filter((item) => item.participants.includes(email))
      .map((item) => ({ id: item.id, name: item.name, now: rotationOncall(item, now) === email }));
    const schedules = listing("schedule").filter((item) => scheduleOncall(item, now).includes(email)).map(({ id, name }) => ({ id, name }));
    const ids = new Set([email, ...rotations.map((item) => item.id)]);
    const reached = new Set([...ids, ...data.schedule.filter((item) => item.rules.some((rule) => ids.has(rule.target.id))).map((item) => item.id)]);
    const policies = listing("policy").filter((item) => item.steps.some((step) => step.targets.some((target) => reached.has(target.id)))).map(({ id, name }) => ({ id, name }));
    return { schedules, rotations, policies, now: Boolean(schedules.length) || rotations.some((item) => item.now) };
  }

  function oncallNow() {
    const now = Date.now();
    const found = {};
    const add = (user, list, item) => {
      found[user] = found[user] || { rotations: [], schedules: [] };
      found[user][list].push({ id: item.id, name: item.name });
    };
    listing("rotation").forEach((item) => { const user = rotationOncall(item, now); if (user) add(user, "rotations", item); });
    listing("schedule").forEach((item) => scheduleOncall(item, now).forEach((user) => add(user, "schedules", item)));
    return Object.keys(found).sort().map((email) => ({ email, name: (data.users[email] || { name: "" }).name, ...found[email] }));
  }

  const calendarUrl = (user) => `${address()}/api/calendar/${user.calendar}.ics`;

  // Signed in is the administrator, who sees and changes everybody.
  function usersRoute({ method, parts, body }) {
    const [, email, part, id, action] = parts;
    if (!email && method === "GET") return { items: userList().map(({ email: address, name }) => ({ email: address, name })) };
    const user = (email && data.users[cleanEmail(email)]) || fail(404, "user_not_found", "No such user");
    const own = user.email === site.email;
    if (!part && method === "GET") {
      return {
        email: user.email, name: user.name, timezone: user.timezone,
        methods: user.methods.map((item) => without(item, HIDDEN.method)), rules: sortRules(user.rules), editable: true,
        oncall: userOncall(user.email), ...(own && user.calendar ? { calendar: calendarUrl(user) } : {}),
      };
    }
    if (part === "calendar" && method === "POST") {
      if (!own) fail(403, "not_yours", "Only the user or an administrator may change this");
      user.calendar = token();
      return { calendar: calendarUrl(user) };
    }
    const method_ = (one) => user.methods.find((item) => item.id === one) || fail(404, "method_not_found", "No such contact method");
    if (part === "methods" && !id && method === "POST") {
      if (!METHOD_NAMES[body.type]) fail(400, "bad_method_type", "This kind of contact method is not offered here");
      if (user.methods.length >= 20) fail(400, "too_many", "Too many items; delete one first");
      const item = {
        id: newId(), type: body.type, value: cleanValue(body.type, body.value), name: cleanName(body.name || METHOD_NAMES[body.type]),
        verified: true, status_updates: Boolean(body.status_updates), created: stamp(),
      };
      user.methods.push(item);
      return [201, item];
    }
    if (part === "methods" && id) {
      const item = method_(id);
      if (!action && method === "PUT") {
        if ("name" in body) item.name = cleanName(body.name);
        ["status_updates", "disabled"].forEach((key) => { if (key in body) item[key] = cleanFlag(body[key]); });
        return without(item, HIDDEN.method);
      }
      if (!action && method === "DELETE") {
        user.methods = user.methods.filter((one) => one !== item);
        user.rules = user.rules.filter((rule) => rule.cm !== item.id);
        return { deleted: id };
      }
      if (action === "code" && method === "POST") return { sent: false, verified: true };
      if (action === "verify" && method === "POST") return { verified: true };
      if (action === "test" && method === "POST") {
        if (Date.now() - (item.code_sent || 0) < MINUTE) fail(429, "wait", "Wait a minute before the next code");
        item.code_sent = Date.now();
        send("test", item.type, item.value, `Test message from ${address()}: this contact method works.`, Date.now(), { user: user.email });
        return { status: "demo", error: "" };
      }
    }
    if (part === "rules" && !id && method === "POST") {
      const cm = method_(body.cm).id;
      const delay = cleanInt(body.delay ?? 0, 0, 1440, "delay");
      if (user.rules.length >= 30) fail(400, "too_many", "Too many items; delete one first");
      if (user.rules.some((rule) => rule.cm === cm && rule.delay === delay)) fail(409, "exists", "Such a rule is already there");
      const rule = { id: newId(), cm, delay };
      user.rules.push(rule);
      return [201, rule];
    }
    if (part === "rules" && id && method === "DELETE") {
      user.rules = user.rules.filter((rule) => rule.id !== id);
      return { deleted: id };
    }
    return notFound();
  }

  function saveProfile(body) {
    const user = me();
    user.name = cleanName(body.name ?? user.name);
    user.timezone = (body.timezone ?? user.timezone) ? cleanZone(body.timezone ?? user.timezone) : "";
    return { email: user.email, name: user.name, timezone: user.timezone };
  }

  // The accounts of Cognito, to look at.
  const accounts = () => Object.keys(data.users).sort().map((email) => ({
    email, status: "CONFIRMED", enabled: true, created: data.users[email].created,
    admin: email === site.email || email === "alice@example.com", mfa: ["alice@example.com", "dmitry@example.com"].includes(email), self: email === site.email,
  }));

  // The examples -----------------------------------------------------------------------------

  function seed(moment) {
    const examples = JSON.parse(JSON.stringify(site.seed).replaceAll("{demo}", site.email));
    const now = moment.getTime();
    const at = stamp(now);
    const ids = {};
    data = { users: {}, alerts: [], messages: [], counter: 0 };
    KINDS.forEach((kind) => { data[kind] = []; });
    const add = (kind, { key, name, description = "" }, fields) => {
      const item = { id: newId(), name, description, ...fields, created: at, modified: at, by: "seed" };
      ids[`${kind}:${key}`] = item.id;
      data[kind].push(item);
      return item;
    };
    const target = ({ type, key }) => ({ type, id: type === "user" ? key : ids[`${type}:${key}`] });

    examples.users.forEach(({ email, name, timezone, methods, rules }) => {
      const own = methods.map((method) => ({ id: newId(), ...method, verified: true, status_updates: Boolean(method.status_updates), created: at }));
      data.users[email] = { email, name, timezone, created: at, favorites: [], methods: own, rules: rules.map((rule) => ({ id: newId(), cm: own[rule.method].id, delay: rule.delay })) };
    });
    examples.channels.forEach((item) => add("channel", item, { type: item.type, value: item.value }));
    const monday = midnight(now) - weekday(now) * DAY;
    examples.rotations.forEach((item) => add("rotation", item, {
      type: item.type, length: item.length, timezone: item.timezone, participants: item.participants, offset: 0,
      start: `${stamp(monday + item.start_days * DAY).slice(0, 10)}T${item.start_time}`,
    }));
    examples.schedules.forEach((item) => add("schedule", item, {
      timezone: item.timezone,
      rules: item.rules.map((rule) => ({ ...rule, target: target(rule.target) })),
      overrides: item.overrides.map((one) => ({
        id: newId(), type: one.type, user: one.user, replace: one.replace || "", start: stamp(now + one.start_hours * HOUR), end: stamp(now + one.end_hours * HOUR), by: "seed",
      })),
    }));
    examples.policies.forEach((item) => add("policy", item, {
      repeat: item.repeat, steps: item.steps.map((step) => ({ delay: step.delay, targets: step.targets.map(target) })),
    }));
    examples.services.forEach((item) => {
      const service = add("service", item, {
        policy: ids[`policy:${item.policy}`], maintenance_until: "",
        keys: item.keys.map((key) => ({ id: newId(), ...key, token: token(), created: at })),
        heartbeats: item.heartbeats.map((monitor) => ({
          id: newId(), ...monitor, token: token(), created: at,
          ...(monitor.state === "inactive" ? {} : { last_ping: stamp(now - (monitor.interval + 95) * MINUTE) }),
        })),
      });
      if (item.favorite) data.users[site.email].favorites.push(service.id);
    });
    const services = Object.fromEntries(examples.services.map(({ key }) => [key, find("service", ids[`service:${key}`])]));
    examples.alerts.forEach((item) => {
      const raised = now - item.minutes_ago * MINUTE;
      const dedup = (item.dedup || `auto:${newId()}`).replace(/\{hb:(\w+):(\d+)\}/, (match, key, index) => services[key].heartbeats[index].id);
      const alert = createAlert(services[item.service], item.summary, item.details, item.source, dedup, raised);
      if (item.status === "triggered") return void escalate(alert, raised);
      log(alert, raised, "escalated", `Step 1: ${item.by}`, { step: 1 });
      log(alert, raised + 2000, "notified", `${item.by} by Email (email): demo`, { user: item.by });
      setStatus(alert, "acked", item.by, "", raised + 3 * MINUTE);
      if (item.status === "closed") setStatus(alert, "closed", item.by, "", raised + Math.min(item.minutes_ago - 1, 40) * MINUTE);
    });
    return data;
  }

  // Requests -----------------------------------------------------------------------------------

  function handle(request, state) {
    data = state;
    catchUp();
    const { method, path, parts, query, body } = request;
    const [first, second] = parts;
    switch (`${method} ${path}`) {
      case "GET /me":
        return {
          email: site.email, name: me().name, timezone: me().timezone, admin: true, demo: true,
          channels: Object.fromEntries([...Object.keys(METHOD_NAMES), "slack", "sns"].map((kind) => [kind, true])),
          sns_topics: [], favorites: me().favorites,
        };
      case "PUT /me": return saveProfile(body);
      case "GET /oncall": return { items: oncallNow() };
      case "GET /admin/messages": return page(data.messages, query.get("cursor"), 100);
      case "GET /admin/users": return { items: accounts() };
      case "GET /version":
        return {
          version: site.version, repository: site.repository, url: `https://github.com/${site.repository}/releases`,
          latest: site.version, newer: [], checked_at: stamp(), error: null,
        };
    }
    if (first === "admin") refuse();
    // The links of the notifications, which are not sent.
    if (first === "public") fail(404, "link_expired", "The link has expired or is not valid");
    if (first === "favorites" && second && (method === "PUT" || method === "DELETE")) {
      me().favorites = me().favorites.filter((id) => id !== second).concat(method === "PUT" ? [findOr404("service", second).id] : []);
      return { favorites: me().favorites };
    }
    if (first === "alerts") return alertsRoute(request);
    if (first === "users") return usersRoute(request);
    if (first === "services") return servicesRoute(request);
    if (PLURALS[first]) return itemsRoute(PLURALS[first], request);
    return notFound();
  }

  serve({ seed, handle });
})();
