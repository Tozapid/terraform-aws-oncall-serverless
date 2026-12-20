// On-call: alerts, services with their integrations and heartbeat monitors,
// escalation policies, rotations, schedules with overrides, users with their
// contact methods and notification rules, and channels.
// The page signs in with Cognito and calls /api with the ID token; the API is
// in lambda/oncall.py. The texts are in i18n.js: the English text is the key.
// A link of a notification (#/act/<token>) opens without a sign-in.
(function () {
  const config = window.ONCALL_CONFIG || {};
  // Visitors of a demo with a server share one account: none may change its
  // password or lock it behind their own authenticator app. The static demo
  // shows every section; its answers refuse what it cannot do.
  const shared = config.demo && !config.demo.static;
  const I18n = window.OncallI18n;
  const t = I18n.t;
  const root = document.getElementById("root");
  const REPOSITORY = "https://github.com/Tozapid/terraform-aws-oncall-serverless";
  const REFRESH_MS = 20000;
  const DAYS = [0, 1, 2, 3, 4, 5, 6];
  const NAV = [
    ["alerts", "Alerts"],
    ["services", "Services"],
    ["policies", "Escalation policies"],
    ["rotations", "Rotations"],
    ["schedules", "Schedules"],
    ["users", "Users"],
    ["channels", "Channels"],
  ];
  const METHOD_TYPES = {
    email: "Email",
    sms: "SMS",
    voice: "Voice call",
    telegram: "Telegram",
    webhook: "Webhook",
    slack: "Slack",
    sns: "Amazon SNS",
  };
  const KEY_TYPES = { generic: "Generic API", grafana: "Grafana", alertmanager: "Prometheus Alertmanager", sns: "Amazon SNS" };
  const TARGET_TYPES = { user: "User", rotation: "Rotation", schedule: "Schedule", channel: "Channel" };
  const ROTATION_TYPES = { hourly: "Hourly", daily: "Daily", weekly: "Weekly" };
  const OVERRIDE_TYPES = { add: "Add", remove: "Remove", replace: "Replace" };
  const STATUS = { triggered: "Unacknowledged", acked: "Acknowledged", closed: "Closed" };
  const STATUS_CLASS = { triggered: "bad", acked: "warn", closed: "ok" };
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

  const state = {
    me: null,
    admin: false,
    users: new Map(),
    lists: {},
    refresh: null,
  };
  let pool = null;
  let toastTimer = null;

  // Page helpers -----------------------------------------------------------

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([key, value]) => {
      if (value == null || value === false) return;
      if (key === "class") node.className = value;
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
      else if (key === "value") node.value = value;
      // The policy of the page refuses a style attribute, but not this.
      else if (key === "style") node.style.cssText = value;
      else node.setAttribute(key, value === true ? "" : value);
    });
    [children].flat(2).forEach((child) => {
      if (child == null || child === false) return;
      node.append(child.nodeType ? child : document.createTextNode(String(child)));
    });
    return node;
  }

  // replaceChildren() turns null into the text "null"; empty parts are left out.
  function fill(node, children) {
    node.replaceChildren(...[].concat(children).filter((child) => child != null && child !== false));
  }

  function icon(name) {
    const paths = {
      close: "M6 6l12 12M18 6 6 18",
      plus: "M12 5v14M5 12h14",
      trash: "M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12",
      edit: "M4 20h4L19 9l-4-4L4 16v4ZM14 6l4 4",
      copy: "M9 9h10v10H9zM5 15V5h10",
      up: "M12 19V5M6 11l6-6 6 6",
      down: "M12 5v14M6 13l6 6 6-6",
      star: "M12 4l2.5 5.2 5.5.8-4 3.9.9 5.6L12 16.9 7.1 19.5l.9-5.6-4-3.9 5.5-.8z",
      settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM19 12a7 7 0 0 0-.1-1.2l2-1.6-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14 3h-4l-.5 2.6a7 7 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.6a7 7 0 0 0 0 2.4l-2 1.6 2 3.4 2.4-1a7 7 0 0 0 2 1.2L10 21h4l.5-2.6a7 7 0 0 0 2-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2Z",
      logout: "M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10",
      bell: "M6 16V11a6 6 0 1 1 12 0v5l2 2H4l2-2ZM10 20h4",
      back: "M15 6l-6 6 6 6",
    };
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "icon");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", paths[name]);
    svg.append(path);
    return svg;
  }

  function iconButton(name, label, onclick, extraClass) {
    return el("button", { type: "button", class: "icon-button " + (extraClass || ""), title: label, "aria-label": label, onclick }, icon(name));
  }

  function toast(message) {
    let node = document.querySelector(".toast");
    if (!node) {
      node = el("div", { class: "toast", role: "status" });
      document.body.append(node);
    }
    node.textContent = message;
    node.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => node.classList.add("hidden"), 4200);
  }

  function zone() {
    return (state.me && state.me.timezone) || browserZone;
  }

  function when(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString(I18n.locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: zone() });
  }

  function clock(value) {
    return new Date(value).toLocaleTimeString(I18n.locale, { hour: "2-digit", minute: "2-digit", timeZone: zone() });
  }

  function ago(value) {
    const seconds = Math.round((Date.now() - new Date(value).getTime()) / 1000);
    const format = new Intl.RelativeTimeFormat(I18n.locale, { numeric: "auto" });
    if (Math.abs(seconds) < 60) return format.format(-seconds, "second");
    if (Math.abs(seconds) < 3600) return format.format(-Math.round(seconds / 60), "minute");
    if (Math.abs(seconds) < 86400) return format.format(-Math.round(seconds / 3600), "hour");
    return format.format(-Math.round(seconds / 86400), "day");
  }

  function minutesText(minutes) {
    const value = Number(minutes);
    if (!value) return t("immediately");
    if (value % 1440 === 0) return I18n.count(value / 1440, "day");
    if (value % 60 === 0) return I18n.count(value / 60, "hour");
    return I18n.count(value, "minute");
  }

  function dayName(day) {
    // 5 January 2026 is a Monday.
    return new Date(Date.UTC(2026, 0, 5 + day, 12)).toLocaleDateString(I18n.locale, { weekday: "short", timeZone: "UTC" });
  }

  function userName(email) {
    const user = state.users.get(email);
    return (user && user.name) || email || "—";
  }

  function userLink(email) {
    return el("a", { href: "#/users/" + encodeURIComponent(email), class: "chip" }, userName(email));
  }

  function badge(text, kind) {
    return el("span", { class: "badge " + (kind || "") }, text);
  }

  function statusBadge(status) {
    return badge(t(STATUS[status] || status), STATUS_CLASS[status]);
  }

  async function copy(text) {
    try {
      await navigator.clipboard.writeText(text);
      toast(t("Copied"));
    } catch (error) {
      window.prompt(t("Copy"), text);
    }
  }

  function copyField(text) {
    return el("div", { class: "copy-field" }, [
      el("code", {}, text),
      iconButton("copy", t("Copy"), () => copy(text)),
    ]);
  }

  // A modal window with a form; onsubmit gets the form and closes the
  // window when it resolves without throwing.
  function dialog(title, children, onsubmit, submitText) {
    const error = el("p", { class: "error", role: "alert" });
    const submit = el("button", { type: "submit", class: "primary" }, submitText || t("Save"));
    const wrap = el("div", { class: "dialog-wrap", onclick: (event) => { if (event.target === wrap) wrap.remove(); } });
    const form = el("form", {
      onsubmit: async (event) => {
        event.preventDefault();
        error.textContent = "";
        submit.disabled = true;
        try {
          await onsubmit(form);
          wrap.remove();
        } catch (failure) {
          error.textContent = failure.message;
        }
        submit.disabled = false;
      },
    }, [
      ...children,
      error,
      el("div", { class: "dialog-actions" }, [
        el("button", { type: "button", onclick: () => wrap.remove() }, t("Cancel")),
        submit,
      ]),
    ]);
    wrap.append(el("section", { class: "dialog", role: "dialog", "aria-modal": "true", "aria-label": title }, [
      el("header", { class: "dialog-head" }, [el("h2", {}, title), iconButton("close", t("Close"), () => wrap.remove())]),
      form,
    ]));
    document.querySelector(".dialog-wrap")?.remove();
    document.body.append(wrap);
    const first = form.querySelector("input, select, textarea");
    if (first) first.focus();
    return wrap;
  }

  function field(label, input, hint) {
    return el("label", {}, [label, input, hint ? el("span", { class: "hint" }, hint) : null]);
  }

  function select(options, value, attrs) {
    return el("select", attrs || {}, options.map(([key, label]) => el("option", { value: key, selected: String(key) === String(value) }, label)));
  }

  function zoneSelect(value) {
    const zones = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
    const all = [...new Set(["UTC", browserZone, value, ...zones].filter(Boolean))].sort();
    return select(all.map((name) => [name, name.replace(/_/g, " ")]), value || browserZone);
  }

  function confirmed(text) {
    return window.confirm(text);
  }

  // Sign-in ----------------------------------------------------------------

  function authMessage(error) {
    const code = error && (error.code || error.name);
    if (code === "NotAuthorizedException" || code === "UserNotFoundException") return t("Wrong email or password");
    if (code === "InvalidPasswordException") return t("The password needs at least 12 characters with upper and lower case letters, a digit and a symbol");
    if (code === "CodeMismatchException" || code === "EnableSoftwareTokenMFAException" || code === "ExpiredCodeException") return t("Wrong code");
    if (code === "LimitExceededException" || code === "TooManyRequestsException") return t("Too many attempts, please wait");
    return (error && error.message) || t("Something went wrong");
  }

  function userPool() {
    if (!pool) pool = new window.AmazonCognitoIdentity.CognitoUserPool({ UserPoolId: config.userPoolId, ClientId: config.clientId });
    return pool;
  }

  function currentSession() {
    return new Promise((resolve, reject) => {
      const user = userPool().getCurrentUser();
      if (!user) return reject(new Error("auth"));
      user.getSession((error, session) => {
        if (error || !session || !session.isValid()) reject(error || new Error("auth"));
        else resolve(session);
      });
    });
  }

  // Fresh tokens carry the current groups, so a new administrator gets the
  // admin settings without signing out.
  function freshSession() {
    return currentSession().then((session) => new Promise((resolve) => {
      const user = userPool().getCurrentUser();
      if (!user) return resolve(session);
      user.refreshSession(session.getRefreshToken(), (error, fresh) => resolve(error || !fresh ? session : fresh));
    }));
  }

  function sessionExpired() {
    const error = new Error(t("Your session has ended"));
    error.session = true;
    return error;
  }

  async function request(path, options, token) {
    const response = await fetch(config.apiBase + path, {
      method: (options && options.method) || "GET",
      headers: {
        ...(token ? { Authorization: "Bearer " + token } : {}),
        ...(options && options.body ? { "Content-Type": "application/json" } : {}),
      },
      body: options && options.body ? JSON.stringify(options.body) : undefined,
    });
    const text = await response.text();
    let data = {};
    if (text) {
      try { data = JSON.parse(text); } catch (error) { data = { error: text }; }
    }
    if (!response.ok) {
      const error = new Error(data.error ? t(data.error) + (data.detail ? ": " + data.detail : "") : t("The request failed"));
      error.status = response.status;
      error.code = data.code;
      throw error;
    }
    return data;
  }

  async function api(path, options) {
    let session;
    try {
      session = await currentSession();
    } catch (error) {
      showLogin();
      throw sessionExpired();
    }
    try {
      return await request(path, options, session.getIdToken().getJwtToken());
    } catch (error) {
      if (error.status === 401) {
        signOut();
        throw sessionExpired();
      }
      throw error;
    }
  }

  function languagePicker() {
    return el("select", {
      class: "lang-select",
      "aria-label": t("Language"),
      onchange: (event) => {
        I18n.setLang(event.target.value);
        window.location.reload();
      },
    }, I18n.languages.map(([code, name]) => el("option", { value: code, selected: code === I18n.lang }, name)));
  }

  function loginCard(children) {
    stopRefresh();
    root.replaceChildren(el("main", { class: "login" }, el("section", { class: "login-card" }, children)));
  }

  function showLogin(message) {
    const error = el("p", { class: "error", role: "alert" }, message || "");
    const demo = config.demo || {};
    const email = el("input", { type: "email", autocomplete: "username", required: true, value: demo.email || "" });
    const password = el("input", { type: "password", autocomplete: "current-password", required: true, value: demo.password || "" });
    loginCard([
      el("img", { class: "login-mark", src: "/favicon.svg", alt: "" }),
      el("h1", {}, t("On call")),
      el("p", { class: "lede" }, t("Alerts, escalations and who is on call.")),
      demo.email ? el("p", { class: "demo-note" }, t("Demo: {email} / {password}.", { email: demo.email, password: demo.password })) : null,
      el("form", {
        onsubmit: (event) => {
          event.preventDefault();
          signIn(email.value.trim(), password.value, error);
        },
      }, [
        field(t("Email"), email),
        field(t("Password"), password),
        el("button", { class: "primary", type: "submit" }, t("Sign in")),
        error,
      ]),
      el("div", { class: "login-lang" }, [
        el("a", { href: REPOSITORY, rel: "noopener" }, t("Source code on GitHub")),
        languagePicker(),
      ]),
    ]);
    email.focus();
  }

  function showNewPassword(user) {
    const error = el("p", { class: "error", role: "alert" });
    const password = el("input", { type: "password", autocomplete: "new-password", required: true, minlength: "12" });
    loginCard([
      el("h1", {}, t("New password")),
      el("p", { class: "lede" }, t("Change the temporary password before signing in.")),
      el("form", {
        onsubmit: (event) => {
          event.preventDefault();
          user.completeNewPasswordChallenge(password.value, {}, {
            onSuccess: () => boot(),
            onFailure: (failure) => { error.textContent = authMessage(failure); },
            totpRequired: () => showTotp(user),
          });
        },
      }, [field(t("New password"), password), el("button", { class: "primary", type: "submit" }, t("Save and sign in")), error]),
    ]);
    password.focus();
  }

  function showTotp(user) {
    const error = el("p", { class: "error", role: "alert" });
    const code = el("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9]{6}", maxlength: "6", required: true });
    loginCard([
      el("h1", {}, t("Verification code")),
      el("p", { class: "lede" }, t("Enter the 6 digits from your authenticator app.")),
      el("form", {
        onsubmit: (event) => {
          event.preventDefault();
          user.sendMFACode(code.value.trim(), {
            onSuccess: () => boot(),
            onFailure: (failure) => {
              if ((failure && (failure.code || failure.name)) === "NotAuthorizedException") {
                showLogin(t("The time for the code ran out. Sign in again."));
                return;
              }
              error.textContent = authMessage(failure);
              code.value = "";
              code.focus();
            },
          }, "SOFTWARE_TOKEN_MFA");
        },
      }, [field(t("Code"), code), el("button", { class: "primary", type: "submit" }, t("Sign in")), error]),
      el("button", { type: "button", class: "link-button", onclick: () => showLogin() }, t("Back")),
    ]);
    code.focus();
  }

  function signIn(email, password, errorNode) {
    const user = new window.AmazonCognitoIdentity.CognitoUser({ Username: email, Pool: userPool() });
    user.authenticateUser(new window.AmazonCognitoIdentity.AuthenticationDetails({ Username: email, Password: password }), {
      onSuccess: () => boot(),
      onFailure: (error) => { errorNode.textContent = authMessage(error); },
      newPasswordRequired: () => showNewPassword(user),
      totpRequired: () => showTotp(user),
    });
  }

  function signOut() {
    const user = pool && pool.getCurrentUser();
    if (user) user.signOut();
    state.me = null;
    showLogin();
  }

  function signedInUser() {
    return new Promise((resolve, reject) => {
      const user = userPool().getCurrentUser();
      if (!user) return reject(sessionExpired());
      user.getSession((error) => (error ? reject(error) : resolve(user)));
    });
  }

  // Lists for the pickers ----------------------------------------------------

  async function list(kind, fresh) {
    if (fresh || !state.lists[kind]) state.lists[kind] = (await api("/" + kind)).items;
    return state.lists[kind];
  }

  function forget(kind) {
    delete state.lists[kind];
  }

  async function loadUsers() {
    const users = await list("users", true);
    state.users = new Map(users.map((user) => [user.email, user]));
    return users;
  }

  async function targetOptions(type) {
    if (type === "user") return [...state.users.values()].map((user) => [user.email, user.name || user.email]);
    const kind = { rotation: "rotations", schedule: "schedules", channel: "channels" }[type];
    return (await list(kind)).map((item) => [item.id, item.name]);
  }

  // A picker of a target: its type, then the item.
  function targetPicker(types, onadd) {
    const type = select(types.map((key) => [key, t(TARGET_TYPES[key])]), types[0], { "aria-label": t("Type") });
    const item = el("select", { "aria-label": t("Target") });
    async function load() {
      fill(item, (await targetOptions(type.value)).map(([key, label]) => el("option", { value: key }, label)));
    }
    type.addEventListener("change", load);
    load();
    return el("div", { class: "inline-form" }, [
      type,
      item,
      el("button", { type: "button", onclick: () => { if (item.value) onadd({ type: type.value, id: item.value, name: item.selectedOptions[0].textContent }); } }, [icon("plus"), t("Add")]),
    ]);
  }

  // The frame ----------------------------------------------------------------

  function stopRefresh() {
    clearInterval(state.refresh);
    state.refresh = null;
  }

  function route() {
    const hash = decodeURIComponent(window.location.hash.replace(/^#\/?/, ""));
    const [path, query] = hash.split("?");
    const parts = path.split("/").filter(Boolean);
    return { parts, params: new URLSearchParams(query || "") };
  }

  function frame(section) {
    const main = el("main", { class: "page" });
    const nav = el("nav", { class: "nav", "aria-label": t("Sections") }, NAV.map(([key, label]) => el("a", {
      href: "#/" + key,
      class: key === section ? "active" : "",
      "aria-current": key === section ? "page" : null,
    }, t(label))));
    root.replaceChildren(el("div", { class: "app" }, [
      el("header", { class: "top" }, [
        el("a", { class: "brand", href: "#/alerts" }, [el("img", { class: "brand-mark", src: "/favicon.svg", alt: "" }), el("strong", {}, t("On call"))]),
        nav,
        el("div", { class: "who" }, [
          el("a", { href: "#/users/" + encodeURIComponent(state.me.email), class: "who-name" }, state.me.name || state.me.email),
          iconButton("settings", t("Settings"), () => showSettings()),
          iconButton("logout", t("Sign out"), () => signOut()),
        ]),
      ]),
      config.demo ? el("p", { class: "demo-bar" }, t("Demo: nothing is sent; the message log in the settings shows what would have gone out.")) : null,
      main,
    ]));
    return main;
  }

  function header(title, actions, sub) {
    return el("div", { class: "page-head" }, [
      el("div", { class: "page-title" }, [el("h1", {}, title), sub ? el("p", { class: "muted" }, sub) : null]),
      el("div", { class: "page-actions" }, actions || []),
    ]);
  }

  function section(title, children, actions) {
    return el("section", { class: "panel" }, [
      el("div", { class: "panel-head" }, [el("h2", {}, title), actions ? el("div", { class: "panel-actions" }, actions) : null]),
      ...[].concat(children),
    ]);
  }

  function empty(text) {
    return el("p", { class: "empty" }, text);
  }

  function back(href, label) {
    return el("a", { class: "back", href }, [icon("back"), label]);
  }

  async function render() {
    stopRefresh();
    const { parts, params } = route();
    if (parts[0] === "act") return showAct(parts[1]);
    if (!state.me) return;
    const section = NAV.some(([key]) => key === parts[0]) ? parts[0] : "alerts";
    const main = frame(section);
    main.append(el("p", { class: "loading" }, t("Loading…")));
    const id = parts[1];
    try {
      if (section === "alerts") await (id ? alertPage(main, id) : alertsPage(main, params));
      else if (section === "services") await (id ? servicePage(main, id) : servicesPage(main));
      else if (section === "policies") await (id ? policyPage(main, id) : policiesPage(main));
      else if (section === "rotations") await (id ? rotationPage(main, id) : rotationsPage(main));
      else if (section === "schedules") await (id ? schedulePage(main, id) : schedulesPage(main));
      else if (section === "users") await (id ? userPage(main, id) : usersPage(main));
      else await channelsPage(main);
    } catch (error) {
      if (!error.session) fill(main, [el("p", { class: "error" }, error.message)]);
    }
  }

  // Alerts -------------------------------------------------------------------

  async function alertsPage(main, params) {
    const view = { filter: params.get("status") || "triggered", service: params.get("service") || "", favorites: false, query: "", selected: new Set(), closed: [], cursor: null };
    const services = await list("services", true);
    let open = (await api("/alerts")).items;
    const body = el("div");
    const search = el("input", { type: "search", placeholder: t("Search"), "aria-label": t("Search"), oninput: () => { view.query = search.value.toLowerCase(); draw(); } });
    const serviceFilter = select([["", t("All services")], ...services.map((item) => [item.id, item.name])], view.service, {
      "aria-label": t("Service"),
      onchange: async (event) => { view.service = event.target.value; if (view.filter === "closed") await loadClosed(true); draw(); },
    });
    const favorites = el("input", { type: "checkbox", onchange: (event) => { view.favorites = event.target.checked; draw(); } });
    const seg = el("div", { class: "seg", role: "tablist" });
    const filters = [["triggered", "Unacknowledged"], ["acked", "Acknowledged"], ["open", "All open"], ["closed", "Closed"]];

    function drawSeg() {
      fill(seg, filters.map(([key, label]) => el("button", {
        type: "button",
        class: key === view.filter ? "active" : "",
        onclick: async () => {
          view.filter = key;
          view.selected.clear();
          if (key === "closed" && !view.closed.length) await loadClosed(true);
          drawSeg();
          draw();
        },
      }, [t(label), key === "triggered" ? countBadge(open.filter((alert) => alert.status === "triggered").length) : null])));
    }

    function countBadge(count) {
      return count ? el("span", { class: "count" }, String(count)) : null;
    }

    async function loadClosed(reset) {
      if (reset) { view.closed = []; view.cursor = null; }
      const query = new URLSearchParams({ status: "closed" });
      if (view.service) query.set("service", view.service);
      if (view.cursor) query.set("cursor", view.cursor);
      const page = await api("/alerts?" + query);
      view.closed = view.closed.concat(page.items);
      view.cursor = page.cursor;
    }

    function visible() {
      const favs = new Set(state.me.favorites || []);
      const source = view.filter === "closed" ? view.closed : open.filter((alert) => view.filter === "open" || alert.status === view.filter);
      return source.filter((alert) => (!view.service || alert.service === view.service)
        && (!view.favorites || favs.has(alert.service))
        && (!view.query || (alert.summary + " " + alert.service_name + " #" + alert.id).toLowerCase().includes(view.query)));
    }

    async function bulk(action) {
      try {
        await api("/alerts/bulk", { method: "POST", body: { ids: [...view.selected], action } });
        view.selected.clear();
        toast(t("Done"));
        await reload();
      } catch (error) {
        toast(error.message);
      }
    }

    async function reload() {
      open = (await api("/alerts")).items;
      if (view.filter === "closed") await loadClosed(true);
      drawSeg();
      draw();
    }

    function draw() {
      const items = visible();
      const all = items.length && items.every((alert) => view.selected.has(alert.id));
      const bar = view.selected.size ? el("div", { class: "bulk-bar" }, [
        el("span", {}, t("Selected: {count}", { count: view.selected.size })),
        el("button", { type: "button", onclick: () => bulk("ack") }, t("Acknowledge")),
        el("button", { type: "button", onclick: () => bulk("escalate") }, t("Escalate")),
        el("button", { type: "button", class: "danger", onclick: () => bulk("close") }, t("Close")),
      ]) : null;
      fill(body, [
        bar,
        items.length ? el("div", { class: "table-wrap" }, el("table", { class: "list alerts" }, [
          el("thead", {}, el("tr", {}, [
            el("th", { class: "pick" }, view.filter === "closed" ? null : el("input", {
              type: "checkbox", checked: all, "aria-label": t("Select all"),
              onchange: (event) => { items.forEach((alert) => (event.target.checked ? view.selected.add(alert.id) : view.selected.delete(alert.id))); draw(); },
            })),
            el("th", {}, t("Status")),
            el("th", {}, t("Alert")),
            el("th", {}, t("Service")),
            el("th", {}, t("Raised")),
          ])),
          el("tbody", {}, items.map((alert) => el("tr", { class: "status-" + alert.status }, [
            el("td", { class: "pick" }, alert.status === "closed" ? null : el("input", {
              type: "checkbox", checked: view.selected.has(alert.id), "aria-label": "#" + alert.id,
              onchange: (event) => { if (event.target.checked) view.selected.add(alert.id); else view.selected.delete(alert.id); draw(); },
            })),
            el("td", {}, statusBadge(alert.status)),
            el("td", { class: "grow" }, el("a", { href: "#/alerts/" + alert.id }, [el("span", { class: "muted" }, "#" + alert.id + " "), alert.summary])),
            el("td", {}, el("a", { href: "#/services/" + alert.service }, alert.service_name)),
            el("td", { class: "muted nowrap", title: when(alert.created) }, ago(alert.created)),
          ]))),
        ])) : empty(view.filter === "closed" ? t("No closed alerts.") : t("No alerts. All quiet.")),
        view.filter === "closed" && view.cursor ? el("div", { class: "more" }, el("button", {
          type: "button", onclick: async () => { await loadClosed(false); draw(); },
        }, t("Load more"))) : null,
      ]);
    }

    fill(main, [
      header(t("Alerts"), [el("button", { type: "button", class: "primary", onclick: () => newAlert(services) }, [icon("plus"), t("New alert")])]),
      el("div", { class: "toolbar" }, [seg, serviceFilter, el("label", { class: "check" }, [favorites, t("Favorite services")]), search]),
      body,
    ]);
    drawSeg();
    draw();
    state.refresh = setInterval(() => { if (document.visibilityState === "visible" && !view.selected.size) reload().catch(() => {}); }, REFRESH_MS);
  }

  function newAlert(services, serviceId) {
    const service = select(services.map((item) => [item.id, item.name]), serviceId || (services[0] && services[0].id), { required: true });
    const summary = el("input", { type: "text", required: true, maxlength: "200" });
    const details = el("textarea", { rows: "5", maxlength: "6000" });
    dialog(t("New alert"), [
      field(t("Service"), service),
      field(t("Summary"), summary),
      field(t("Details"), details),
    ], async () => {
      const alert = await api("/alerts", { method: "POST", body: { service: service.value, summary: summary.value, details: details.value } });
      window.location.hash = "#/alerts/" + alert.id;
    }, t("Raise"));
  }

  async function alertPage(main, id) {
    const alert = await api("/alerts/" + encodeURIComponent(id));
    await loadUsers();
    async function act(action) {
      try {
        await api("/alerts/" + alert.id + "/" + action, { method: "POST" });
        toast(t("Done"));
        setTimeout(render, action === "escalate" ? 1500 : 0);
      } catch (error) {
        toast(error.message);
      }
    }
    const esc = alert.escalation;
    fill(main, [
      back("#/alerts", t("Alerts")),
      header(el("span", {}, [el("span", { class: "muted" }, "#" + alert.id + " "), alert.summary]), [
        alert.status === "triggered" ? el("button", { type: "button", class: "primary", onclick: () => act("ack") }, t("Acknowledge")) : null,
        alert.status !== "closed" ? el("button", { type: "button", onclick: () => act("escalate") }, t("Escalate")) : null,
        alert.status !== "closed" ? el("button", { type: "button", class: "danger", onclick: () => act("close") }, t("Close")) : null,
      ]),
      el("div", { class: "facts" }, [
        statusBadge(alert.status),
        el("span", {}, [t("Service") + ": ", el("a", { href: "#/services/" + alert.service }, alert.service_name)]),
        el("span", { title: when(alert.created) }, t("Raised {when}", { when: ago(alert.created) })),
        el("span", { class: "muted" }, t("Source") + ": " + alert.source),
        alert.acked_by ? el("span", {}, t("Acknowledged by {who}", { who: userName(alert.acked_by) })) : null,
        alert.closed_by ? el("span", {}, t("Closed by {who}", { who: userName(alert.closed_by) })) : null,
      ]),
      alert.details ? section(t("Details"), el("pre", { class: "details" }, alert.details)) : null,
      section(t("Escalation"), [
        alert.policy ? el("p", {}, [t("Policy") + ": ", el("a", { href: "#/policies/" + alert.policy.id }, alert.policy.name)]) : el("p", { class: "muted" }, t("The service has no escalation policy.")),
        esc ? el("p", {}, [
          t("Step {step} of {steps}, round {round}", { step: esc.step, steps: alert.policy ? alert.policy.steps : "?", round: esc.round }),
          esc.users.length ? [" · ", ...esc.users.flatMap((user, index) => [index ? ", " : "", userLink(user)])] : " · " + t("nobody on call"),
          esc.done ? " · " + t("the policy has run its course") : "",
        ]) : null,
        alert.next ? el("p", { class: "muted" }, t("Next action at {when}", { when: when(alert.next) })) : null,
      ]),
      section(t("Log"), el("ol", { class: "timeline" }, alert.logs.map((entry) => el("li", { class: "event-" + entry.event }, [
        el("time", { datetime: entry.at, title: when(entry.at) }, when(entry.at)),
        el("span", {}, entry.message),
      ])))),
    ]);
    if (alert.status === "triggered") state.refresh = setInterval(() => { if (document.visibilityState === "visible") render(); }, REFRESH_MS);
  }

  // Services -----------------------------------------------------------------

  async function toggleFavorite(id, on) {
    const result = await api("/favorites/" + id, { method: on ? "PUT" : "DELETE" });
    state.me.favorites = result.favorites;
  }

  function star(item, onchange) {
    const button = iconButton("star", item.favorite ? t("Remove from favorites") : t("Add to favorites"), async () => {
      try {
        await toggleFavorite(item.id, !item.favorite);
        item.favorite = !item.favorite;
        button.classList.toggle("on", item.favorite);
        if (onchange) onchange();
      } catch (error) {
        toast(error.message);
      }
    }, "star" + (item.favorite ? " on" : ""));
    return button;
  }

  async function servicesPage(main) {
    const services = await list("services", true);
    const search = el("input", { type: "search", placeholder: t("Search"), "aria-label": t("Search"), oninput: () => draw() });
    const body = el("div");
    function draw() {
      const query = search.value.toLowerCase();
      const items = services.filter((item) => !query || (item.name + " " + item.description).toLowerCase().includes(query))
        .sort((a, b) => Number(b.favorite) - Number(a.favorite) || a.name.localeCompare(b.name));
      fill(body, items.length ? el("ul", { class: "rows" }, items.map((item) => el("li", {}, [
        star(item, draw),
        el("div", { class: "grow" }, [
          el("a", { class: "row-title", href: "#/services/" + item.id }, item.name),
          item.description ? el("p", { class: "muted small" }, item.description) : null,
        ]),
        item.maintenance_until && new Date(item.maintenance_until) > new Date() ? badge(t("maintenance"), "warn") : null,
        item.alerts.triggered ? badge(I18n.count(item.alerts.triggered, "unacknowledged"), "bad") : null,
        item.alerts.acked ? badge(I18n.count(item.alerts.acked, "acknowledged"), "warn") : null,
        el("span", { class: "muted small" }, item.policy_name || t("no policy")),
      ]))) : empty(t("No services yet.")));
    }
    fill(main, [
      header(t("Services"), [el("button", { type: "button", class: "primary", onclick: () => editService() }, [icon("plus"), t("New service")])],
        t("A service gets alerts from its integrations and escalates them by its policy.")),
      el("div", { class: "toolbar" }, [search]),
      body,
    ]);
    draw();
  }

  async function editService(service) {
    const policies = await list("policies", true);
    const name = el("input", { type: "text", required: true, maxlength: "100", value: service ? service.name : "" });
    const description = el("textarea", { rows: "3", maxlength: "2000" }, service ? service.description : "");
    const policy = select([["", t("— none —")], ...policies.map((item) => [item.id, item.name])], service ? service.policy : (policies[0] && policies[0].id) || "");
    dialog(service ? t("Edit service") : t("New service"), [
      field(t("Name"), name),
      field(t("Description"), description),
      field(t("Escalation policy"), policy),
    ], async () => {
      const body = { name: name.value, description: description.value, policy: policy.value };
      const saved = await api(service ? "/services/" + service.id : "/services", { method: service ? "PUT" : "POST", body });
      forget("services");
      if (service) render();
      else window.location.hash = "#/services/" + saved.id;
    });
  }

  async function servicePage(main, id) {
    const service = await api("/services/" + encodeURIComponent(id));
    await loadUsers();
    const maintenance = service.maintenance_until && new Date(service.maintenance_until) > new Date();

    async function setMaintenance(minutes) {
      try {
        await api("/services/" + service.id + "/maintenance", { method: "PUT", body: { minutes } });
        render();
      } catch (error) {
        toast(error.message);
      }
    }

    async function remove() {
      if (!confirmed(t("Delete the service {name}? Its open alerts are closed, its keys stop working.", { name: service.name }))) return;
      try {
        await api("/services/" + service.id, { method: "DELETE" });
        forget("services");
        window.location.hash = "#/services";
      } catch (error) {
        toast(error.message);
      }
    }

    const keyName = el("input", { type: "text", required: true, maxlength: "100", placeholder: t("Name, such as Grafana"), "aria-label": t("Name") });
    const keyType = select(Object.entries(KEY_TYPES), "generic", { "aria-label": t("Type") });
    const hbName = el("input", { type: "text", required: true, maxlength: "100", placeholder: t("Name, such as Nightly backup"), "aria-label": t("Name") });
    const hbInterval = el("input", { type: "number", min: "1", max: "10080", value: "60", required: true, "aria-label": t("Interval, minutes"), class: "narrow" });

    async function post(path, body) {
      try {
        await api("/services/" + service.id + path, { method: "POST", body });
        render();
      } catch (error) {
        toast(error.message);
      }
    }

    async function drop(path, question) {
      if (!confirmed(question)) return;
      try {
        await api("/services/" + service.id + path, { method: "DELETE" });
        render();
      } catch (error) {
        toast(error.message);
      }
    }

    fill(main, [
      back("#/services", t("Services")),
      header(el("span", { class: "title-with-star" }, [star(service), service.name]), [
        el("button", { type: "button", class: "primary", onclick: async () => newAlert(await list("services"), service.id) }, [icon("bell"), t("Raise an alert")]),
        el("button", { type: "button", onclick: () => editService(service) }, [icon("edit"), t("Edit")]),
        el("button", { type: "button", class: "danger", onclick: remove }, [icon("trash"), t("Delete")]),
      ], service.description),
      el("div", { class: "facts" }, [
        el("span", {}, [t("Escalation policy") + ": ", service.policy ? el("a", { href: "#/policies/" + service.policy }, service.policy_name) : t("none")]),
        el("a", { href: "#/alerts?service=" + service.id }, t("Alerts of this service")),
      ]),
      section(t("Maintenance mode"), [
        el("p", { class: maintenance ? "" : "muted" }, maintenance
          ? [badge(t("on"), "warn"), " ", t("Alerts are raised but not escalated until {when}.", { when: when(service.maintenance_until) })]
          : t("Off. In maintenance mode alerts are raised but nobody is notified.")),
        el("div", { class: "inline-form" }, maintenance
          ? [el("button", { type: "button", onclick: () => setMaintenance(0) }, t("End maintenance"))]
          : [[60, "1 h"], [240, "4 h"], [1440, "24 h"]].map(([minutes, label]) => el("button", { type: "button", onclick: () => setMaintenance(minutes) }, t("For {time}", { time: label })))),
      ]),
      section(t("On call now"), service.oncall.length ? el("ol", { class: "steps-now" }, service.oncall.map((step) => el("li", {}, [
        el("strong", {}, t("Step {step}", { step: step.step })),
        el("span", { class: "muted" }, " · " + step.targets.map((target) => target.name).join(", ") + " · "),
        step.users.length ? step.users.map(userLink) : el("span", { class: "muted" }, t("nobody")),
      ]))) : empty(t("The policy has no steps."))),
      section(t("Integration keys"), [
        service.keys.length ? el("div", { class: "table-wrap" }, el("table", { class: "list" }, [
          el("thead", {}, el("tr", {}, [t("Name"), t("Type"), t("Address"), ""].map((text) => el("th", {}, text)))),
          el("tbody", {}, service.keys.map((key) => el("tr", {}, [
            el("td", {}, [key.name, key.topic ? el("div", { class: "muted small mono" }, key.topic) : null]),
            el("td", { class: "nowrap" }, [KEY_TYPES[key.type], key.type === "sns" && !key.topic ? el("div", { class: "muted small" }, t("not subscribed yet")) : null]),
            el("td", { class: "grow" }, copyField(key.url)),
            el("td", { class: "row-actions" }, iconButton("trash", t("Delete"), () => drop("/keys/" + key.id, t("Delete the key {name}? Whatever sends to it gets an error.", { name: key.name })))),
          ]))),
        ])) : empty(t("No keys. A key gives a monitoring system an address to send alerts to.")),
        el("form", { class: "inline-form", onsubmit: (event) => { event.preventDefault(); post("/keys", { name: keyName.value, type: keyType.value }); } },
          [keyName, keyType, el("button", { type: "submit" }, [icon("plus"), t("Add key")])]),
        el("details", { class: "help" }, [
          el("summary", {}, t("How to send alerts")),
          el("p", {}, t("Generic API: POST to the address with summary, details, dedup and action=close as parameters, a form or JSON.")),
          el("pre", {}, "curl -X POST '<address>' -d summary='Disk full' -d details='/var at 98%'"),
          el("p", {}, t("Grafana: a contact point of the type Webhook with the address. Alertmanager: a webhook receiver with the address. Resolved alerts close by themselves.")),
          el("p", {}, t("Amazon SNS: subscribe the address to the topic with the protocol HTTPS; the subscription confirms itself and binds the key to that topic. CloudWatch alarms raise an alert in ALARM and close it in OK; EventBridge events, JSON with summary and any text raise one.")),
          el("pre", {}, "aws sns subscribe --topic-arn <topic ARN> --protocol https --notification-endpoint '<address>'"),
        ]),
      ]),
      section(t("Heartbeat monitors"), [
        service.heartbeats.length ? el("div", { class: "table-wrap" }, el("table", { class: "list" }, [
          el("thead", {}, el("tr", {}, [t("Name"), t("Interval"), t("State"), t("Last heartbeat"), t("Address"), ""].map((text) => el("th", {}, text)))),
          el("tbody", {}, service.heartbeats.map((monitor) => el("tr", {}, [
            el("td", {}, monitor.name),
            el("td", { class: "nowrap" }, minutesText(monitor.interval)),
            el("td", {}, badge(t({ inactive: "waiting", healthy: "healthy", unhealthy: "expired" }[monitor.state] || monitor.state),
              { healthy: "ok", unhealthy: "bad" }[monitor.state])),
            el("td", { class: "muted nowrap" }, monitor.last_ping ? ago(monitor.last_ping) : "—"),
            el("td", { class: "grow" }, copyField(monitor.url)),
            el("td", { class: "row-actions" }, iconButton("trash", t("Delete"), () => drop("/heartbeats/" + monitor.id, t("Delete the heartbeat monitor {name}?", { name: monitor.name })))),
          ]))),
        ])) : empty(t("No monitors. A monitor raises an alert when a job stops checking in.")),
        el("form", { class: "inline-form", onsubmit: (event) => { event.preventDefault(); post("/heartbeats", { name: hbName.value, interval: Number(hbInterval.value) }); } },
          [hbName, el("label", { class: "check" }, [t("every"), hbInterval, t("min")]), el("button", { type: "submit" }, [icon("plus"), t("Add monitor")])]),
        el("p", { class: "hint" }, t("A job calls the address (GET or POST) at least once per interval; when it does not, an alert is raised, and the next heartbeat closes it.")),
      ]),
    ]);
  }

  // Escalation policies -----------------------------------------------------

  async function policiesPage(main) {
    const policies = await list("policies", true);
    fill(main, [
      header(t("Escalation policies"), [el("button", { type: "button", class: "primary", onclick: () => editPolicy() }, [icon("plus"), t("New policy")])],
        t("Who is notified, in what order, and how long each step waits for an acknowledgement.")),
      policies.length ? el("ul", { class: "rows" }, policies.map((item) => el("li", {}, [
        el("div", { class: "grow" }, [
          el("a", { class: "row-title", href: "#/policies/" + item.id }, item.name),
          item.description ? el("p", { class: "muted small" }, item.description) : null,
        ]),
        el("span", { class: "muted small" }, I18n.count((item.steps || []).length, "step") + (item.repeat ? " · " + t("repeats {count}×", { count: item.repeat }) : "")),
      ]))) : empty(t("No policies yet.")),
    ]);
  }

  function editPolicy(policy) {
    const name = el("input", { type: "text", required: true, maxlength: "100", value: policy ? policy.name : "" });
    const description = el("textarea", { rows: "3", maxlength: "2000" }, policy ? policy.description : "");
    const repeat = el("input", { type: "number", min: "0", max: "5", value: policy ? policy.repeat : 0, class: "narrow" });
    dialog(policy ? t("Edit policy") : t("New policy"), [
      field(t("Name"), name),
      field(t("Description"), description),
      field(t("Repeat"), repeat, t("How many more times the policy starts again from the first step when nobody acknowledges (0–5).")),
    ], async () => {
      const body = { name: name.value, description: description.value, repeat: Number(repeat.value) };
      if (policy) body.steps = policy.steps.map(cleanStep);
      const saved = await api(policy ? "/policies/" + policy.id : "/policies", { method: policy ? "PUT" : "POST", body });
      forget("policies");
      if (policy) render();
      else window.location.hash = "#/policies/" + saved.id;
    });
  }

  function cleanStep(step) {
    return { delay: Number(step.delay), targets: step.targets.map((target) => ({ type: target.type, id: target.id })) };
  }

  async function policyPage(main, id) {
    const policy = await api("/policies/" + encodeURIComponent(id));
    await loadUsers();
    const steps = policy.steps.map((step) => ({ delay: step.delay, targets: step.targets.slice() }));
    let dirty = false;
    const stepsNode = el("div", { class: "steps" });
    const save = el("button", { type: "button", class: "primary", disabled: true, onclick: async () => {
      try {
        await api("/policies/" + policy.id, { method: "PUT", body: { name: policy.name, description: policy.description, repeat: policy.repeat, steps: steps.map(cleanStep) } });
        toast(t("Saved"));
        dirty = false;
        save.disabled = true;
        forget("policies");
      } catch (error) {
        toast(error.message);
      }
    } }, t("Save steps"));

    function changed() {
      dirty = true;
      save.disabled = false;
      draw();
    }

    function move(index, by) {
      const [step] = steps.splice(index, 1);
      steps.splice(index + by, 0, step);
      changed();
    }

    function draw() {
      fill(stepsNode, [
        ...steps.map((step, index) => el("div", { class: "step" }, [
          el("div", { class: "step-head" }, [
            el("strong", {}, t("Step {step}", { step: index + 1 })),
            el("label", { class: "check" }, [
              t("then wait"),
              el("input", { type: "number", min: "1", max: "1440", value: step.delay, class: "narrow", "aria-label": t("Delay, minutes"),
                onchange: (event) => { step.delay = Number(event.target.value); dirty = true; save.disabled = false; } }),
              t("min"),
            ]),
            el("span", { class: "grow" }),
            index ? iconButton("up", t("Move up"), () => move(index, -1)) : null,
            index < steps.length - 1 ? iconButton("down", t("Move down"), () => move(index, 1)) : null,
            iconButton("trash", t("Delete step"), () => { steps.splice(index, 1); changed(); }),
          ]),
          el("div", { class: "chips" }, step.targets.length ? step.targets.map((target, at) => el("span", { class: "chip target-" + target.type }, [
            el("span", { class: "chip-kind" }, t(TARGET_TYPES[target.type])),
            target.name,
            el("button", { type: "button", class: "chip-x", "aria-label": t("Remove"), onclick: () => { step.targets.splice(at, 1); changed(); } }, "×"),
          ])) : el("span", { class: "muted small" }, t("No targets: this step notifies nobody."))),
          targetPicker(["user", "schedule", "rotation", "channel"], (target) => {
            if (!step.targets.some((one) => one.type === target.type && one.id === target.id)) step.targets.push(target);
            changed();
          }),
        ])),
        el("button", { type: "button", onclick: () => { steps.push({ delay: 15, targets: [] }); changed(); } }, [icon("plus"), t("Add step")]),
      ]);
    }

    async function remove() {
      if (!confirmed(t("Delete the policy {name}?", { name: policy.name }))) return;
      try {
        await api("/policies/" + policy.id, { method: "DELETE" });
        forget("policies");
        window.location.hash = "#/policies";
      } catch (error) {
        toast(error.message);
      }
    }

    window.onbeforeunload = () => (dirty ? true : undefined);
    fill(main, [
      back("#/policies", t("Escalation policies")),
      header(policy.name, [
        el("button", { type: "button", onclick: () => editPolicy(policy) }, [icon("edit"), t("Edit")]),
        el("button", { type: "button", class: "danger", onclick: remove }, [icon("trash"), t("Delete")]),
      ], policy.description),
      el("div", { class: "facts" }, [
        el("span", {}, policy.repeat ? t("After the last step the policy starts again, {count} more time(s).", { count: policy.repeat }) : t("After the last step nobody else is notified.")),
        el("span", {}, [t("Services") + ": ", ...(policy.services.length ? policy.services.flatMap((item, index) => [index ? ", " : "", el("a", { href: "#/services/" + item.id }, item.name)]) : [t("none")])]),
      ]),
      section(t("Steps"), [
        el("p", { class: "hint" }, t("Each step notifies its targets: users by their notification rules, the people on call in a schedule or rotation, and channels. Without an acknowledgement the next step begins after the wait.")),
        stepsNode,
      ], [save]),
    ]);
    draw();
  }

  // Rotations ------------------------------------------------------------------

  async function rotationsPage(main) {
    const rotations = await list("rotations", true);
    await loadUsers();
    fill(main, [
      header(t("Rotations"), [el("button", { type: "button", class: "primary", onclick: () => editRotation() }, [icon("plus"), t("New rotation")])],
        t("People who take turns: the shift moves to the next one every hour, day or week.")),
      rotations.length ? el("ul", { class: "rows" }, rotations.map((item) => el("li", {}, [
        el("div", { class: "grow" }, [
          el("a", { class: "row-title", href: "#/rotations/" + item.id }, item.name),
          el("p", { class: "muted small" }, rotationText(item)),
        ]),
        item.oncall ? [el("span", { class: "muted small" }, t("on call") + ":"), userLink(item.oncall)] : el("span", { class: "muted small" }, t("nobody")),
      ]))) : empty(t("No rotations yet.")),
    ]);
  }

  function rotationText(item) {
    const unit = { hourly: "hour", daily: "day", weekly: "week" }[item.type];
    return t("Shift: {period}, from {start} ({zone}), {people}", {
      period: I18n.count(item.length, unit),
      start: item.start.replace("T", " "),
      zone: item.timezone,
      people: I18n.count((item.participants || []).length, "person"),
    });
  }

  function editRotation(rotation) {
    const now = new Date();
    const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 11) + "09:00";
    const name = el("input", { type: "text", required: true, maxlength: "100", value: rotation ? rotation.name : "" });
    const description = el("textarea", { rows: "2", maxlength: "2000" }, rotation ? rotation.description : "");
    const type = select(Object.entries(ROTATION_TYPES).map(([key, label]) => [key, t(label)]), rotation ? rotation.type : "weekly");
    const length = el("input", { type: "number", min: "1", max: "1000", value: rotation ? rotation.length : 1, class: "narrow" });
    const start = el("input", { type: "datetime-local", required: true, value: rotation ? rotation.start : local });
    const timezone = zoneSelect(rotation ? rotation.timezone : zone());
    dialog(rotation ? t("Edit rotation") : t("New rotation"), [
      field(t("Name"), name),
      field(t("Description"), description),
      el("div", { class: "form-row" }, [field(t("Shift"), type), field(t("Length"), length, t("hours, days or weeks"))]),
      field(t("First hand-off"), start, t("The wall-clock time of every hand-off of a daily or weekly rotation.")),
      field(t("Time zone"), timezone),
    ], async () => {
      const body = { name: name.value, description: description.value, type: type.value, length: Number(length.value),
        start: start.value.slice(0, 16), timezone: timezone.value, participants: rotation ? rotation.participants : [] };
      const saved = await api(rotation ? "/rotations/" + rotation.id : "/rotations", { method: rotation ? "PUT" : "POST", body });
      forget("rotations");
      if (rotation) render();
      else window.location.hash = "#/rotations/" + saved.id;
    });
  }

  async function rotationPage(main, id) {
    const rotation = await api("/rotations/" + encodeURIComponent(id));
    const users = await loadUsers();

    async function saveParticipants(participants) {
      try {
        await api("/rotations/" + rotation.id, { method: "PUT", body: { ...rotation, participants } });
        render();
      } catch (error) {
        toast(error.message);
      }
    }

    async function makeActive(index) {
      try {
        await api("/rotations/" + rotation.id + "/active", { method: "POST", body: { index } });
        render();
      } catch (error) {
        toast(error.message);
      }
    }

    async function remove() {
      if (!confirmed(t("Delete the rotation {name}?", { name: rotation.name }))) return;
      try {
        await api("/rotations/" + rotation.id, { method: "DELETE" });
        forget("rotations");
        window.location.hash = "#/rotations";
      } catch (error) {
        toast(error.message);
      }
    }

    const people = rotation.participants;
    const current = rotation.shifts.length ? people.indexOf(rotation.oncall) : -1;
    const add = select(users.map((user) => [user.email, user.name || user.email]), "", { "aria-label": t("User") });
    fill(main, [
      back("#/rotations", t("Rotations")),
      header(rotation.name, [
        el("button", { type: "button", onclick: () => editRotation(rotation) }, [icon("edit"), t("Edit")]),
        el("button", { type: "button", class: "danger", onclick: remove }, [icon("trash"), t("Delete")]),
      ], rotation.description),
      el("div", { class: "facts" }, [
        el("span", {}, rotationText(rotation)),
        rotation.next_handoff ? el("span", {}, t("Next hand-off: {when}", { when: when(rotation.next_handoff) })) : null,
        usedBy(rotation.used_by),
      ]),
      section(t("Participants"), [
        people.length ? el("ol", { class: "participants" }, people.map((email, index) => el("li", { class: index === current ? "current" : "" }, [
          userLink(email),
          index === current ? badge(t("on call"), "ok") : el("button", { type: "button", class: "small-button", onclick: () => makeActive(index) }, t("Make active")),
          el("span", { class: "grow" }),
          index ? iconButton("up", t("Move up"), () => { const next = people.slice(); next.splice(index - 1, 0, next.splice(index, 1)[0]); saveParticipants(next); }) : null,
          index < people.length - 1 ? iconButton("down", t("Move down"), () => { const next = people.slice(); next.splice(index + 1, 0, next.splice(index, 1)[0]); saveParticipants(next); }) : null,
          iconButton("trash", t("Remove"), () => saveParticipants(people.filter((_, at) => at !== index))),
        ]))) : empty(t("Nobody yet.")),
        el("div", { class: "inline-form" }, [add, el("button", { type: "button", onclick: () => add.value && saveParticipants(people.concat(add.value)) }, [icon("plus"), t("Add participant")])]),
      ]),
      section(t("Upcoming shifts"), shiftList(rotation.shifts)),
    ]);
  }

  function usedBy(items) {
    if (!items || !items.length) return null;
    const href = { policy: "#/policies/", schedule: "#/schedules/", rotation: "#/rotations/", service: "#/services/" };
    return el("span", {}, [t("Used by") + ": ", ...items.flatMap((item, index) => [index ? ", " : "", el("a", { href: href[item.kind] + item.id }, item.name)])]);
  }

  function shiftList(shifts) {
    if (!shifts.length) return empty(t("No shifts."));
    return el("ul", { class: "shifts" }, shifts.map((shift) => el("li", {}, [
      userLink(shift.user),
      el("span", { class: "muted" }, when(shift.start) + " — " + when(shift.end)),
    ])));
  }

  // Schedules ------------------------------------------------------------------

  async function schedulesPage(main) {
    const schedules = await list("schedules", true);
    fill(main, [
      header(t("Schedules"), [el("button", { type: "button", class: "primary", onclick: () => editSchedule() }, [icon("plus"), t("New schedule")])],
        t("When whom: rules put users and rotations on call by days and hours; overrides change that for a while.")),
      schedules.length ? el("ul", { class: "rows" }, schedules.map((item) => el("li", {}, [
        el("div", { class: "grow" }, [
          el("a", { class: "row-title", href: "#/schedules/" + item.id }, item.name),
          item.description ? el("p", { class: "muted small" }, item.description) : null,
        ]),
        el("span", { class: "muted small" }, item.timezone),
      ]))) : empty(t("No schedules yet.")),
    ]);
  }

  function editSchedule(schedule) {
    const name = el("input", { type: "text", required: true, maxlength: "100", value: schedule ? schedule.name : "" });
    const description = el("textarea", { rows: "2", maxlength: "2000" }, schedule ? schedule.description : "");
    const timezone = zoneSelect(schedule ? schedule.timezone : zone());
    dialog(schedule ? t("Edit schedule") : t("New schedule"), [
      field(t("Name"), name),
      field(t("Description"), description),
      field(t("Time zone"), timezone, t("The days and hours of the rules are in this time zone.")),
    ], async () => {
      const body = { name: name.value, description: description.value, timezone: timezone.value };
      if (schedule) body.rules = schedule.rules.map(cleanRule);
      const saved = await api(schedule ? "/schedules/" + schedule.id : "/schedules", { method: schedule ? "PUT" : "POST", body });
      forget("schedules");
      if (schedule) render();
      else window.location.hash = "#/schedules/" + saved.id;
    });
  }

  function cleanRule(rule) {
    return { target: { type: rule.target.type, id: rule.target.id }, days: rule.days, start: rule.start, end: rule.end };
  }

  async function schedulePage(main, id) {
    const { params } = route();
    const days = 14;
    const from = params.get("from") || startOfDay(new Date()).toISOString();
    const schedule = await api("/schedules/" + encodeURIComponent(id) + "?" + new URLSearchParams({ from, days }));
    const users = await loadUsers();
    const rules = schedule.rules.map((rule) => ({ ...rule, days: rule.days.slice() }));
    const save = el("button", { type: "button", class: "primary", disabled: true }, t("Save rules"));
    const rulesNode = el("div");

    save.addEventListener("click", async () => {
      try {
        await api("/schedules/" + schedule.id, { method: "PUT", body: { name: schedule.name, description: schedule.description, timezone: schedule.timezone, rules: rules.map(cleanRule) } });
        toast(t("Saved"));
        render();
      } catch (error) {
        toast(error.message);
      }
    });

    function changed() {
      save.disabled = false;
      drawRules();
    }

    function drawRules() {
      fill(rulesNode, [
        rules.length ? el("div", { class: "table-wrap" }, el("table", { class: "list rules" }, [
          el("thead", {}, el("tr", {}, [t("Who"), t("Days"), t("From"), t("To"), ""].map((text) => el("th", {}, text)))),
          el("tbody", {}, rules.map((rule, index) => el("tr", {}, [
            el("td", {}, el("span", { class: "chip target-" + rule.target.type }, [el("span", { class: "chip-kind" }, t(TARGET_TYPES[rule.target.type])), rule.target.name])),
            el("td", {}, el("div", { class: "days" }, DAYS.map((day) => el("label", { class: "day" + (rule.days.includes(day) ? " on" : "") }, [
              el("input", { type: "checkbox", checked: rule.days.includes(day), onchange: (event) => {
                rule.days = event.target.checked ? [...rule.days, day].sort() : rule.days.filter((one) => one !== day);
                changed();
              } }),
              dayName(day),
            ])))),
            el("td", {}, el("input", { type: "time", value: rule.start, required: true, onchange: (event) => { rule.start = event.target.value; changed(); } })),
            el("td", {}, el("input", { type: "time", value: rule.end, required: true, onchange: (event) => { rule.end = event.target.value; changed(); } })),
            el("td", { class: "row-actions" }, iconButton("trash", t("Remove"), () => { rules.splice(index, 1); changed(); })),
          ]))),
        ])) : empty(t("No rules: nobody is on call.")),
        el("p", { class: "hint" }, t("A rule whose end is before its start runs over midnight; the same start and end is the whole day.")),
        targetPicker(["rotation", "user"], (target) => {
          rules.push({ target, days: [0, 1, 2, 3, 4, 5, 6], start: "00:00", end: "00:00" });
          changed();
        }),
      ]);
    }

    async function remove() {
      if (!confirmed(t("Delete the schedule {name}?", { name: schedule.name }))) return;
      try {
        await api("/schedules/" + schedule.id, { method: "DELETE" });
        forget("schedules");
        window.location.hash = "#/schedules";
      } catch (error) {
        toast(error.message);
      }
    }

    async function dropOverride(item) {
      if (!confirmed(t("Delete this override?"))) return;
      try {
        await api("/schedules/" + schedule.id + "/overrides/" + item.id, { method: "DELETE" });
        render();
      } catch (error) {
        toast(error.message);
      }
    }

    function shiftWeek(by) {
      const date = new Date(schedule.from);
      date.setDate(date.getDate() + by * 7);
      window.location.hash = "#/schedules/" + schedule.id + "?from=" + encodeURIComponent(date.toISOString());
    }

    fill(main, [
      back("#/schedules", t("Schedules")),
      header(schedule.name, [
        el("button", { type: "button", onclick: () => editSchedule(schedule) }, [icon("edit"), t("Edit")]),
        el("button", { type: "button", class: "danger", onclick: remove }, [icon("trash"), t("Delete")]),
      ], schedule.description),
      el("div", { class: "facts" }, [
        el("span", {}, [t("On call now") + ": ", ...(schedule.oncall.length ? schedule.oncall.map(userLink) : [t("nobody")])]),
        el("span", { class: "muted" }, t("Time zone") + ": " + schedule.timezone),
        usedBy(schedule.used_by),
      ]),
      section(t("Shifts"), [
        el("div", { class: "inline-form" }, [
          el("button", { type: "button", onclick: () => shiftWeek(-1) }, "←"),
          el("span", { class: "muted" }, new Date(schedule.from).toLocaleDateString(I18n.locale, { day: "numeric", month: "long" }) + " — "
            + new Date(new Date(schedule.from).getTime() + (days - 1) * 86400000).toLocaleDateString(I18n.locale, { day: "numeric", month: "long" })),
          el("button", { type: "button", onclick: () => shiftWeek(1) }, "→"),
        ]),
        timeline(schedule.shifts, new Date(schedule.from), days),
      ], [el("button", { type: "button", onclick: () => newOverride(schedule, users) }, [icon("plus"), t("Override")])]),
      section(t("Overrides"), schedule.overrides.length ? el("ul", { class: "shifts" }, schedule.overrides.map((item) => el("li", {}, [
        badge(t(OVERRIDE_TYPES[item.type])),
        userLink(item.user),
        item.type === "replace" ? [el("span", { class: "muted" }, t("instead of")), userLink(item.replace)] : null,
        el("span", { class: "muted grow" }, when(item.start) + " — " + when(item.end)),
        iconButton("trash", t("Delete"), () => dropOverride(item)),
      ]))) : empty(t("No overrides."))),
      section(t("Rules"), rulesNode, [save]),
    ]);
    drawRules();
  }

  function startOfDay(date) {
    const copyDate = new Date(date);
    copyDate.setHours(0, 0, 0, 0);
    return copyDate;
  }

  // A day per row, a bar per person across the 24 hours of the viewer.
  function timeline(shifts, from, days) {
    const colors = new Map();
    const color = (user) => {
      if (!colors.has(user)) colors.set(user, colors.size % 8);
      return colors.get(user);
    };
    const rows = [];
    for (let index = 0; index < days; index += 1) {
      const start = new Date(from);
      start.setDate(start.getDate() + index);
      const end = new Date(start);
      end.setDate(end.getDate() + 1);
      const span = end - start;
      const lanes = shifts.filter((shift) => new Date(shift.start) < end && new Date(shift.end) > start);
      const today = startOfDay(new Date()).getTime() === start.getTime();
      rows.push(el("div", { class: "tl-row" + (today ? " today" : "") }, [
        el("div", { class: "tl-day" }, start.toLocaleDateString(I18n.locale, { weekday: "short", day: "numeric", month: "short" })),
        el("div", { class: "tl-lanes" }, lanes.length ? lanes.map((shift) => {
          const left = Math.max(0, (new Date(shift.start) - start) / span);
          const right = Math.min(1, (new Date(shift.end) - start) / span);
          return el("div", { class: "tl-lane" }, el("a", {
            class: "tl-bar c" + color(shift.user),
            href: "#/users/" + encodeURIComponent(shift.user),
            style: `left:${(left * 100).toFixed(2)}%;width:${Math.max(0.5, (right - left) * 100).toFixed(2)}%`,
            title: userName(shift.user) + ": " + when(shift.start) + " — " + when(shift.end),
          }, userName(shift.user)));
        }) : el("div", { class: "tl-lane empty-lane" }, t("nobody"))),
      ]));
    }
    return el("div", { class: "timeline-grid" }, [
      el("div", { class: "tl-row tl-scale" }, [el("div", { class: "tl-day" }), el("div", { class: "tl-hours" }, [0, 6, 12, 18].map((hour) => el("span", { style: `left:${hour / 24 * 100}%` }, String(hour).padStart(2, "0") + ":00")))]),
      ...rows,
    ]);
  }

  function newOverride(schedule, users) {
    const options = users.map((user) => [user.email, user.name || user.email]);
    const type = select(Object.entries(OVERRIDE_TYPES).map(([key, label]) => [key, t(label)]), "replace");
    const user = select(options, state.me.email);
    const replace = select(options, schedule.oncall[0] || "");
    const replaceField = field(t("Instead of"), replace);
    const now = new Date();
    const local = (date) => new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    const start = el("input", { type: "datetime-local", required: true, value: local(now) });
    const end = el("input", { type: "datetime-local", required: true, value: local(new Date(now.getTime() + 8 * 3600000)) });
    type.addEventListener("change", () => replaceField.classList.toggle("hidden", type.value !== "replace"));
    dialog(t("Override"), [
      field(t("Kind"), type, t("Add puts someone on call as well, remove takes someone off, replace puts someone in another's place.")),
      field(t("User"), user),
      replaceField,
      el("div", { class: "form-row" }, [field(t("From"), start), field(t("To"), end)]),
      el("p", { class: "hint" }, t("Times in the time zone of this browser.")),
    ], async () => {
      await api("/schedules/" + schedule.id + "/overrides", { method: "POST", body: {
        type: type.value, user: user.value, replace: type.value === "replace" ? replace.value : "",
        start: new Date(start.value).toISOString(), end: new Date(end.value).toISOString(),
      } });
      render();
    });
  }

  // Users ----------------------------------------------------------------------

  async function usersPage(main) {
    const [users, oncall] = await Promise.all([loadUsers(), api("/oncall")]);
    const now = new Map(oncall.items.map((item) => [item.email, item]));
    const search = el("input", { type: "search", placeholder: t("Search"), "aria-label": t("Search"), oninput: () => draw() });
    const onlyNow = el("input", { type: "checkbox", onchange: () => draw() });
    const body = el("div");
    function draw() {
      const query = search.value.toLowerCase();
      const items = users.filter((user) => (!query || (user.name + " " + user.email).toLowerCase().includes(query)) && (!onlyNow.checked || now.has(user.email)));
      fill(body, items.length ? el("ul", { class: "rows" }, items.map((user) => {
        const where = now.get(user.email);
        return el("li", {}, [
          el("span", { class: "avatar", "aria-hidden": "true" }, initials(user)),
          el("div", { class: "grow" }, [
            el("a", { class: "row-title", href: "#/users/" + encodeURIComponent(user.email) }, user.name || user.email),
            el("p", { class: "muted small" }, user.email),
          ]),
          where ? [badge(t("on call"), "ok"), el("span", { class: "muted small" }, [...where.schedules, ...where.rotations].map((item) => item.name).join(", "))] : null,
        ]);
      })) : empty(t("Nobody found.")));
    }
    fill(main, [
      header(t("Users"), state.admin && !shared ? [el("button", { type: "button", class: "primary", onclick: () => showSettings("users") }, [icon("plus"), t("Invite")])] : []),
      el("div", { class: "toolbar" }, [search, el("label", { class: "check" }, [onlyNow, t("On call now")])]),
      body,
    ]);
    draw();
  }

  function initials(user) {
    return (user.name || user.email).split(/[\s@.]+/).filter(Boolean).slice(0, 2).map((word) => word[0].toUpperCase()).join("");
  }

  async function userPage(main, email) {
    const user = await api("/users/" + encodeURIComponent(email));
    await loadUsers();
    const own = user.email === state.me.email;
    const base = "/users/" + encodeURIComponent(user.email);
    const offered = Object.entries(state.me.channels || {}).filter(([kind, on]) => on && kind !== "slack" && kind !== "sns").map(([kind]) => [kind, t(METHOD_TYPES[kind])]);

    async function call(path, options, message) {
      try {
        const result = await api(base + path, options);
        if (message) toast(message);
        return result;
      } catch (error) {
        toast(error.message);
        throw error;
      }
    }

    function verify(method) {
      const code = el("input", { type: "text", inputmode: "numeric", pattern: "[0-9]{6}", maxlength: "6", required: true, autocomplete: "one-time-code" });
      dialog(t("Verify {name}", { name: method.name }), [
        el("p", {}, t("We sent a code to {value}.", { value: method.value })),
        field(t("Code"), code),
        el("button", { type: "button", class: "link-button", onclick: () => call("/methods/" + method.id + "/code", { method: "POST" }, t("A new code is on its way")).catch(() => {}) }, t("Send a new code")),
      ], async () => {
        await api(base + "/methods/" + method.id + "/verify", { method: "POST", body: { code: code.value.trim() } });
        render();
      }, t("Verify"));
    }

    function addMethod() {
      const type = select(offered, offered[0] && offered[0][0]);
      const name = el("input", { type: "text", maxlength: "100", placeholder: t("Name, such as Work phone") });
      const value = el("input", { type: "text", required: true });
      const hint = el("span", { class: "hint" });
      const updates = el("input", { type: "checkbox" });
      const hints = {
        email: t("An email address."),
        sms: t("A phone number in international format, such as +491701234567."),
        voice: t("A phone number in international format; the call reads the alert out."),
        telegram: t("Your chat id with the bot: write /start to the bot, then ask @userinfobot for your id."),
        webhook: t("An https:// address that gets a JSON POST of each notification."),
      };
      const sync = () => { hint.textContent = hints[type.value] || ""; };
      type.addEventListener("change", sync);
      sync();
      dialog(t("Add contact method"), [
        field(t("Type"), type),
        field(t("Name"), name),
        el("label", {}, [t("Address"), value, hint]),
        el("label", { class: "check" }, [updates, t("Also tell me when an alert I was notified about is acknowledged or closed")]),
      ], async () => {
        const method = await api(base + "/methods", { method: "POST", body: { type: type.value, name: name.value, value: value.value, status_updates: updates.checked } });
        await render();
        if (!method.verified) verify(method);
      }, t("Add"));
    }

    function addRule() {
      const methods = user.methods.filter((method) => method.verified);
      const method = select(methods.map((one) => [one.id, one.name + " · " + t(METHOD_TYPES[one.type])]), methods[0] && methods[0].id);
      const delay = el("input", { type: "number", min: "0", max: "1440", value: "0", class: "narrow" });
      dialog(t("Add notification rule"), [
        field(t("Contact method"), method),
        field(t("After, minutes"), delay, t("Counted from the moment an escalation step reaches you.")),
      ], async () => {
        await api(base + "/rules", { method: "POST", body: { cm: method.value, delay: Number(delay.value) } });
        render();
      }, t("Add"));
    }

    function editProfile() {
      const name = el("input", { type: "text", required: true, maxlength: "100", value: user.name });
      const timezone = zoneSelect(user.timezone || browserZone);
      dialog(t("Profile"), [field(t("Name"), name), field(t("Time zone"), timezone, t("The page shows times in it."))], async () => {
        const saved = await api("/me", { method: "PUT", body: { name: name.value, timezone: timezone.value } });
        Object.assign(state.me, saved);
        render();
      });
    }

    const methodsById = new Map(user.methods.map((method) => [method.id, method]));
    const where = user.oncall;
    fill(main, [
      back("#/users", t("Users")),
      header(el("span", { class: "title-with-avatar" }, [el("span", { class: "avatar large", "aria-hidden": "true" }, initials(user)), user.name]),
        own ? [el("button", { type: "button", onclick: editProfile }, [icon("edit"), t("Profile")])] : [], user.email),
      el("div", { class: "facts" }, [
        where.now ? badge(t("on call now"), "ok") : el("span", { class: "muted" }, t("not on call now")),
        where.schedules.length ? el("span", {}, [t("Schedules") + ": ", ...where.schedules.flatMap((item, index) => [index ? ", " : "", el("a", { href: "#/schedules/" + item.id }, item.name)])]) : null,
        where.rotations.length ? el("span", {}, [t("Rotations") + ": ", ...where.rotations.flatMap((item, index) => [index ? ", " : "", el("a", { href: "#/rotations/" + item.id }, item.name + (item.now ? " ●" : ""))])]) : null,
        where.policies.length ? el("span", {}, [t("Escalation policies") + ": ", ...where.policies.flatMap((item, index) => [index ? ", " : "", el("a", { href: "#/policies/" + item.id }, item.name)])]) : null,
      ]),
      section(t("Contact methods"), user.methods.length ? el("div", { class: "table-wrap" }, el("table", { class: "list" }, [
        el("thead", {}, el("tr", {}, [t("Name"), t("Type"), t("Address"), t("Status updates"), ""].map((text) => el("th", {}, text)))),
        el("tbody", {}, user.methods.map((method) => el("tr", { class: method.disabled ? "disabled" : "" }, [
          el("td", {}, method.name),
          el("td", { class: "nowrap" }, t(METHOD_TYPES[method.type])),
          el("td", { class: "grow mono small" }, [method.value, " ", method.verified ? null : badge(t("not verified"), "warn")]),
          el("td", {}, user.editable ? el("input", { type: "checkbox", checked: method.status_updates, "aria-label": t("Status updates"),
            onchange: (event) => call("/methods/" + method.id, { method: "PUT", body: { status_updates: event.target.checked } }, t("Saved")).catch(() => {}) }) : (method.status_updates ? "✓" : "")),
          el("td", { class: "row-actions" }, user.editable ? [
            method.verified
              ? el("button", { type: "button", class: "small-button", onclick: () => call("/methods/" + method.id + "/test", { method: "POST" }).then((result) => toast(t("Test: {status}", { status: t(result.status) }) + (result.error ? " — " + result.error : ""))).catch(() => {}) }, t("Test"))
              : el("button", { type: "button", class: "small-button", onclick: async () => { try { await call("/methods/" + method.id + "/code", { method: "POST" }); } catch (error) { if (error.code !== "wait") return; } verify(method); } }, t("Verify")),
            iconButton("trash", t("Delete"), async () => {
              if (!confirmed(t("Delete {name}? Its notification rules go with it.", { name: method.name }))) return;
              await call("/methods/" + method.id, { method: "DELETE" }).catch(() => {});
              render();
            }),
          ] : null),
        ]))),
      ])) : empty(t("No contact methods.")), user.editable ? [el("button", { type: "button", onclick: addMethod }, [icon("plus"), t("Add")])] : null),
      user.editable ? section(t("Notification rules"), [
        user.rules.length ? el("ul", { class: "shifts" }, user.rules.map((rule) => {
          const method = methodsById.get(rule.cm);
          return el("li", {}, [
            el("strong", { class: "nowrap" }, Number(rule.delay) ? t("After {time}", { time: minutesText(rule.delay) }) : t("Immediately")),
            el("span", { class: "grow" }, method ? method.name + " · " + t(METHOD_TYPES[method.type]) + (method.verified ? "" : " (" + t("not verified") + ")") : "?"),
            iconButton("trash", t("Delete"), async () => { await call("/rules/" + rule.id, { method: "DELETE" }).catch(() => {}); render(); }),
          ]);
        })) : el("p", { class: "error" }, t("No rules: alerts will not reach this user.")),
        el("p", { class: "hint" }, t("When an escalation step reaches the user, each rule sends a notification after its delay, until the alert is acknowledged.")),
      ], [el("button", { type: "button", onclick: addRule }, [icon("plus"), t("Add")])]) : null,
      own ? section(t("Calendar subscription"), [
        el("p", { class: "hint" }, t("Your shifts in every schedule, for Google Calendar, Apple Calendar or Outlook: subscribe to the address. Anyone with the address sees your shifts; a new address stops the old one.")),
        user.calendar ? copyField(user.calendar) : null,
        el("button", { type: "button", onclick: async () => { if (!user.calendar || confirmed(t("Make a new address? The old one stops working."))) { await call("/calendar", { method: "POST" }).catch(() => {}); render(); } } },
          user.calendar ? t("New address") : t("Make an address")),
      ]) : null,
    ]);
  }

  // Channels -------------------------------------------------------------------

  async function channelsPage(main) {
    const channels = await list("channels", true);
    const offered = ["slack", "telegram", "webhook", "sns"].filter((kind) => (state.me.channels || {})[kind]);
    const topics = state.me.sns_topics || [];

    function edit(channel) {
      const name = el("input", { type: "text", required: true, maxlength: "100", value: channel ? channel.name : "" });
      const type = select(offered.map((kind) => [kind, t(METHOD_TYPES[kind])]), channel ? channel.type : offered[0], channel ? { disabled: true } : {});
      const value = el("input", { type: "text", required: !channel, placeholder: channel ? t("Unchanged") : "", list: "sns-topics" });
      const topicList = el("datalist", { id: "sns-topics" }, topics.map((topic) => el("option", { value: topic })));
      const hint = el("span", { class: "hint" });
      const hints = {
        slack: t("The address of an incoming webhook of a Slack app (https://hooks.slack.com/...)."),
        telegram: t("The id of a group or channel the bot is in, such as -1001234567890, or @channelname."),
        webhook: t("An https:// address that gets a JSON POST of each notification."),
        sns: t("The ARN of a topic this site may publish to (sns_topic_arns). Subscribers get the JSON of each alert and of its acknowledgement and closing; mail and SMS subscriptions get text."),
      };
      const sync = () => { hint.textContent = hints[type.value]; };
      type.addEventListener("change", sync);
      sync();
      dialog(channel ? t("Edit channel") : t("New channel"), [field(t("Name"), name), field(t("Type"), type), el("label", {}, [t("Address"), value, hint]), topicList], async () => {
        await api(channel ? "/channels/" + channel.id : "/channels", { method: channel ? "PUT" : "POST", body: { name: name.value, type: type.value, value: value.value } });
        forget("channels");
        render();
      });
    }

    async function test(channel) {
      try {
        const result = await api("/channels/" + channel.id + "/test", { method: "POST" });
        toast(t("Test: {status}", { status: t(result.status) }) + (result.error ? " — " + result.error : ""));
      } catch (error) {
        toast(error.message);
      }
    }

    async function remove(channel) {
      if (!confirmed(t("Delete the channel {name}?", { name: channel.name }))) return;
      try {
        await api("/channels/" + channel.id, { method: "DELETE" });
        forget("channels");
        render();
      } catch (error) {
        toast(error.message);
      }
    }

    fill(main, [
      header(t("Channels"), [el("button", { type: "button", class: "primary", onclick: () => edit() }, [icon("plus"), t("New channel")])],
        t("Team chats and webhooks that a step of an escalation policy posts the alert to.")),
      channels.length ? el("ul", { class: "rows" }, channels.map((channel) => el("li", {}, [
        badge(t(METHOD_TYPES[channel.type])),
        el("div", { class: "grow" }, [el("span", { class: "row-title" }, channel.name), el("p", { class: "muted small mono" }, channel.value)]),
        el("button", { type: "button", class: "small-button", onclick: () => test(channel) }, t("Test")),
        iconButton("edit", t("Edit"), () => edit(channel)),
        iconButton("trash", t("Delete"), () => remove(channel)),
      ]))) : empty(t("No channels yet.")),
    ]);
  }

  // The link of a notification ---------------------------------------------------

  async function showAct(token) {
    const result = el("p", { role: "status" });
    loginCard([el("img", { class: "login-mark", src: "/favicon.svg", alt: "" }), el("p", { class: "muted" }, t("Loading…"))]);
    let data;
    try {
      data = await request("/public/act?token=" + encodeURIComponent(token || ""));
    } catch (error) {
      loginCard([el("img", { class: "login-mark", src: "/favicon.svg", alt: "" }), el("h1", {}, t("On call")), el("p", { class: "error" }, error.message),
        el("a", { href: "#/alerts" }, t("Open the app"))]);
      return;
    }
    function draw() {
      const alert = data.alert;
      loginCard([
        el("img", { class: "login-mark", src: "/favicon.svg", alt: "" }),
        el("h1", {}, "#" + alert.id + " " + alert.summary),
        el("p", { class: "facts" }, [statusBadge(alert.status), " ", alert.service_name, " · ", when(alert.created)]),
        alert.details ? el("pre", { class: "details" }, alert.details) : null,
        alert.status !== "closed" ? el("div", { class: "dialog-actions start" }, [
          alert.status === "triggered" ? el("button", { type: "button", class: "primary", onclick: () => act("ack") }, t("Acknowledge")) : null,
          el("button", { type: "button", class: "danger", onclick: () => act("close") }, t("Close")),
        ]) : null,
        result,
        el("a", { href: "#/alerts/" + alert.id, onclick: () => { window.location.hash = "#/alerts/" + alert.id; window.location.reload(); } }, t("Open in the app")),
      ]);
    }
    async function act(action) {
      try {
        data = await request("/public/act", { method: "POST", body: { token, action } });
        draw();
        result.textContent = action === "ack" ? t("Acknowledged. The escalation has stopped.") : t("Closed.");
      } catch (error) {
        result.textContent = error.message;
      }
    }
    draw();
  }

  // Settings -------------------------------------------------------------------

  async function showSettings(sectionKey) {
    try {
      const payload = (await freshSession()).getIdToken().payload;
      state.admin = [].concat(payload["cognito:groups"] || []).includes("admins");
    } catch (error) {
      // Offline or signed out: show what the current session allows.
    }
    const sections = [["language", t("Language")]];
    if (!shared) sections.push(["security", t("Password and 2FA")]);
    if (state.admin) sections.push(["users", t("Users")], ["messages", t("Messages")]);
    // Backups of the whole site (backups.js): administrators, where the
    // module has them on, and in a demo.
    if (state.admin && (config.backup || config.demo) && window.SiteBackups) sections.push(["backups", window.SiteBackups.title(I18n.lang)]);
    sections.push(["version", t("Version")]);
    let current = sections.some(([key]) => key === sectionKey) ? sectionKey : sections[0][0];
    const body = el("div", { class: "settings-body" });
    const tabs = el("div", { class: "tabs", role: "tablist" });
    const wrap = el("div", { class: "dialog-wrap", onclick: (event) => { if (event.target === wrap) wrap.remove(); } }, [
      el("section", { class: "dialog settings-dialog", role: "dialog", "aria-modal": "true", "aria-label": t("Settings") }, [
        el("header", { class: "dialog-head" }, [el("h2", {}, t("Settings")), iconButton("close", t("Close"), () => wrap.remove())]),
        tabs,
        body,
      ]),
    ]);
    function draw() {
      fill(tabs, sections.map(([key, label]) => el("button", {
        type: "button", role: "tab", class: key === current ? "tab active" : "tab", "aria-selected": String(key === current),
        onclick: () => { current = key; draw(); },
      }, label)));
      body.replaceChildren();
      ({ language: languageSection, security: securitySection, users: accountsSection, messages: messagesSection, backups: backupsSection, version: versionSection })[current](body);
    }
    document.querySelector(".dialog-wrap")?.remove();
    document.body.append(wrap);
    draw();
  }

  function backupsSection(body) {
    window.SiteBackups.render(body, {
      apiBase: config.apiBase || "/api",
      token: async () => (await currentSession()).getIdToken().getJwtToken(),
      lang: I18n.lang,
      demo: Boolean(shared),
      contents: config.backupContents || {},
    });
  }

  function languageSection(body) {
    body.append(languagePicker());
  }

  function securitySection(body) {
    const password = el("div");
    const totp = el("div");
    body.append(
      el("section", { class: "settings-group" }, [el("h3", {}, t("Password")), password]),
      el("section", { class: "settings-group" }, [el("h3", {}, t("Two-factor authentication")), totp]),
    );
    passwordSection(password);
    totpSection(totp);
  }

  function passwordSection(body) {
    const error = el("p", { class: "error", role: "alert" });
    const oldPassword = el("input", { type: "password", autocomplete: "current-password", required: true });
    const newPassword = el("input", { type: "password", autocomplete: "new-password", required: true, minlength: "12" });
    const again = el("input", { type: "password", autocomplete: "new-password", required: true, minlength: "12" });
    const form = el("form", {
      onsubmit: async (event) => {
        event.preventDefault();
        error.textContent = "";
        if (newPassword.value !== again.value) {
          error.textContent = t("The new passwords do not match");
          return;
        }
        try {
          const user = await signedInUser();
          await new Promise((resolve, reject) => user.changePassword(oldPassword.value, newPassword.value, (failure) => (failure ? reject(failure) : resolve())));
          form.reset();
          toast(t("Password changed"));
        } catch (failure) {
          error.textContent = authMessage(failure);
        }
      },
    }, [
      field(t("Current password"), oldPassword),
      field(t("New password"), newPassword),
      field(t("New password again"), again),
      el("p", { class: "hint" }, t("At least 12 characters with upper and lower case letters, a digit and a symbol.")),
      el("div", { class: "dialog-actions" }, el("button", { type: "submit", class: "primary" }, t("Change password"))),
      error,
    ]);
    body.append(form);
  }

  async function totpSection(body) {
    body.append(el("p", { class: "muted" }, t("Checking…")));
    let user;
    let enabled;
    try {
      user = await signedInUser();
      enabled = await new Promise((resolve, reject) => user.getUserData((error, data) => (error ? reject(error) : resolve((data.UserMFASettingList || []).includes("SOFTWARE_TOKEN_MFA"))), { bypassCache: true }));
    } catch (error) {
      fill(body, el("p", { class: "error" }, authMessage(error)));
      return;
    }
    const setTotp = (on) => new Promise((resolve, reject) => user.setUserMfaPreference(null, { Enabled: on, PreferredMfa: on }, (error) => (error ? reject(error) : resolve())));
    function draw() {
      fill(body, [
        enabled
          ? el("p", { class: "totp-status" }, [badge(t("on"), "ok"), " ", t("Signing in asks for a code from the authenticator app.")])
          : el("p", { class: "totp-status muted" }, t("Off. With it, signing in asks for a code from an app such as Google Authenticator or 1Password as well as the password.")),
        el("div", { class: "dialog-actions" }, enabled
          ? el("button", { type: "button", class: "danger", onclick: async () => { if (!confirmed(t("Turn two-factor authentication off?"))) return; try { await setTotp(false); enabled = false; draw(); } catch (error) { toast(authMessage(error)); } } }, t("Turn off"))
          : el("button", { type: "button", class: "primary", onclick: setup }, t("Turn on"))),
      ]);
    }
    async function setup() {
      let secret;
      try {
        secret = await new Promise((resolve, reject) => user.associateSoftwareToken({ associateSecretCode: resolve, onFailure: reject }));
      } catch (error) {
        toast(authMessage(error));
        return;
      }
      const issuer = window.location.hostname;
      const uri = "otpauth://totp/" + encodeURIComponent(issuer + ":" + state.me.email) + "?secret=" + secret + "&issuer=" + encodeURIComponent(issuer);
      const error = el("p", { class: "error", role: "alert" });
      const code = el("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9]{6}", maxlength: "6", required: true });
      fill(body, el("form", {
        onsubmit: async (event) => {
          event.preventDefault();
          try {
            await new Promise((resolve, reject) => user.verifySoftwareToken(code.value.trim(), t("On call"), { onSuccess: resolve, onFailure: reject }));
            await setTotp(true);
            enabled = true;
            toast(t("Two-factor authentication is on"));
            draw();
          } catch (failure) {
            error.textContent = authMessage(failure);
          }
        },
      }, [
        el("p", {}, t("1. Scan the code with the authenticator app, or type the key in.")),
        qrCode(uri),
        el("p", {}, el("code", { class: "totp-secret" }, secret.replace(/(.{4})/g, "$1 ").trim())),
        field(t("2. The code from the app"), code),
        el("div", { class: "dialog-actions" }, el("button", { type: "submit", class: "primary" }, t("Confirm and turn on"))),
        error,
      ]));
      code.focus();
    }
    draw();
  }

  function qrCode(text) {
    if (!window.qrcode) return null;
    const qr = window.qrcode(0, "M");
    qr.addData(text);
    qr.make();
    const count = qr.getModuleCount();
    const size = count + 8;
    let d = "";
    for (let row = 0; row < count; row += 1) {
      for (let col = 0; col < count; col += 1) {
        if (qr.isDark(row, col)) d += "M" + (col + 4) + " " + (row + 4) + "h1v1h-1z";
      }
    }
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 " + size + " " + size);
    svg.setAttribute("class", "qr");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", t("QR code for the authenticator app"));
    const back = document.createElementNS(ns, "rect");
    back.setAttribute("width", size);
    back.setAttribute("height", size);
    back.setAttribute("fill", "#fff");
    const dots = document.createElementNS(ns, "path");
    dots.setAttribute("d", d);
    dots.setAttribute("fill", "#000");
    dots.setAttribute("shape-rendering", "crispEdges");
    svg.append(back, dots);
    return svg;
  }

  function secretNote(email, password, kind) {
    const text = {
      emailed: t("The invitation went to {email}. If it does not arrive, pass on the temporary password yourself:", { email }),
      reset: t("New temporary password of {email}:", { email }),
    }[kind];
    return el("div", { class: "secret-note", role: "status" }, [
      el("p", {}, text),
      el("code", {}, password),
      el("p", { class: "hint" }, t("Shown once. It has to be changed at the first sign-in.")),
    ]);
  }

  async function accountsSection(body) {
    const note = el("div");
    const tableNode = el("div", { class: "table-wrap" }, el("p", { class: "muted" }, t("Loading…")));
    const email = el("input", { type: "email", required: true, placeholder: "name@example.com", "aria-label": t("Email") });
    const name = el("input", { type: "text", maxlength: "100", placeholder: t("Name"), "aria-label": t("Name") });
    const admin = el("input", { type: "checkbox" });
    const invite = shared ? el("p", { class: "demo-note" }, t("In the demo the users can be looked at, not changed.")) : el("form", {
      class: "invite",
      onsubmit: async (event) => {
        event.preventDefault();
        try {
          const created = await api("/admin/users", { method: "POST", body: { email: email.value, name: name.value, admin: admin.checked } });
          fill(note, secretNote(created.email, created.temporary_password, "emailed"));
          email.value = "";
          name.value = "";
          admin.checked = false;
          await load();
        } catch (error) {
          toast(error.message);
        }
      },
    }, [email, name, el("label", { class: "check" }, [admin, t("administrator")]), el("button", { type: "submit", class: "primary" }, t("Invite"))]);
    body.append(invite, note, tableNode);

    async function change(user, changes, question) {
      if (question && !confirmed(question)) return;
      try {
        const result = await api("/admin/users", { method: "PUT", body: { email: user.email, ...changes } });
        if (result.temporary_password) fill(note, secretNote(user.email, result.temporary_password, "reset"));
        await load();
      } catch (error) {
        toast(error.message);
      }
    }

    async function remove(user) {
      if (!confirmed(t("Delete the user {email}? Their contact methods and rules go too.", { email: user.email }))) return;
      try {
        await api("/admin/users?email=" + encodeURIComponent(user.email), { method: "DELETE" });
        toast(t("Deleted"));
        await load();
      } catch (error) {
        toast(error.message);
      }
    }

    async function load() {
      let users;
      try {
        users = (await api("/admin/users")).items;
      } catch (error) {
        fill(tableNode, el("p", { class: "error" }, error.message));
        return;
      }
      const statuses = { CONFIRMED: t("active"), FORCE_CHANGE_PASSWORD: t("invited"), RESET_REQUIRED: t("password reset") };
      fill(tableNode, el("table", { class: "users" }, [
        el("thead", {}, el("tr", {}, [t("Email"), t("Status"), "2FA", t("Admin"), ""].map((text) => el("th", {}, text)))),
        el("tbody", {}, users.map((user) => el("tr", { class: user.enabled ? "" : "disabled" }, [
          el("td", {}, [user.email, user.self ? el("span", { class: "muted" }, " " + t("(you)")) : null]),
          el("td", {}, user.enabled ? statuses[user.status] || user.status : t("disabled")),
          el("td", { class: user.mfa ? "" : "muted" }, [el("span", { class: "narrow-only" }, "2FA: "), user.mfa ? t("on") : t("off")]),
          el("td", {}, el("label", { class: "admin-toggle" }, [
            el("input", { type: "checkbox", checked: user.admin, disabled: user.self || shared, "aria-label": t("Administrator {email}", { email: user.email }),
              onchange: (event) => change(user, { admin: event.target.checked }) }),
            el("span", { class: "narrow-only" }, t("administrator")),
          ])),
          el("td", { class: "row-actions" }, user.self || shared ? null : [
            el("button", { type: "button", onclick: () => change(user, { reset_password: true }, t("Give {email} a new temporary password? The old one stops working.", { email: user.email })) }, t("New password")),
            user.mfa ? el("button", { type: "button", onclick: () => change(user, { reset_mfa: true }, t("Reset two-factor authentication of {email}?", { email: user.email })) }, t("Reset 2FA")) : null,
            el("button", { type: "button", onclick: () => change(user, { enabled: !user.enabled }) }, user.enabled ? t("Disable") : t("Enable")),
            el("button", { type: "button", class: "danger", onclick: () => remove(user) }, t("Delete")),
          ]),
        ]))),
      ]));
    }
    await load();
  }

  async function messagesSection(body) {
    const tableNode = el("div", { class: "table-wrap" }, el("p", { class: "muted" }, t("Loading…")));
    const more = el("div", { class: "more" });
    let items = [];
    let cursor = null;
    body.append(el("p", { class: "hint" }, t("Every notification, verification code and test message of the last days, and whether it went out.")), tableNode, more);
    async function load() {
      try {
        const page = await api("/admin/messages" + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""));
        items = items.concat(page.items);
        cursor = page.cursor;
      } catch (error) {
        fill(tableNode, el("p", { class: "error" }, error.message));
        return;
      }
      const kinds = { sent: "ok", failed: "bad", demo: "warn", off: "" };
      fill(tableNode, items.length ? el("table", { class: "users messages" }, [
        el("thead", {}, el("tr", {}, [t("Time"), t("Kind"), t("Type"), t("To"), t("Alert"), t("Status")].map((text) => el("th", {}, text)))),
        el("tbody", {}, items.map((item) => el("tr", {}, [
          el("td", { class: "nowrap" }, when(item.at)),
          el("td", {}, t(item.kind)),
          el("td", {}, t(METHOD_TYPES[item.type] || item.type)),
          el("td", {}, [item.user ? userName(item.user) + " · " : "", el("span", { class: "mono small" }, item.destination)]),
          el("td", {}, item.alert ? el("a", { href: "#/alerts/" + item.alert, onclick: () => document.querySelector(".dialog-wrap")?.remove() }, "#" + item.alert) : ""),
          el("td", { title: item.error || item.text }, [badge(t(item.status), kinds[item.status]), item.error ? el("span", { class: "small muted" }, " " + item.error) : null]),
        ]))),
      ]) : el("p", { class: "muted" }, t("Nothing yet.")));
      fill(more, cursor ? el("button", { type: "button", onclick: load }, t("Load more")) : null);
    }
    await load();
  }

  async function versionSection(body) {
    body.append(el("p", { class: "muted" }, t("Checking…")));
    let info;
    try {
      info = await api("/version");
    } catch (error) {
      fill(body, el("p", { class: "error" }, error.message));
      return;
    }
    const link = (href, text) => el("a", { href, target: "_blank", rel: "noopener" }, text);
    let status;
    if (info.error) status = el("p", { class: "error" }, t("GitHub did not answer, so there are no releases to show. Try again later."));
    else if (!info.repository) status = el("p", { class: "muted" }, t("The release check is off."));
    else if (!info.latest) status = el("p", { class: "muted" }, t("No releases yet."));
    else if (!info.newer.length) status = el("p", { class: "totp-status" }, [badge(t("up to date"), "ok"), " ", t("This is the newest release.")]);
    else status = el("p", { class: "totp-status" }, [badge(t("newer out"), "warn"), " ", t("Released since this version: {count}", { count: info.newer.length })]);
    fill(body, [
      el("dl", { class: "version-facts" }, [
        el("dt", {}, t("Version")),
        el("dd", {}, info.version && info.url ? link(info.url + "/tag/" + encodeURIComponent(info.version), info.version) : info.version || "—"),
        el("dt", {}, t("Repository")),
        el("dd", {}, info.repository ? link(info.url, info.repository) : "—"),
      ]),
      status,
      info.newer.length ? el("ul", { class: "releases" }, info.newer.map((release) => el("li", {}, [
        el("strong", {}, link(release.url, release.title)),
        release.date ? el("span", { class: "muted" }, " · " + release.date) : null,
        release.notes ? el("p", { class: "release-notes" }, release.notes) : null,
      ]))) : null,
    ]);
  }

  // Start ----------------------------------------------------------------------

  window.addEventListener("hashchange", () => {
    window.onbeforeunload = null;
    document.querySelector(".dialog-wrap")?.remove();
    render();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") document.querySelector(".dialog-wrap")?.remove();
  });

  async function boot() {
    if (route().parts[0] === "act") {
      render();
      return;
    }
    if (!window.AmazonCognitoIdentity || !config.userPoolId) {
      root.textContent = t("The scripts did not load. Reload the page.");
      return;
    }
    let session;
    try {
      session = await freshSession();
    } catch (error) {
      showLogin();
      return;
    }
    state.admin = [].concat(session.getIdToken().payload["cognito:groups"] || []).includes("admins");
    root.replaceChildren(el("p", { class: "loading" }, t("Loading…")));
    try {
      state.me = await api("/me");
      await loadUsers();
    } catch (error) {
      if (!error.session) root.replaceChildren(el("p", { class: "loading" }, error.message));
      return;
    }
    state.admin = state.admin || state.me.admin;
    if (!window.location.hash || window.location.hash === "#" || route().parts[0] === "act") window.location.hash = "#/alerts";
    render();
  }

  boot();
})();
