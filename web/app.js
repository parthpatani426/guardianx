import { TileMap } from "./map.js";
import { MediaSession, MEDIA_LABELS } from "./media.js";

/* ------------------------------------------------------------------ utils */
const $ = (selector, root = document) => root.querySelector(selector);
const appEl = $("#app");
const toastEl = $("#toast");
const modalRoot = $("#modal-root");

const store = {
  get token() {
    return localStorage.getItem("gx.token") || "";
  },
  set token(value) {
    value ? localStorage.setItem("gx.token", value) : localStorage.removeItem("gx.token");
  },
  get deviceToken() {
    return localStorage.getItem("gx.device") || "";
  },
  set deviceToken(value) {
    value ? localStorage.setItem("gx.device", value) : localStorage.removeItem("gx.device");
  },
  get familyId() {
    return localStorage.getItem("gx.family") || "";
  },
  set familyId(value) {
    value ? localStorage.setItem("gx.family", value) : localStorage.removeItem("gx.family");
  },
  get deviceId() {
    return localStorage.getItem("gx.deviceId") || "";
  },
  set deviceId(value) {
    value ? localStorage.setItem("gx.deviceId", value) : localStorage.removeItem("gx.deviceId");
  },
  get view() {
    return viewFromPath(location.pathname);
  },
};

/* Every screen is its own URL. The server serves index.html for each of these paths and
   the SPA renders the view; links are real links, so reload and back/forward work. */
const VIEW_PATHS = {
  home: "/dashboard",
  usage: "/usage",
  alerts: "/alerts",
  profile: "/profile",
  companion: "/companion",
};

function viewFromPath(pathname) {
  const path = (pathname || "/").replace(/\/+$/, "") || "/";
  const found = Object.entries(VIEW_PATHS).find(([, href]) => href === path);
  return found ? found[0] : "home";
}

function goToView(view, { replace = false } = {}) {
  const href = viewPath(view);
  if (location.pathname !== href) {
    history[replace ? "replaceState" : "pushState"]({}, "", href);
  }
  render();
}

const viewPath = (view) => VIEW_PATHS[view] || VIEW_PATHS.home;

const state = {
  meta: null,
  user: null,
  families: [],
  familyId: store.familyId,
  family: null,
  devices: [],
  deviceId: store.deviceId,
  dashboard: null,
  usage: null,
  activity: null,
  geo: null,
  policies: null,
  sessions: [],
  fenceEvents: [],
  companion: null,
  enrollment: null,
  deviceMenuOpen: false,
  ws: null,
  wsPing: null,
  refreshTimer: null,
  simTimer: null,
  pollTimer: null,
  busy: false,
  authMethod: "password",
  otpSent: false,
  otpEmail: "",
  otpDevCode: "",
  otpMode: "login",
  reset: null,
  media: null,
  mediaStatus: "",
  mediaStream: null,
  viewer: null,
};

const ICONS = {
  home: '<path d="M3.5 10.7 12 4l8.5 6.7V20a1 1 0 0 1-1 1h-4.6v-6.2H9.1V21H4.5a1 1 0 0 1-1-1z"/>',
  clock: '<circle cx="12" cy="12" r="8.3"/><path d="M12 7.4v4.9l3.1 1.9"/>',
  bell: '<path d="M6.6 9.6a5.4 5.4 0 0 1 10.8 0c0 4.1 1.4 5.4 1.4 5.4H5.2s1.4-1.3 1.4-5.4Z"/><path d="M9.9 18.5a2.2 2.2 0 0 0 4.2 0"/>',
  user: '<circle cx="12" cy="8.3" r="3.5"/><path d="M4.9 20c.8-3.6 3.7-5.6 7.1-5.6s6.3 2 7.1 5.6"/>',
  pin: '<path d="M12 21s6.4-6 6.4-10.4A6.4 6.4 0 0 0 5.6 10.6C5.6 15 12 21 12 21Z"/><circle cx="12" cy="10.4" r="2.3"/>',
  shield: '<path d="M12 3.4 19 6v6c0 4.4-3 8-7 9.5-4-1.5-7-5.1-7-9.5V6l7-2.6Z"/>',
  lock: '<rect x="5" y="10.5" width="14" height="9.5" rx="2.4"/><path d="M8.2 10.5V8a3.8 3.8 0 0 1 7.6 0v2.5"/>',
  pause: '<rect x="7.5" y="5.5" width="3.4" height="13" rx="1.2"/><rect x="13.1" y="5.5" width="3.4" height="13" rx="1.2"/>',
  plus: '<path d="M12 5.5v13M5.5 12h13"/>',
  chevron: '<path d="M9.5 5.5 16 12l-6.5 6.5"/>',
  back: '<path d="M14.5 5.5 8 12l6.5 6.5"/>',
  close: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  check: '<path d="M5 12.6l4.6 4.6L19 6.8"/>',
  play: '<path d="M8.5 5.6v12.8L19 12z"/>',
  stop: '<rect x="6.5" y="6.5" width="11" height="11" rx="2"/>',
  grid: '<rect x="4" y="4" width="7" height="7" rx="2"/><rect x="13" y="4" width="7" height="7" rx="2"/><rect x="4" y="13" width="7" height="7" rx="2"/><rect x="13" y="13" width="7" height="7" rx="2"/>',
  screen: '<rect x="3.5" y="5" width="17" height="11" rx="2.4"/><path d="M9 20h6M12 16v4"/>',
  camera: '<path d="M4 8.5h2.6l1.3-2h8.2l1.3 2H20a1 1 0 0 1 1 1v8.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9.5a1 1 0 0 1 1-1Z"/><circle cx="12" cy="13.4" r="3"/>',
  mic: '<rect x="9" y="3" width="6" height="10.5" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
  battery: '<rect x="3" y="8" width="16" height="8" rx="2.4"/><path d="M21 11v2"/><rect x="5.2" y="10" width="8" height="4" rx="1" fill="currentColor" stroke="none"/>',
  warning: '<path d="M12 4.5 21 20H3z"/><path d="M12 9.8v4.6M12 17.4h.01"/>',
  link: '<path d="M10 13.8a4 4 0 0 0 5.6 0l2.4-2.4a4 4 0 0 0-5.6-5.6L11 7.2"/><path d="M14 10.2a4 4 0 0 0-5.6 0L6 12.6a4 4 0 0 0 5.6 5.6L13 16.8"/>',
  logout: '<path d="M15 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v12A1.5 1.5 0 0 0 6 19.5h7.5A1.5 1.5 0 0 0 15 18v-2.5"/><path d="M9.5 12H20M17 9l3 3-3 3"/>',
  refresh: '<path d="M20 12a8 8 0 1 1-2.6-5.9"/><path d="M20 4v4.5h-4.5"/>',
  download: '<path d="M12 4v10M7.5 9.5 12 14l4.5-4.5"/><path d="M5 18.5h14"/>',
  trash: '<path d="M4.5 7h15M9.5 7V4.8h5V7M6.5 7l.9 12.2A1.5 1.5 0 0 0 8.9 20.5h6.2a1.5 1.5 0 0 0 1.5-1.3L17.5 7"/>',
  sliders: '<path d="M4 7.5h9M17 7.5h3M4 16.5h3M11 16.5h9"/><circle cx="15" cy="7.5" r="2.2"/><circle cx="9" cy="16.5" r="2.2"/>',
  moon: '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5Z"/>',
  bolt: '<path d="M13 3 5.5 13.5H11l-1 7.5 8-11H12z"/>',
};

const icon = (name, cls = "") =>
  `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ""}</svg>`;

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (char) => {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char];
  });

function fmtDuration(seconds) {
  const total = Math.max(0, Math.round(seconds || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.round((total % 3600) / 60);
  if (!hours) return `${minutes} min`;
  if (!minutes) return `${hours} hr`;
  return `${hours} hr ${minutes} min`;
}

function fmtClock(seconds) {
  const total = Math.max(0, Math.round(seconds || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours) return `${hours}h ${minutes}m`;
  if (minutes) return `${minutes}m ${secs}s`;
  return `${secs}s`;
}

function fmtTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function fmtWhen(value) {
  if (!value) return "never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "never";
  const diff = Math.round((Date.now() - date.getTime()) / 1000);
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)} hr ago`;
  if (diff < 172800) return `yesterday ${fmtTime(value)}`;
  return date.toLocaleDateString([], { month: "short", day: "numeric" });
}

const weekday = (value) =>
  new Date(`${value}T12:00:00`).toLocaleDateString([], { weekday: "short" });

const initials = (name) =>
  String(name || "?")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0])
    .join("")
    .toUpperCase();

const appSlug = (packageName) => {
  const map = {
    "com.instagram.android": "instagram",
    "com.whatsapp": "whatsapp",
    "com.google.android.youtube": "youtube",
    "com.zhiliaoapp.musically": "tiktok",
    "com.mojang.minecraftpe": "minecraft",
    "com.spotify.music": "spotify",
    "com.android.chrome": "chrome",
  };
  return map[packageName] || "";
};

const appIcon = (app) => {
  const slug = appSlug(app.package_name);
  const label = app.label || app.package_name.split(".").pop();
  if (slug) return `<div class="app-icon app-icon--${slug}">${esc(label.slice(0, 1))}</div>`;
  return `<div class="app-icon">${esc(label.slice(0, 2))}</div>`;
};

/* -------------------------------------------------------------------- api */
async function api(path, { method = "GET", body, token = null } = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const bearer = token === null ? store.token : token;
  if (bearer) headers.Authorization = `Bearer ${bearer}`;

  let response;
  try {
    response = await fetch(`/v1${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("Cannot reach the GuardianX server. Is it running?");
  }

  const text = await response.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = {};
    }
  }
  if (!response.ok) {
    const detail = data.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail) && detail[0]?.msg
          ? detail[0].msg
          : `Request failed (${response.status})`;
    const error = new Error(message);
    error.status = response.status;
    if (response.status === 401 && bearer === store.token) {
      signedOut();
    }
    throw error;
  }
  return data;
}

/* ----------------------------------------------------------------- toast */
let toastTimer;
function toast(message, { error = false } = {}) {
  toastEl.textContent = message;
  toastEl.classList.toggle("is-error", error);
  toastEl.classList.add("is-visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove("is-visible"), 4200);
}

/* ----------------------------------------------------------------- modal */
function openModal(html) {
  modalRoot.innerHTML = `<div class="modal is-open" data-modal><div class="modal__card" role="dialog" aria-modal="true">${html}</div></div>`;
  const backdrop = $("[data-modal]");
  backdrop?.addEventListener("click", (event) => {
    if (event.target === backdrop) closeModal();
  });
}

function closeModal() {
  // Closing the live viewer also ends the session: nothing keeps streaming to nobody.
  if (state.viewer) {
    const sessionId = state.viewer.sessionId;
    state.viewer.stop("closed");
    state.viewer = null;
    api(`/media-sessions/${sessionId}/stop`, { method: "POST" })
      .then(scheduleRefresh)
      .catch(() => {});
  }
  modalRoot.innerHTML = "";
}

/* ------------------------------------------------------------ derive data */
const currentDevice = () => state.devices.find((device) => device.id === state.deviceId) || null;

const currentFamily = () => state.families.find((family) => family.id === state.familyId) || null;

const usageLimitPercent = () => {
  const limit = state.usage?.daily_limit_minutes;
  if (!limit) return 0;
  return Math.min(100, ((state.usage?.total_seconds || 0) / (limit * 60)) * 100);
};

/* --------------------------------------------------------------- session */
async function boot() {
  appEl.innerHTML = `<div class="boot"><div class="boot__mark">GX</div><p>Starting GuardianX…</p></div>`;
  state.meta = await api("/meta", { token: "" }).catch(() => null);
  if (await completeGoogleSignIn()) return;
  if (!store.token) {
    const path = location.pathname.replace(/\/+$/, "");
    if (path !== "/login" && path !== "/register") {
      history.replaceState({}, "", "/login");
    }
    return renderAuth(path === "/register" ? "register" : "login");
  }
  try {
    const me = await api("/auth/me");
    await attachSession(me);
    if (location.pathname === "/" || location.pathname === "/login") {
      history.replaceState({}, "", viewPath("home"));
    }
    render();
  } catch (error) {
    if (error.status === 401) return signedOut();
    console.error("GuardianX boot failed", error);
    appEl.innerHTML = `<div class="boot">
      <div class="boot__mark">GX</div>
      <p>Could not load your family.<br /><span class="tiny muted">${esc(error.message)}</span></p>
      <button class="btn btn--primary" type="button" onclick="location.reload()">Try again</button>
    </div>`;
  }
}

async function attachSession(me) {
  state.user = me.user;
  state.families = me.families || [];
  const preferred = state.families.find((family) => family.id === store.familyId)?.id;
  state.familyId = preferred || state.families[0]?.id || "";
  store.familyId = state.familyId;
  await refreshAll();
}

function signedOut() {
  store.token = "";
  store.deviceId = "";
  state.user = null;
  state.ws?.close();
  state.ws = null;
  clearInterval(state.refreshTimer);
  if (location.pathname !== "/login") history.replaceState({}, "", "/login");
  renderAuth("login");
}

async function refreshAll() {
  if (!state.familyId) {
    state.dashboard = null;
    state.devices = [];
    state.usage = null;
    state.geo = null;
    state.activity = null;
    state.policies = null;
    state.sessions = [];
    state.fenceEvents = [];
    return;
  }

  const dashboard = await api(`/families/${state.familyId}/dashboard`);
  state.dashboard = dashboard;
  state.family = dashboard.family;
  state.devices = dashboard.devices || [];

  if (!state.devices.some((device) => device.id === state.deviceId)) {
    state.deviceId = state.devices[0]?.id || "";
    store.deviceId = state.deviceId;
  }

  const device = currentDevice();
  if (!device) {
    state.usage = null;
    state.geo = null;
    state.activity = null;
    state.policies = null;
    state.sessions = [];
    state.fenceEvents = [];
    return;
  }

  const [usage, activity, geo, policies, sessions, fenceEvents] = await Promise.all([
    api(`/devices/${device.id}/usage`),
    api(`/devices/${device.id}/activity?limit=30`),
    api(`/devices/${device.id}/locations?days=1`),
    api(`/devices/${device.id}/policies`),
    api(`/families/${state.familyId}/media-sessions`).catch(() => ({ sessions: [] })),
    api(`/families/${state.familyId}/geofence-events?limit=20`).catch(() => ({ events: [] })),
  ]);

  state.usage = usage;
  state.activity = activity.activity || [];
  state.geo = geo;
  state.policies = policies.policies || [];
  state.sessions = (sessions.sessions || []).filter((session) => session.device_id === device.id);
  state.fenceEvents = fenceEvents.events || [];
}

function scheduleRefresh() {
  clearTimeout(state.refreshTimer);
  state.refreshTimer = setTimeout(async () => {
    try {
      await refreshAll();
      if (["home", "usage", "alerts", "profile"].includes(store.view)) render();
    } catch {
      /* transient */
    }
  }, 700);
}

function connectSocket() {
  if (!store.token || !state.familyId) return;
  state.ws?.close();
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const url = `${protocol}://${location.host}/v1/ws?token=${encodeURIComponent(
    store.token
  )}&family_id=${encodeURIComponent(state.familyId)}`;
  let socket;
  try {
    socket = new WebSocket(url);
  } catch {
    return;
  }
  state.ws = socket;
  socket.addEventListener("message", (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (!message.type || message.type === "ready") return;
    const labels = {
      location: "Location updated",
      geofence_event: message.type === "geofence_event" ? "Geofence event" : "",
      session: "Session status changed",
      session_request: "New session request",
      policy_ack: "Policy acknowledged by the device",
      device_linked: "A device finished pairing",
      device_revoked: "A device link was revoked",
      command_ack: "Command response from the device",
      consent: "Permission changed on the device",
    };
    const label = labels[message.type];
    if (label) toast(label);
    scheduleRefresh();
  });
  socket.addEventListener("open", () => {
    clearInterval(state.wsPing);
    state.wsPing = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) socket.send("ping");
    }, 25000);
  });
  socket.addEventListener("close", () => {
    clearInterval(state.wsPing);
    state.ws = null;
    if (store.token && state.user) setTimeout(connectSocket, 4000);
  });
}

/* ------------------------------------------------------------------ auth */
/** Which auth page the URL asks for: /login (default) or /register. */
function authModeFromPath() {
  return location.pathname.replace(/\/+$/, "") === "/register" ? "register" : "login";
}

function renderAuth(mode = authModeFromPath()) {
  const resetting = Boolean(state.reset);
  const registrationOpen = state.meta?.registration_open !== false;
  const googleOn = state.meta?.google_login?.enabled === true;
  const isRegister = mode === "register" && registrationOpen;
  const googleLabel = isRegister ? "Sign up with Google" : "Continue with Google";
  const otpOn = state.meta?.email_otp?.enabled === true;
  const method = otpOn && state.authMethod === "otp" ? "otp" : "password";
  document.title = isRegister
    ? "Create your GuardianX account"
    : "Sign in to GuardianX";
  appEl.innerHTML = `
    <div class="auth">
      <div class="auth__hero">
        <div class="auth__mark">${icon("shield", "")}</div>
        <h1 class="auth__title">${isRegister ? "Create your account" : "GuardianX"}</h1>
        <p class="auth__sub">${
          isRegister
            ? "One account owns the family. Every capability you can use stays permission-based, visible and revocable on the device."
            : "Family safety that shows its work — every capability is permission-based, visible and revocable."
        }</p>
      </div>
      <div class="auth__card">
        ${
          googleOn && !resetting
            ? `<button class="btn btn--google btn--block" type="button" data-action="google-signin" data-mode="${
                isRegister ? "register" : "login"
              }">
                 <span class="google-mark" aria-hidden="true">G</span>${googleLabel}
               </button>
               <div class="auth__divider"><span>or ${
                 otpOn ? "use your email" : "use an email and password"
               }</span></div>`
            : ""
        }
        ${
          otpOn
            ? `<div class="auth-methods" role="tablist" aria-label="Sign-in method">
                 <button type="button" role="tab" data-action="auth-method" data-method="password" aria-selected="${
                   method === "password"
                 }">Password</button>
                 <button type="button" role="tab" data-action="auth-method" data-method="otp" aria-selected="${
                   method === "otp"
                 }">Email code</button>
               </div>`
            : ""
        }
        <form class="stack" id="auth-form" data-mode="${isRegister ? "register" : "login"}" ${
          method === "otp" || resetting ? "hidden" : ""
        } novalidate>
          <div class="field" data-register-only ${isRegister ? "" : "hidden"}>
            <label class="field__label" for="auth-name">Your name</label>
            <input class="input" id="auth-name" name="display_name" autocomplete="name" placeholder="Parth Sharma" />
          </div>
          <div class="field">
            <label class="field__label" for="auth-email">Email</label>
            <input class="input" id="auth-email" name="email" type="email" autocomplete="username" required placeholder="you@example.com" />
          </div>
          <div class="field">
            <label class="field__label" for="auth-password">Password</label>
            <input class="input" id="auth-password" name="password" type="password" autocomplete="${
              isRegister ? "new-password" : "current-password"
            }" required minlength="8" placeholder="At least 8 characters" />
          </div>
          <div class="field" data-register-only ${isRegister ? "" : "hidden"}>
            <label class="field__label" for="auth-confirm">Confirm password</label>
            <input class="input" id="auth-confirm" name="confirm" type="password" autocomplete="new-password" placeholder="Type it again" />
          </div>
          <div class="field" data-register-only ${isRegister ? "" : "hidden"}>
            <label class="field__label" for="auth-family">Family name</label>
            <input class="input" id="auth-family" name="family_name" placeholder="Sharma Family" />
          </div>
          <label class="auth-terms" data-register-only ${isRegister ? "" : "hidden"}>
            <input type="checkbox" id="auth-terms" name="terms" />
            <span>I will only enrol devices I own or that I am the legal guardian of, and I will tell the person using each device what GuardianX can see.</span>
          </label>
          <p class="form-error" id="auth-error" role="alert" hidden></p>
          <button class="btn btn--primary btn--block" type="submit" id="auth-submit">${
            isRegister ? "Create account" : "Sign in"
          }</button>
          ${
            !isRegister && otpOn
              ? `<button class="btn btn--quiet btn--block" type="button" data-action="forgot-password">Forgot your password?</button>`
              : ""
          }
        </form>
        ${otpOn && !resetting ? otpBlock(isRegister, method) : ""}
        ${resetting ? resetBlock() : ""}
        ${
          resetting
            ? ""
            : `<p class="auth__switch">${
                isRegister
                  ? `Already have an account? <button type="button" data-action="auth-mode" data-mode="login">Sign in</button>`
                  : `New to GuardianX? <button type="button" data-action="auth-mode" data-mode="register" ${
                      registrationOpen ? "" : "disabled"
                    }>Create an account</button>`
              }</p>`
        }
      </div>
      <p class="auth__foot">Open source · Self-hostable · Independent design, not affiliated with any commercial parental-control product.<br /><a href="/api/docs" target="_blank" rel="noreferrer">API documentation</a></p>
    </div>`;
}

/** The email-code half of the sign-in card: address first, then the 6 digits. */
function otpBlock(isRegister, method) {
  const mode = isRegister ? "register" : "login";
  const terms = isRegister
    ? `<label class="auth-terms">
         <input type="checkbox" id="otp-terms" name="terms" />
         <span>I will only enrol devices I own or that I am the legal guardian of, and I will tell the person using each device what GuardianX can see.</span>
       </label>`
    : "";
  const body = state.otpSent
    ? `<div class="field">
         <span class="field__label">Code sent to</span>
         <div class="otp-target">${esc(state.otpEmail)}</div>
       </div>
       ${
         state.otpDevCode
           ? `<p class="otp-dev">Local development: no email was sent. The code is <strong>${esc(
               state.otpDevCode,
             )}</strong>.</p>`
           : ""
       }
       <div class="field">
         <label class="field__label" for="otp-code">6-digit code</label>
         <input class="input input--code" id="otp-code" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="123456" />
       </div>
       <p class="form-error" id="otp-error" role="alert" hidden></p>
       <button class="btn btn--primary btn--block" type="submit" id="otp-submit">Verify and ${
         isRegister ? "create account" : "sign in"
       }</button>
       <div class="otp-links">
         <button class="btn btn--ghost btn--sm" type="button" data-action="otp-resend">Send a new code</button>
         <button class="btn btn--ghost btn--sm" type="button" data-action="otp-reset">Use a different email</button>
       </div>`
    : `<div class="field">
         <label class="field__label" for="otp-email">Email</label>
         <input class="input" id="otp-email" name="email" type="email" autocomplete="email" required placeholder="you@gmail.com" />
       </div>
       ${terms}
       <p class="form-error" id="otp-error" role="alert" hidden></p>
       <button class="btn btn--primary btn--block" type="submit" id="otp-submit">Email me a code</button>`;
  return `<form class="stack" id="otp-form" data-mode="${mode}" ${
    method === "otp" ? "" : "hidden"
  } novalidate>${body}</form>`;
}

/**
 * Password reset: ask for an emailed code, then set a new password with it. The code
 * only works for a reset, so a sign-in code cannot be reused here (or the reverse).
 */
function resetBlock() {
  const reset = state.reset;
  const sent = reset.stage === "code";
  const emailField = sent
    ? `<div class="field">
         <span class="field__label">Code sent to</span>
         <div class="otp-target">${esc(reset.email)}</div>
       </div>`
    : `<div class="field">
         <label class="field__label" for="reset-email">Email</label>
         <input class="input" id="reset-email" name="email" type="email" autocomplete="email" value="${esc(
           reset.email || ""
         )}" placeholder="you@example.com" />
       </div>`;
  return `<div class="auth__divider"><span>Reset your password</span></div>
    <form class="stack" id="reset-form" novalidate>
      ${emailField}
      ${
        sent && reset.devCode
          ? `<p class="otp-dev">Local development: no email was sent. The code is <strong>${esc(
              reset.devCode,
            )}</strong>.</p>`
          : ""
      }
      ${
        sent
          ? `<div class="field">
               <label class="field__label" for="reset-code">6-digit code</label>
               <input class="input input--code" id="reset-code" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="123456" />
             </div>
             <div class="field">
               <label class="field__label" for="reset-password">New password</label>
               <input class="input" id="reset-password" name="password" type="password" autocomplete="new-password" minlength="8" placeholder="At least 8 characters" />
             </div>`
          : ""
      }
      <p class="form-error" id="reset-error" role="alert" hidden></p>
      <button class="btn btn--primary btn--block" type="submit" id="reset-submit">${
        sent ? "Set new password" : "Email me a reset code"
      }</button>
      <div class="otp-links">
        <button class="btn btn--ghost btn--sm" type="button" data-action="reset-cancel">Back to sign in</button>
      </div>
    </form>`;
}

/** Each mode is its own URL, so the pages can be linked, reloaded and bookmarked. */
function setAuthMode(mode) {
  state.otpSent = false;
  state.otpEmail = "";
  state.otpDevCode = "";
  state.reset = null;
  const href = mode === "register" ? "/register" : "/login";
  if (location.pathname !== href) history.pushState({}, "", href);
  renderAuth(mode);
}

/** One place that finishes any sign-in (password, email code, Google). */
async function finishSignIn(result, message) {
  store.token = result.token;
  state.deviceMenuOpen = false;
  state.otpSent = false;
  state.otpEmail = "";
  state.otpDevCode = "";
  state.reset = null;
  await attachSession({ user: result.user, families: result.families });
  connectSocket();
  history.replaceState({}, "", viewPath("home"));
  render();
  if (message) toast(message);
}

/**
 * The server redirects Google back to `/login#google=<one-time code>`: the fragment is
 * never sent to a server or a referrer, and the code is traded for a token in a POST.
 */
async function completeGoogleSignIn() {
  const hash = location.hash.replace(/^#/, "");
  if (!hash.startsWith("google")) return false;
  const params = new URLSearchParams(hash);
  const code = params.get("google");
  const failure = params.get("google_error");
  history.replaceState({}, "", "/login");
  if (failure) {
    renderAuth("login");
    const errorEl = $("#auth-error");
    if (errorEl) {
      errorEl.textContent = failure;
      errorEl.hidden = false;
    }
    return true;
  }
  if (!code) return false;
  try {
    const result = await api("/auth/google/exchange", {
      method: "POST",
      body: { code },
      token: "",
    });
    await finishSignIn(result, `Signed in as ${result.user.email}`);
  } catch (error) {
    renderAuth("login");
    const errorEl = $("#auth-error");
    if (errorEl) {
      errorEl.textContent = error.message;
      errorEl.hidden = false;
    }
  }
  return true;
}

async function submitAuth(form) {
  const mode = form.dataset.mode || "login";
  const email = $("#auth-email").value.trim();
  const password = $("#auth-password").value;
  const errorEl = $("#auth-error");
  const submit = $("#auth-submit");
  errorEl.hidden = true;

  const fail = (message) => {
    errorEl.textContent = message;
    errorEl.hidden = false;
    submit.disabled = false;
    submit.textContent = mode === "register" ? "Create account" : "Sign in";
  };

  if (!email) return fail("Enter your email address.");
  if (password.length < 8) return fail("Passwords need at least 8 characters.");
  if (mode === "register") {
    if ($("#auth-confirm").value !== password) return fail("The two passwords do not match.");
    if (!$("#auth-terms").checked)
      return fail("Please confirm you will only enrol devices you are responsible for.");
  }

  submit.disabled = true;
  submit.textContent = "Please wait…";

  try {
    const body =
      mode === "register"
        ? {
            email,
            password,
            display_name: $("#auth-name").value.trim(),
            family_name: $("#auth-family").value.trim() || "My family",
          }
        : { email, password };
    const result = await api(`/auth/${mode}`, { method: "POST", body, token: "" });
    await finishSignIn(
      result,
      !state.devices.length ? "Account ready. Pair a phone to start collecting reports." : "",
    );
  } catch (error) {
    errorEl.textContent = error.message;
    errorEl.hidden = false;
    submit.disabled = false;
    submit.textContent = mode === "register" ? "Create account" : "Sign in";
  }
}

/** Step 1 asks for a code, step 2 verifies it. A new address becomes a new account. */
async function submitOtp(form) {
  const mode = form.dataset.mode === "register" ? "register" : "login";
  const errorEl = $("#otp-error");
  const submit = $("#otp-submit");
  const label = () =>
    state.otpSent ? `Verify and ${mode === "register" ? "create account" : "sign in"}` : "Email me a code";
  const fail = (message) => {
    errorEl.textContent = message;
    errorEl.hidden = false;
    submit.disabled = false;
    submit.textContent = label();
  };
  errorEl.hidden = true;

  if (!state.otpSent) {
    const email = ($("#otp-email")?.value || "").trim();
    if (!email) return fail("Enter the email address that should receive the code.");
    if (mode === "register" && !$("#otp-terms")?.checked) {
      return fail("Please confirm you will only enrol devices you are responsible for.");
    }
    submit.disabled = true;
    submit.textContent = "Sending…";
    try {
      const sent = await api("/auth/otp/request", {
        method: "POST",
        body: { email, purpose: mode },
        token: "",
      });
      state.otpEmail = sent.email || email;
      state.otpDevCode = sent.dev_code || "";
      state.otpMode = mode;
      state.otpSent = true;
      renderAuth(authModeFromPath());
      const field = $("#otp-code");
      if (field) field.focus();
      toast(
        `Code sent to ${state.otpEmail}. It works once and expires in ${Math.round(
          (sent.expires_in || 600) / 60,
        )} minutes.`,
      );
    } catch (error) {
      fail(error.message);
    }
    return;
  }

  const code = ($("#otp-code")?.value || "").trim();
  if (!/^\d{6}$/.test(code)) return fail("Enter the 6-digit code from the email.");
  submit.disabled = true;
  submit.textContent = "Verifying…";
  try {
    const result = await api("/auth/otp/verify", {
      method: "POST",
      body: { email: state.otpEmail, code },
      token: "",
    });
    await finishSignIn(result, "Signed in — your email address is verified");
  } catch (error) {
    fail(error.message);
    const field = $("#otp-code");
    if (field) {
      field.value = "";
      field.focus();
    }
  }
}

async function resendOtp() {
  if (!state.otpEmail) return;
  try {
    const sent = await api("/auth/otp/request", {
      method: "POST",
      body: { email: state.otpEmail, purpose: state.otpMode || "login" },
      token: "",
    });
    state.otpDevCode = sent.dev_code || "";
    renderAuth(authModeFromPath());
    toast(`New code sent to ${state.otpEmail}`);
  } catch (error) {
    toast(error.message, { error: true });
  }
}

/* ----------------------------------------------------------------- shell */
function renderNav() {
  const view = store.view;
  const items = [
    ["home", "home", "Dashboard"],
    ["usage", "clock", "Screen time"],
    ["alerts", "bell", "Alerts"],
    ["profile", "user", "Profile"],
  ];
  return `<nav class="nav" aria-label="Main">${items
    .map(
      ([key, name, label]) => `
      <a class="nav__item" href="${viewPath(key)}" data-action="switch-view" data-view="${key}" ${
        view === key ? 'aria-current="page"' : ""
      }>${icon(name)}<span>${label}</span></a>`
    )
    .join("")}</nav>`;
}

function topbar() {
  const device = currentDevice();
  const family = currentFamily();
  const title = {
    home: `Hi, ${(state.user?.display_name || "there").split(" ")[0]}`,
    usage: "Screen Time",
    alerts: "Notifications",
    profile: "Profile",
  }[store.view];
  const sub = {
    home: family ? esc(family.name) : "Family dashboard",
    usage: device ? esc(device.label) : "No device paired",
    alerts: device ? `${state.fenceEvents.length} place alerts · ${state.sessions.length} sessions` : "Place alerts and audit",
    profile: state.user?.email || "",
  }[store.view];

  return `<header class="topbar topbar--plain">
    ${
      store.view === "profile"
        ? `<div class="avatar">${esc(initials(state.user?.display_name))}</div>`
        : `<div class="avatar">${esc(initials(state.user?.display_name))}</div>`
    }
    <div class="topbar__titles">
      <h1 class="topbar__title">${esc(title)}</h1>
      <p class="topbar__sub">${sub}</p>
    </div>
    <div class="topbar__spacer"></div>
    <a class="role-chip" href="${viewPath("companion")}" data-action="switch-view" data-view="companion">${icon("screen")} Companion</a>
  </header>`;
}

function render() {
  if (!state.user) return renderAuth();
  const body = $("#screen-body");
  const scrollTop = body?.scrollTop || 0;
  const view = store.view;
  document.title = `${
    { home: "Dashboard", usage: "Screen time", alerts: "Alerts", profile: "Profile", companion: "Companion" }[
      view
    ]
  } · GuardianX`;

  if (view === "companion" && store.deviceToken && !state.companion && !state.companionLoading) {
    state.companionLoading = true;
    loadCompanion()
      .catch((error) => toast(error.message, { error: true }))
      .finally(() => {
        state.companionLoading = false;
        render();
      });
  }

  if (state.map) {
    state.map.destroy();
    state.map = null;
  }
  const renderers = {
    home: homeView,
    usage: usageView,
    alerts: alertsView,
    profile: profileView,
    companion: renderCompanionView,
  };
  const markup = view === "companion" ? renderCompanionView() : (renderers[view] || homeView)();

  appEl.innerHTML =
    view === "companion"
      ? `<div class="screen"><div class="screen__body" id="screen-body">${markup}</div></div>${renderNav()}`
      : `${topbar()}<div class="screen"><div class="screen__body" id="screen-body">${markup}</div></div>${renderNav()}`;

  const newBody = $("#screen-body");
  if (newBody) newBody.scrollTop = scrollTop;

  if (view === "home") mountMap();
  if (view === "companion" && state.media?.stream) attachPreview(state.media.stream);
  if (view === "companion") {
    startCompanionPolling();
  } else {
    stopCompanionPolling();
  }
  if (view === "profile") {
    /* nothing extra */
  }
}

/* ------------------------------------------------------------- home view */
function devicePill() {
  const device = currentDevice();
  if (!device) {
    return `<a class="device-pill" href="${viewPath("profile")}" data-action="switch-view" data-view="profile">
      <div class="icon-bubble">${icon("plus")}</div>
      <div class="device-pill__body">
        <div class="device-pill__name">Pair a phone</div>
        <div class="device-pill__meta">No device is linked yet</div>
      </div>
      ${icon("chevron")}
    </a>`;
  }
  const menu = state.deviceMenuOpen
    ? `<div class="device-menu" role="menu">${state.devices
        .map(
          (item) => `<button class="device-menu__item" role="menuitem" data-action="select-device" data-id="${
            item.id
          }" aria-current="${item.id === device.id}">
            <span class="dot ${item.online ? "dot--online" : "dot--offline"}"></span>
            <span>${esc(item.label)}</span>
          </button>`
        )
        .join("")}</div>`
    : "";

  return `<div style="position:relative">
    <button class="device-pill" data-action="toggle-device-menu" aria-expanded="${state.deviceMenuOpen}">
      <div class="avatar">${esc(initials(device.label))}</div>
      <div class="device-pill__body">
        <div class="device-pill__name">${esc(device.label)} ${icon("chevron")}</div>
        <div class="device-pill__meta">
          <span class="dot ${device.online ? "dot--online" : "dot--offline"}"></span>
          ${device.online ? "Active" : `Last seen ${esc(fmtWhen(device.last_seen_at))}`}
          ${
            device.battery_pct != null
              ? `<span class="battery">${icon("battery")}${device.battery_pct}%</span>`
              : ""
          }
        </div>
      </div>
    </button>
    ${menu}
  </div>`;
}

function mapCard() {
  const device = currentDevice();
  if (!device) {
    return `<div class="empty">Pair a phone to see its live location, route history and place alerts.</div>`;
  }
  return `<div class="map" id="map" aria-label="Live location map"></div>`;
}

function locationCard() {
  const device = currentDevice();
  const geo = state.geo;
  if (!device || !geo) return "";
  const inside = (geo.geofences || []).find((fence) => fence.state === "INSIDE");
  const latest = geo.points?.[geo.points.length - 1];
  const title = inside ? inside.name : latest ? "Last known location" : "Waiting for a location";
  return `<div class="map__loc-card">
    <div class="icon-bubble">${icon("pin")}</div>
    <div class="device-pill__body">
      <div class="device-pill__name">${esc(title)}</div>
      <div class="device-pill__meta">${
        latest
          ? `Current location · ${esc(fmtWhen(latest.captured_at))}${
              latest.quality !== "good" ? ` · ${esc(latest.quality.replace("_", " "))}` : ""
            }`
          : "No points received yet"
      }</div>
    </div>
    <button class="btn btn--sm btn--ghost" data-action="center-map">Location</button>
  </div>`;
}

function homeView() {
  const device = currentDevice();
  const usage = state.usage;
  const limitMinutes = usage?.daily_limit_minutes || 195;
  const usedSeconds = usage?.total_seconds || 0;
  const percent = usageLimitPercent();
  const limitsEnabled = (usage?.app_limits || []).filter((limit) => limit.enabled).length;
  const places = state.geo?.geofences?.length || 0;
  const consent = device?.consent_health || { granted: 0, total: 8 };
  const activity = (state.activity || []).slice(0, 4);

  return `
    ${devicePill()}
    <div class="stack" style="margin-top:14px">
      ${liveSessionCard()}
      ${mapCard()}
      <div class="card card--navy">
        <div class="row row--between">
          <p class="card__hint">Today's time limit</p>
          <span class="chip" style="background:rgba(255,255,255,.16);color:#fff">${esc(
            fmtDuration(limitMinutes * 60)
          )}</span>
        </div>
        <div class="big-time">
          <span class="big-time__value">${esc(fmtDuration(usedSeconds))}</span>
          <span class="big-time__unit">used today</span>
        </div>
        <div class="limit-bar"><div class="limit-bar__fill" style="width:${percent.toFixed(1)}%"></div></div>
        <p class="card__hint">${
          device
            ? `${Math.round(percent)}% of the daily budget · reported by the Companion`
            : "Pair a phone to start receiving reports"
        }</p>
        <div class="quick-actions">
          <button class="quick-action" data-action="quick-command" data-command="lock_reminder" ${
            device ? "" : "disabled"
          }>${icon("lock")}<span>Lock phone</span></button>
          <button class="quick-action" data-action="quick-command" data-command="pause_sharing" ${
            device ? "" : "disabled"
          }>${icon("pause")}<span>Pause</span></button>
          <button class="quick-action" data-action="quick-command" data-command="add_time" ${
            device ? "" : "disabled"
          }>${icon("plus")}<span>Add time</span></button>
        </div>
      </div>

      <div class="tiles">
        <button class="tile tile--pink" data-action="switch-view" data-view="usage">
          <span class="tile__count">${limitsEnabled}</span>
          <span class="tile__icon">${icon("sliders")}</span>
          <span class="tile__label">App Limits</span>
          <span class="tile__meta">${limitsEnabled ? `${limitsEnabled} app${limitsEnabled === 1 ? "" : "s"} limited` : "Set a daily cap"}</span>
        </button>
        <button class="tile tile--peach" data-action="switch-view" data-view="alerts">
          <span class="tile__count">${places}</span>
          <span class="tile__icon">${icon("pin")}</span>
          <span class="tile__label">Geofences</span>
          <span class="tile__meta">${places} place${places === 1 ? "" : "s"} saved</span>
        </button>
        <button class="tile tile--lav" data-action="device-health">
          <span class="tile__count">${device?.battery_pct != null ? `${device.battery_pct}%` : "—"}</span>
          <span class="tile__icon">${icon("battery")}</span>
          <span class="tile__label">Device Protection</span>
          <span class="tile__meta">${device?.connectivity ? esc(device.connectivity) : "No signal yet"}</span>
        </button>
        <button class="tile tile--mint" data-action="switch-view" data-view="profile">
          <span class="tile__count">${consent.granted}/${consent.total}</span>
          <span class="tile__icon">${icon("shield")}</span>
          <span class="tile__label">Permissions</span>
          <span class="tile__meta">${consent.granted} of ${consent.total} categories shared</span>
        </button>
      </div>

      <div class="section-title">
        <h2>Recent activity</h2>
        <button data-action="switch-view" data-view="alerts">All activity</button>
      </div>
      <div class="card card--tight">
        ${
          activity.length
            ? `<div class="activity">${activity.map(activityRow).join("")}</div>`
            : `<p class="empty">Nothing yet. Activity appears as the Companion reports in.</p>`
        }
      </div>
    </div>`;
}

function activityRow(item) {
  const config = {
    geofence: ["pin", "mint"],
    notification: ["bell", "lav"],
    session: ["screen", "pink"],
    command: ["shield", ""],
  }[item.kind] || ["bolt", ""];
  return `<div class="activity__item">
    <div class="activity__icon ${config[1] ? `activity__icon--${config[1]}` : ""}">${icon(config[0])}</div>
    <div class="activity__body">
      <div class="activity__title">${esc(item.title)}</div>
      <div class="activity__meta">${esc(item.detail || "")}</div>
    </div>
    <span class="activity__time">${esc(fmtWhen(item.at))}</span>
  </div>`;
}

function mountMap() {
  const host = $("#map");
  if (!host) return;
  const geo = state.geo || { points: [], segments: [], geofences: [] };
  const points = [...(geo.points || [])].sort((a, b) =>
    String(a.captured_at).localeCompare(String(b.captured_at))
  );
  const map = new TileMap(host, {
    tileUrl: state.meta?.tile_url,
    attribution: state.meta?.tile_attribution,
    lat: points[points.length - 1]?.lat,
    lon: points[points.length - 1]?.lon,
  });
  map.setData({ points, segments: geo.segments || [], fences: geo.geofences || [] });
  map.fit(points, geo.geofences || []);
  map.render();
  host.insertAdjacentHTML("beforeend", locationCard());
  state.map = map;
}

/* ------------------------------------------------------------ usage view */
function usageView() {
  const device = currentDevice();
  if (!device || !state.usage) {
    return `<div class="empty">Pair a phone to see screen-time reports. Usage is only collected after the Companion user grants Usage Access.</div>`;
  }
  const usage = state.usage;
  const limitMinutes = usage.daily_limit_minutes || 0;
  const percent = usageLimitPercent();
  const trend = usage.trend || [];
  const maxSeconds = Math.max(limitMinutes * 60, ...trend.map((day) => day.seconds), 1);
  const limits = new Map((usage.app_limits || []).map((limit) => [limit.package_name, limit]));
  const apps = usage.apps || [];

  const bars = trend
    .map((day, index) => {
      const height = Math.max(3, (day.seconds / maxSeconds) * 100);
      const today = index === trend.length - 1;
      return `<div class="chart__bar" title="${day.date}: ${fmtDuration(day.seconds)}">
        <div class="chart__fill ${today ? "chart__fill--today" : ""}" style="height:${height}%"></div>
        <span class="chart__label">${esc(weekday(day.date))}</span>
      </div>`;
    })
    .join("");

  const targetLine = limitMinutes
    ? `<div class="chart__target" style="bottom:${Math.min(
        100,
        ((limitMinutes * 60) / maxSeconds) * 78
      )}%"><span>Limit ${limitMinutes}m</span></div>`
    : "";

  return `
    <div class="card">
      <div class="row row--between">
        <div>
          <p class="card__hint">Today</p>
          <div class="big-time big-time--dark">
            <span class="big-time__value">${esc(fmtDuration(usage.total_seconds))}</span>
            <span class="big-time__unit">/ day</span>
          </div>
        </div>
        <span class="chip ${percent >= 100 ? "chip--danger" : percent > 70 ? "chip--warn" : "chip--ok"}">
          ${percent >= 100 ? "Over limit" : `${Math.round(percent)}% of budget`}
        </span>
      </div>
      <div class="limit-bar" style="background:rgba(22,48,143,.08)">
        <div class="limit-bar__fill" style="width:${percent.toFixed(1)}%"></div>
      </div>
      <p class="card__hint">${esc(device.label)} · ${esc(usage.timezone)} · source: ${esc(
        usage.source.replace("_", " ")
      )}</p>
    </div>

    <div class="card" style="margin-top:14px">
      <div class="card__head">
        <h2 class="card__title">Last 7 days</h2>
        <div class="segmented"><button aria-pressed="true">Daily</button><button aria-pressed="false" disabled>Weekly</button></div>
      </div>
      <div class="chart">
        <div class="chart__grid"></div>
        ${bars}
        ${targetLine}
      </div>
      <div class="legend">
        ${(usage.categories || [])
          .slice(0, 4)
          .map(
            (category, index) =>
              `<span class="legend__item"><span class="swatch ${
                ["swatch--navy", "swatch--pink", "swatch--amber", "swatch--mint"][index]
              }"></span>${esc(category.name)} · ${esc(fmtDuration(category.seconds))}</span>`
          )
          .join("")}
      </div>
    </div>

    <div class="section-title"><h2>App usage & blocker</h2><span class="tiny muted">${
      apps.length
    } apps reported</span></div>
    <div class="card card--tight">
      ${
        apps.length
          ? `<div class="app-list">${apps
              .map((app) => {
                const limit = limits.get(app.package_name);
                return `<div class="app-row">
                  ${appIcon(app)}
                  <div class="app-row__body">
                    <div class="app-row__name">${esc(app.label)}</div>
                    <div class="app-row__meta">
                      <span>${esc(fmtClock(app.seconds))}</span>
                      <span>·</span>
                      <span>${esc(app.category)}</span>
                      ${
                        limit && limit.enabled
                          ? `<span class="chip chip--warn">${limit.minutes}m limit</span>`
                          : ""
                      }
                    </div>
                  </div>
                  <div class="app-row__actions">
                    <button class="btn btn--xs btn--ghost" data-action="edit-limit" data-package="${esc(
                      app.package_name
                    )}">Set limit</button>
                    <button class="switch" role="switch" aria-checked="${
                      limit?.enabled ? "true" : "false"
                    }" aria-label="Limit ${esc(app.label)}" data-action="toggle-limit" data-package="${esc(
                      app.package_name
                    )}"></button>
                  </div>
                </div>`;
              })
              .join("")}</div>`
          : `<p class="empty">No usage events yet. The Companion uploads foreground/background events after Usage Access is enabled.</p>`
      }
    </div>

    <div class="banner banner--info" style="margin-top:14px">
      ${icon("warning")}
      <span><strong>How blocking works.</strong> A normal Android app cannot force-stop another app. GuardianX shows a policy decision and a reminder on the device; hard blocking needs a device-owner managed phone. Every decision here is labelled a recommendation.</span>
    </div>`;
}

/* ----------------------------------------------------------- alerts view */
/**
 * The visible-session card. "Watch live" appears once the phone has approved; the
 * request form appears when nothing is running. The dashboard and the Alerts page both
 * use it, so a parent never has to hunt for the camera.
 */
function liveSessionCard() {
  const running = (state.sessions || []).find((session) =>
    ["WAITING_FOR_DEVICE", "ACTIVE"].includes(session.status),
  );
  if (!running) {
    return `<div class="card">
      <div class="card__head">
        <div>
          <h2 class="card__title">Live sessions</h2>
          <p class="card__hint">Screen, camera and microphone stay off until the phone user approves.</p>
        </div>
        <button class="btn btn--sm btn--primary" data-action="request-session">Request</button>
      </div>
      <p class="empty" style="padding:14px">No session is pending. Requests expire after two minutes and every session is logged.</p>
    </div>`;
  }
  return `<div class="card card--navy">
    <div class="row row--between">
      <p class="card__hint">Visible session</p>
      <span class="chip" style="background:rgba(255,255,255,.16);color:#fff">${esc(
        running.status.replace("_", " ")
      )}</span>
    </div>
    <div class="big-time"><span class="big-time__value" style="font-size:24px">${esc(
      running.type.replace("_", " ")
    )}</span></div>
    <p class="card__hint">${esc(running.purpose || "No purpose given")} · max ${Math.round(
      running.max_duration_s / 60
    )} min</p>
    <div class="btn-row" style="margin-top:14px">
      ${
        running.status === "ACTIVE"
          ? `<button class="btn btn--primary" data-action="watch-session" data-id="${
              running.id
            }">${icon("play")} Watch live</button>
             <button class="btn" data-action="stop-session" data-id="${
               running.id
             }">${icon("stop")} Stop</button>`
          : `<span class="chip" style="background:rgba(255,255,255,.18);color:#fff">Waiting for device approval</span>`
      }
    </div>
  </div>`;
}

function alertsView() {
  const device = currentDevice();
  if (!device) {
    return `<div class="empty">Pair a phone to receive place alerts, notification metadata and session requests.</div>`;
  }
  const fences = state.geo?.geofences || [];
  const events = state.fenceEvents || [];
  const notifications = (state.activity || []).filter((item) => item.kind === "notification").slice(0, 6);

  return `
    <div class="stack">
      ${liveSessionCard()}

      <div class="card">
        <div class="card__head">
          <div>
            <h2 class="card__title">Places</h2>
            <p class="card__hint">Hysteresis ${state.meta?.geofence?.hysteresis_m ?? 50} m · dwell ${
              state.meta?.geofence?.dwell_seconds ?? 90
            } s</p>
          </div>
          <button class="btn btn--sm btn--ghost" data-action="add-geofence">Add</button>
        </div>
        ${
          fences.length
            ? `<div class="list">${fences
                .map(
                  (fence) => `<div class="list-row">
                    <div class="icon-bubble">${icon("pin")}</div>
                    <div class="list-row__body">
                      <div class="list-row__title">${esc(fence.name)}</div>
                      <div class="list-row__meta">${Math.round(fence.radius_m)} m radius · ${
                        fence.state === "INSIDE"
                          ? "device inside"
                          : fence.state === "OUTSIDE"
                            ? "device outside"
                            : "not confirmed yet"
                      }</div>
                    </div>
                    <span class="chip ${
                      fence.state === "INSIDE" ? "chip--ok" : "chip--muted"
                    }">${esc(fence.state)}</span>
                    <button class="switch" role="switch" aria-checked="true" aria-label="Enable ${esc(
                      fence.name
                    )}" data-action="toggle-geofence" data-id="${fence.id}"></button>
                  </div>`
                )
                .join("")}</div>`
            : `<p class="empty">No places yet. Add the school or home to get arrival alerts.</p>`
        }
      </div>

      <div class="section-title"><h2>Place alerts</h2><span class="tiny muted">${events.length} recent</span></div>
      <div class="card card--tight">
        ${
          events.length
            ? `<div class="stack" style="gap:8px">${events
                .slice(0, 8)
                .map(
                  (event) => `<div class="alert-row ${
                    event.type === "INSIDE" ? "alert-row--in" : "alert-row--out"
                  }">
                    <div class="icon-bubble">${icon(event.type === "INSIDE" ? "check" : "logout")}</div>
                    <div class="alert-row__body">
                      <div class="alert-row__title">${
                        event.type === "INSIDE" ? "Arrived at" : "Left"
                      } ${esc(event.geofence)}</div>
                      <div class="alert-row__meta">${esc(event.device_label)} · ${esc(
                        fmtWhen(event.occurred_at)
                      )} ${event.distance_m ? `· ${Math.round(event.distance_m)} m from centre` : ""}</div>
                    </div>
                  </div>`
                )
                .join("")}</div>`
            : `<p class="empty">No confirmed transitions yet. A single noisy GPS point will not raise an alert.</p>`
        }
      </div>

      <div class="section-title"><h2>Notification metadata</h2><span class="tiny muted">content redacted</span></div>
      <div class="card card--tight">
        ${
          notifications.length
            ? `<div class="list">${notifications
                .map(
                  (item) => `<div class="list-row">
                    <div class="icon-bubble">${icon("bell")}</div>
                    <div class="list-row__body">
                      <div class="list-row__title">${esc(item.title)}</div>
                      <div class="list-row__meta">${esc(item.detail || "metadata only")} · ${esc(
                        fmtWhen(item.at)
                      )}</div>
                    </div>
                  </div>`
                )
                .join("")}</div>`
            : `<p class="empty">No notification metadata. The Companion must enable Notification Access, and message bodies are never uploaded.</p>`
        }
      </div>

      <button class="btn btn--ghost btn--block" data-action="open-audit">${icon("shield")} Open the family audit log</button>
    </div>`;
}

/* ---------------------------------------------------------- profile view */
function profileView() {
  const device = currentDevice();
  const consents = Object.entries(device?.consents || {});
  const retention = state.meta?.retention || {};

  return `
    <div class="stack">
      <div class="card">
        <div class="row">
          <div class="avatar" style="width:46px;height:46px;font-size:15px">${esc(
            initials(state.user?.display_name)
          )}</div>
          <div class="device-pill__body">
            <div class="device-pill__name">${esc(state.user?.display_name || "")}</div>
            <div class="device-pill__meta">${esc(state.user?.email || "")} · ${esc(
              currentFamily()?.role || "member"
            )}</div>
          </div>
        </div>
        <p class="card__hint" style="margin-top:12px">Family: <strong>${esc(
          currentFamily()?.name || "—"
        )}</strong></p>
      </div>

      <div class="card">
        <div class="card__head">
          <h2 class="card__title">Devices</h2>
          <button class="btn btn--sm btn--ghost" data-action="open-pairing">Pair a device</button>
        </div>
        ${
          state.devices.length
            ? `<div class="list">${state.devices
                .map(
                  (item) => `<div class="list-row">
                    <div class="icon-bubble">${icon("screen")}</div>
                    <div class="list-row__body">
                      <div class="list-row__title">${esc(item.label)} <span class="chip ${
                        item.online ? "chip--ok" : "chip--muted"
                      }">${item.online ? "online" : "offline"}</span></div>
                      <div class="list-row__meta">${esc(item.model || item.platform)} · ${
                        item.os_version ? esc(item.os_version) : "unknown OS"
                      } · seen ${esc(fmtWhen(item.last_seen_at))}</div>
                      <div class="list-row__meta">Battery ${
                        item.battery_pct ?? "—"
                      }% · ${esc(item.connectivity || "no link")} · storage ${
                        item.storage_free_mb ? `${Math.round(item.storage_free_mb / 1024)} GB free` : "—"
                      }</div>
                    </div>
                    <button class="btn btn--xs btn--danger" data-action="revoke-device" data-id="${
                      item.id
                    }">Revoke</button>
                  </div>`
                )
                .join("")}</div>`
            : `<p class="empty">No devices. Pair a phone with a one-time code to begin.</p>`
        }
        <p class="card__hint" style="margin-top:10px">Revoking a link invalidates the device credential immediately.</p>
      </div>

      ${
        device
          ? `<div class="card">
              <div class="card__head">
                <h2 class="card__title">Permissions on ${esc(device.label)}</h2>
                <span class="chip ${device.consent_health.granted ? "chip--ok" : "chip--muted"}">${
                  device.consent_health.granted
                }/${device.consent_health.total}</span>
              </div>
              <div class="list">${consents
                .map(
                  ([category, granted]) => `<div class="list-row">
                    <div class="list-row__body">
                      <div class="list-row__title" style="text-transform:capitalize">${esc(
                        category.replace("_", " ")
                      )}</div>
                      <div class="list-row__meta">${granted ? "Shared with this family" : "Not shared"}</div>
                    </div>
                    <span class="chip ${granted ? "chip--ok" : "chip--muted"}">${
                      granted ? "granted" : "off"
                    }</span>
                  </div>`
                )
                .join("")}</div>
              <p class="card__hint" style="margin-top:10px">Only the phone user can change these switches, from the Companion.</p>
            </div>`
          : ""
      }

      <div class="card">
        <h2 class="card__title">Data &amp; privacy</h2>
        <p class="card__hint" style="margin:8px 0 12px">Location retained ${retention.location_days ?? 14} days · notification metadata ${
          retention.notification_days ?? 7
        } days · audit ${retention.audit_days ?? 180} days. Media is never stored.</p>
        <div class="btn-row">
          <button class="btn btn--sm btn--ghost" data-action="export-data">${icon("download")} Export</button>
          <button class="btn btn--sm btn--danger" data-action="delete-family">${icon("trash")} Delete data</button>
        </div>
      </div>

      <div class="card">
        <h2 class="card__title">Build</h2>
        <p class="card__hint" style="margin-top:8px">GuardianX v${esc(
          state.meta?.version || "1.0.0"
        )} · independent open-source implementation · self-hosted. <a href="/api/docs" target="_blank" rel="noreferrer">API docs</a></p>
        <div class="btn-row" style="margin-top:14px">
          <button class="btn btn--sm btn--ghost" data-action="unlink-companion">${icon("link")} Forget this browser's Companion</button>
          <button class="btn btn--sm" data-action="logout">${icon("logout")} Sign out</button>
        </div>
      </div>
    </div>`;
}

/* --------------------------------------------------------- companion view */
function companionTopbar() {
  return `<header class="topbar topbar--plain">
    <a class="icon-btn" href="${viewPath("home")}" data-action="switch-view" data-view="home" aria-label="Back to parent console">${icon(
      "back"
    )}</a>
    <div class="topbar__titles">
      <h1 class="topbar__title">Companion</h1>
      <p class="topbar__sub">This phone's own view of what is shared</p>
    </div>
    <div class="topbar__spacer"></div>
    <span class="chip chip--ok">device role</span>
  </header>`;
}

function pairingBlock() {
  if (state.enrollment) {
    const device = state.enrollment.requested_device || {};
    return `
      <div class="card">
        <h2 class="card__title">Review this link</h2>
        <p class="card__hint" style="margin-top:8px">A parent wants to add this phone to <strong>${esc(
          state.enrollment.family_name
        )}</strong>.</p>
        <div class="list" style="margin-top:12px">
          <div class="list-row"><div class="icon-bubble">${icon("screen")}</div>
            <div class="list-row__body"><div class="list-row__title">${esc(
              device.model || "This device"
            )}</div><div class="list-row__meta">${esc(device.os_version || "")} · ${esc(
              device.label || ""
            )}</div></div></div>
        </div>
        <div class="banner banner--info" style="margin-top:12px">${icon(
          "shield"
        )}<span>Approving issues a device credential. You can revoke it at any time, and every category is off until you switch it on.</span></div>
        <div class="btn-row" style="margin-top:14px">
          <button class="btn" data-action="companion-reject">Reject</button>
          <button class="btn btn--primary" data-action="companion-approve">Approve &amp; link</button>
        </div>
      </div>`;
  }

  return `
    <div class="card">
      <h2 class="card__title">Link this phone</h2>
      <p class="card__hint" style="margin-top:8px">Ask the parent for a one-time code from Profile → Pair a device. Codes expire after 15 minutes and work once.</p>
      <form class="stack" id="companion-pair-form" style="margin-top:16px">
        <div class="field">
          <label class="field__label" for="pair-code">Pairing code</label>
          <input class="input input--code" id="pair-code" name="code" placeholder="GX-XXXX-XXXX-XXXX" autocomplete="off" required />
        </div>
        <button class="btn btn--primary btn--block" type="submit">Continue</button>
      </form>
      <p class="form-error" id="pair-error" hidden></p>
    </div>
    <div class="banner banner--info" style="margin-top:14px">${icon(
      "warning"
    )}<span>This browser tab is the reference Companion client — the same HTTP protocol the Android Companion app implements.</span></div>`;
}

const CONSENT_COPY = {
  location: ["pin", "Location sharing", "Foreground service with a visible notification while active."],
  usage: ["clock", "App usage", "Foreground/background events from Usage Access; totals only."],
  notifications: ["bell", "Notification metadata", "Package and timestamp only. Message bodies are never uploaded."],
  files: ["grid", "File sharing", "Only files you pick with the system picker."],
  screen: ["screen", "Screen sharing", "Starts only after you approve a request and Android's consent dialog."],
  camera: ["camera", "Camera", "Visible session only; the system permission prompt still applies."],
  microphone: ["mic", "Microphone", "Visible session only; while-in-use rules apply."],
  device_health: ["battery", "Device health", "Battery, storage and connectivity for the status card."],
};

function companionDeviceBlock() {
  const me = state.companion?.me;
  if (!me) {
    return `<div class="card"><p class="empty">This device credential is no longer valid. Ask the parent for a new pairing code.</p>
      <button class="btn btn--ghost btn--block" style="margin-top:12px" data-action="companion-forget">Forget credentials</button></div>`;
  }
  const device = me.device;
  const consents = me.consents || {};
  const sessions = state.companion?.sessions || [];
  const commands = state.companion?.commands || [];
  const pending = sessions.filter((session) => session.status === "WAITING_FOR_DEVICE");
  const active = sessions.find((session) => session.status === "ACTIVE");
  const sharing = consents.location;

  return `
    <div class="device-panel">
      <div class="row">
        <div class="avatar" style="width:42px;height:42px">${esc(initials(device.label))}</div>
        <div class="device-pill__body">
          <div class="device-pill__name">${esc(device.label)}</div>
          <div class="device-pill__meta">${esc(me.family?.name || "")} (${esc(device.label)})</div>
        </div>
        <span class="chip chip--ok">linked</span>
      </div>
      <div class="live-bar ${sharing ? "" : "live-bar--off"}" style="margin-top:14px">
        <span class="dot"></span>
        <span>${sharing ? "Location sharing active · foreground service visible" : "Sharing paused — nothing is being uploaded"}</span>
      </div>
    </div>

    ${
      pending.length
        ? `<div class="stack" style="margin-top:14px">${pending
            .map(
              (session) => `<div class="session-card">
                <div class="session-card__type">Session request</div>
                <h2 class="session-card__title">${esc(session.type.replace("_", " "))}</h2>
                <p class="session-card__purpose">${esc(session.purpose || "No purpose given")} · up to ${Math.round(
                  session.max_duration_s / 60
                )} minutes</p>
                <div class="btn-row" style="margin-top:14px">
                  <button class="btn" data-action="companion-deny-session" data-id="${session.id}">Deny</button>
                  <button class="btn btn--primary" data-action="companion-approve-session" data-id="${session.id}">Allow this session</button>
                </div>
              </div>`
            )
            .join("")}</div>`
        : ""
    }

    ${active ? companionActiveCard(active) : ""}

    <div class="card" style="margin-top:14px">
      <div class="card__head">
        <div>
          <h2 class="card__title">What this phone shares</h2>
          <p class="card__hint">You control every switch. Turning one off stops uploads immediately.</p>
        </div>
      </div>
      ${Object.entries(CONSENT_COPY)
        .map(([category, [name, label, note]]) => {
          const granted = Boolean(consents[category]);
          return `<div class="perm-row">
            <div class="perm-row__icon">${icon(name)}</div>
            <div class="perm-row__body">
              <div class="perm-row__name">${esc(label)}</div>
              <div class="perm-row__meta">${esc(note)}</div>
            </div>
            <button class="switch" role="switch" aria-checked="${granted}" aria-label="${esc(
              label
            )}" data-action="companion-consent" data-category="${category}"></button>
          </div>`;
        })
        .join("")}
    </div>

    <div class="card" style="margin-top:14px">
      <div class="card__head">
        <div>
          <h2 class="card__title">Policies from the family</h2>
          <p class="card__hint">Versioned configs; this phone reports what it applied.</p>
        </div>
      </div>
      <div class="list">
        ${(me.policies || [])
          .map(
            (policy) => `<div class="list-row">
              <div class="icon-bubble">${icon(
                policy.policy_type === "screen_time" ? "clock" : policy.policy_type === "notifications" ? "bell" : policy.policy_type === "location" ? "pin" : "grid"
              )}</div>
              <div class="list-row__body">
                <div class="list-row__title" style="text-transform:capitalize">${esc(
                  policy.policy_type.replace("_", " ")
                )} <span class="chip chip--muted">v${policy.version}</span></div>
                <div class="list-row__meta">${
                  policy.acknowledged_version === policy.version
                    ? `Acknowledged ${esc(fmtWhen(policy.acknowledged_at))}`
                    : "Update not acknowledged yet"
                }</div>
              </div>
              ${
                policy.acknowledged_version === policy.version
                  ? `<span class="chip chip--ok">synced</span>`
                  : `<button class="btn btn--xs btn--ghost" data-action="companion-ack" data-id="${policy.id}" data-version="${policy.version}">Acknowledge</button>`
              }
            </div>`
          )
          .join("")}
      </div>
    </div>

    ${
      commands.length
        ? `<div class="card" style="margin-top:14px">
            <h2 class="card__title">Requests from the parent</h2>
            <p class="card__hint" style="margin-top:6px">Android limits what a normal app can enforce, so report honestly if an action is impossible.</p>
            <div class="list" style="margin-top:10px">
              ${commands
                .map(
                  (command) => `<div class="list-row">
                    <div class="icon-bubble">${icon(
                      command.type === "pause_sharing" ? "pause" : command.type === "add_time" ? "plus" : "lock"
                    )}</div>
                    <div class="list-row__body">
                      <div class="list-row__title" style="text-transform:capitalize">${esc(
                        command.type.replace("_", " ")
                      )}</div>
                      <div class="list-row__meta">${esc(fmtWhen(command.created_at))}${
                        command.payload?.minutes ? ` · ${command.payload.minutes} min` : ""
                      }</div>
                    </div>
                    <button class="btn btn--xs btn--ghost" data-action="companion-command" data-id="${
                      command.id
                    }" data-result="applied">Apply</button>
                    <button class="btn btn--xs btn--quiet" data-action="companion-command" data-id="${
                      command.id
                    }" data-result="unsupported">Can't</button>
                  </div>`
                )
                .join("")}
            </div>
          </div>`
        : ""
    }

    <div class="card" style="margin-top:14px">
      <h2 class="card__title">Device tools</h2>
      <p class="card__hint" style="margin-top:6px">A browser has no location hardware here, so this reference client can emit synthetic points to exercise the pipeline.</p>
      <div class="btn-row" style="margin-top:12px">
        <button class="btn btn--sm ${state.simTimer ? "btn--danger" : "btn--ghost"}" data-action="companion-sim">
          ${state.simTimer ? `${icon("stop")} Stop simulation` : `${icon("play")} Simulate movement`}
        </button>
        <button class="btn btn--sm btn--ghost" data-action="companion-forget">${icon("logout")} Forget credentials</button>
      </div>
    </div>`;
}

function renderCompanionView() {
  return `${companionTopbar()}
    <div class="stack" style="padding-bottom:20px">
      ${store.deviceToken ? companionDeviceBlock() : pairingBlock()}
    </div>`;
}

/* --------------------------------------------------------- data actions */
async function withBusy(button, fn) {
  if (!button) return fn();
  button.disabled = true;
  try {
    return await fn();
  } finally {
    button.disabled = false;
  }
}

async function loadCompanion() {
  if (!store.deviceToken) {
    state.companion = null;
    return;
  }
  try {
    const me = await api("/device/me", { token: store.deviceToken });
    const [sessions, commands] = await Promise.all([
      api("/device/session-requests", { token: store.deviceToken }),
      api("/device/commands", { token: store.deviceToken }).catch(() => ({ commands: [] })),
    ]);
    state.companion = {
      me,
      sessions: sessions.sessions || [],
      commands: commands.commands || [],
    };
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      store.deviceToken = "";
      state.companion = null;
    } else {
      throw error;
    }
  }
}

function startCompanionPolling() {
  stopCompanionPolling();
  if (!store.deviceToken) return;
  state.pollTimer = setInterval(async () => {
    if (store.view !== "companion") return stopCompanionPolling();
    try {
      await loadCompanion();
      if (state.media?.active) return; // never rebuild the DOM under a live <video>
      const body = $("#screen-body");
      const scroll = body?.scrollTop || 0;
      render();
      const nextBody = $("#screen-body");
      if (nextBody) nextBody.scrollTop = scroll;
    } catch {
      /* ignore transient polling errors */
    }
  }, 8000);
}

function stopCompanionPolling() {
  clearInterval(state.pollTimer);
  state.pollTimer = null;
}

async function setConsent(category, granted) {
  await api("/consents", {
    method: "POST",
    body: { category, granted },
    token: store.deviceToken,
  });
  await loadCompanion();
  render();
  toast(`${category.replace("_", " ")} ${granted ? "enabled" : "disabled"} on this device`);
}

async function updateAppLimit(packageName, minutes, enabled) {
  if (!state.policies) return;
  const screenPolicy = state.policies.find((policy) => policy.policy_type === "screen_time");
  if (!screenPolicy) return;
  const config = structuredClone(screenPolicy.config || {});
  config.app_limits = config.app_limits || {};
  config.app_limits[packageName] = {
    enabled,
    daily_minutes: minutes || config.app_limits[packageName]?.daily_minutes || 30,
  };
  await api(`/devices/${state.deviceId}/policies/screen_time`, {
    method: "PUT",
    body: { config },
  });
  await refreshAll();
  render();
}

/* ------------------------------------------------------------- live media */
function attachPreview(stream) {
  const video = document.getElementById("share-preview");
  if (!video || !stream) return;
  if (video.srcObject !== stream) video.srcObject = stream;
  video.play().catch(() => {});
}

function companionActiveCard(active) {
  const sharing = Boolean(state.media?.active);
  const label = (MEDIA_LABELS[active.type] || "screen").toLowerCase();
  const shareLabel = label === "screen" ? "Share screen" : `Share ${label}`;

  return `<div class="session-card" style="margin-top:14px">
    <div class="live-bar" style="background:rgba(255,255,255,.16);color:#fff">
      <span class="dot"></span>
      <span>${esc(MEDIA_LABELS[active.type] || active.type)} session is live</span>
    </div>
    <h2 class="session-card__title" style="margin-top:12px">${
      sharing ? "Sending to your family" : "Visible on this device"
    }</h2>
    <p class="session-card__purpose">Started ${esc(fmtWhen(active.started_at))} · ends automatically after ${Math.round(
      active.max_duration_s / 60
    )} min${sharing ? " · the sharing indicator stays on screen" : ""}</p>
    ${
      sharing
        ? `<video id="share-preview" class="share-preview" autoplay muted playsinline></video>
           <p class="session-card__purpose" id="share-status">${esc(state.mediaStatus || "Live")}</p>`
        : ""
    }
    <div class="btn-row" style="margin-top:14px">
      ${
        sharing
          ? `<button class="btn" data-action="companion-stop-session" data-id="${active.id}">${icon(
              "stop"
            )} Stop sharing</button>`
          : `<button class="btn btn--primary" data-action="companion-share" data-id="${
              active.id
            }">${icon("play")} ${esc(shareLabel)}</button>
             <button class="btn" data-action="companion-stop-session" data-id="${
               active.id
             }">${icon("stop")} End session</button>`
      }
    </div>
    <button class="btn btn--quiet btn--block" style="margin-top:10px" data-action="companion-share-test" data-id="${
      active.id
    }">Diagnostics: send a test pattern (no camera or screen content)</button>
  </div>`;
}

async function companionStartShare(useTestPattern) {
  const session = (state.companion?.sessions || []).find((item) => item.status === "ACTIVE");
  if (!session) {
    toast("There is no active session to share", { error: true });
    return;
  }
  if (!useTestPattern && !window.isSecureContext) {
    toast("Camera, microphone and screen capture require HTTPS (or localhost)", { error: true });
    return;
  }

  state.media?.stop("replaced");
  state.mediaStatus = useTestPattern ? "Preparing test pattern…" : "Requesting capture permission…";

  const media = new MediaSession({
    sessionId: session.id,
    role: "sharer",
    token: store.deviceToken,
    type: session.type,
    testPattern: useTestPattern,
    onState: ({ state: phase, label }) => {
      state.mediaStatus = label;
      const status = document.getElementById("share-status");
      if (status) status.textContent = label;
      if (phase === "ended") {
        state.media = null;
        state.mediaStream = null;
        state.mediaStatus = "";
        if (store.view === "companion") render();
      }
    },
    onStream: (stream) => {
      state.mediaStream = stream;
      attachPreview(stream);
    },
    onError: (error) => toast(error.message, { error: true }),
  });

  state.media = media;
  try {
    await media.start();
    state.mediaStatus = useTestPattern ? "Test pattern live" : "Live on this device";
    render();
    attachPreview(media.stream);
  } catch (error) {
    state.media = null;
    state.mediaStatus = "";
    render();
    const reason =
      error?.name === "NotAllowedError"
        ? "Permission was denied on this device"
        : error?.name === "NotFoundError"
          ? "No camera or microphone was found"
          : error?.name === "NotReadableError"
            ? "The camera or microphone is already in use"
            : error?.message || "Could not start sharing";
    toast(reason, { error: true });
  }
}

async function openLiveView(sessionId) {
  let session = (state.sessions || []).find((item) => item.id === sessionId);
  if (!session) {
    try {
      session = await api(`/media-sessions/${sessionId}`);
    } catch (error) {
      toast(error.message, { error: true });
      return;
    }
  }

  state.viewer?.stop("replaced");
  const label = MEDIA_LABELS[session.type] || session.type;

  openModal(`
    <div class="modal__head">
      <div>
        <h2 class="modal__title">Live from the device</h2>
        <p class="modal__sub">${esc(label)} · approved on the phone · ${Math.round(
          session.max_duration_s / 60
        )} min maximum · started ${esc(fmtWhen(session.started_at))}</p>
      </div>
      <button class="icon-btn icon-btn--ghost" data-action="close-live" aria-label="Close">${icon(
        "close"
      )}</button>
    </div>
    <div class="live-view">
      <div class="live-view__frame">
        <video id="live-video" autoplay playsinline></video>
        <div class="live-view__badge"><span class="dot"></span> Live</div>
        <div class="live-view__status" id="live-status">Connecting…</div>
      </div>
      <p class="live-view__meta">Peer-to-peer WebRTC. The server relays only connection setup and stores no frames. The phone shows a persistent sharing indicator and can stop at any moment.</p>
    </div>
    <div class="modal__foot">
      <button class="btn btn--danger" data-action="stop-session" data-id="${session.id}">${icon(
        "stop"
      )} Stop session</button>
      <button class="btn" data-action="close-live">Close</button>
    </div>`);

  const viewer = new MediaSession({
    sessionId: session.id,
    role: "viewer",
    token: store.token,
    type: session.type,
    onState: ({ state: phase, label: text }) => {
      const status = document.getElementById("live-status");
      if (status) status.textContent = text;
      if (phase === "ended") {
        state.viewer = null;
        const video = document.getElementById("live-video");
        if (video) video.srcObject = null;
        scheduleRefresh();
      }
    },
    onStream: (stream) => {
      const video = document.getElementById("live-video");
      if (!video) return;
      if (video.srcObject !== stream) video.srcObject = stream;
      video.play().catch(() => {});
    },
    onError: (error) => {
      const status = document.getElementById("live-status");
      if (status) status.textContent = error.message;
    },
  });

  state.viewer = viewer;
  try {
    await viewer.start();
  } catch (error) {
    const status = document.getElementById("live-status");
    if (status) status.textContent = `Could not connect: ${error.message}`;
  }
}

/** Step 1 asks for a reset code, step 2 sets the new password and signs in. */
async function submitReset(form) {
  const errorEl = $("#reset-error");
  const submit = $("#reset-submit");
  const sent = state.reset?.stage === "code";
  const fail = (message) => {
    errorEl.textContent = message;
    errorEl.hidden = false;
    submit.disabled = false;
    submit.textContent = sent ? "Set new password" : "Email me a reset code";
  };
  errorEl.hidden = true;
  submit.disabled = true;

  if (!sent) {
    const email = ($("#reset-email")?.value || "").trim();
    if (!email) {
      submit.disabled = false;
      return fail("Enter the email address of your account.");
    }
    submit.textContent = "Sending…";
    try {
      const answer = await api("/auth/password/reset", {
        method: "POST",
        body: { email },
        token: "",
      });
      state.reset = {
        stage: "code",
        email: answer.email || email,
        devCode: answer.dev_code || "",
      };
      renderAuth(authModeFromPath());
      const field = $("#reset-code");
      if (field) field.focus();
      toast(
        answer.email
          ? "Reset code sent. It works once and expires in 10 minutes."
          : "If that address has an account, a reset code is on its way.",
      );
    } catch (error) {
      fail(error.message);
    }
    return;
  }

  const code = ($("#reset-code")?.value || "").trim();
  const password = $("#reset-password").value;
  if (!/^\d{6}$/.test(code)) return fail("Enter the 6-digit code from the email.");
  if (password.length < 8) return fail("Passwords need at least 8 characters.");
  submit.textContent = "Saving…";
  try {
    const result = await api("/auth/password/reset/confirm", {
      method: "POST",
      body: { email: state.reset.email, code, password },
      token: "",
    });
    await finishSignIn(result, "Password updated — you are signed in");
  } catch (error) {
    fail(error.message);
  }
}

/* ------------------------------------------------------------- handlers */
const actions = {
  "switch-view": (element) => {
    const view = element.dataset.view;
    state.deviceMenuOpen = false;
    goToView(view);
  },
  "auth-mode": (element) => setAuthMode(element.dataset.mode),
  "auth-method": (element) => {
    state.authMethod = element.dataset.method === "otp" ? "otp" : "password";
    state.otpSent = false;
    state.otpEmail = "";
    renderAuth(authModeFromPath());
  },
  "otp-reset": () => {
    state.otpSent = false;
    state.otpEmail = "";
    renderAuth(authModeFromPath());
  },
  "otp-resend": () => resendOtp(),
  "google-signin": (element) => {
    const mode = element.dataset.mode === "register" ? "register" : "login";
    location.href = `/v1/auth/google/start?mode=${encodeURIComponent(mode)}`;
  },
  "forgot-password": () => {
    const typed = ($("#auth-email")?.value || "").trim();
    state.reset = { stage: "email", email: typed, devCode: "" };
    renderAuth("login");
  },
  "reset-cancel": () => {
    state.reset = null;
    renderAuth("login");
  },
  "toggle-device-menu": () => {
    state.deviceMenuOpen = !state.deviceMenuOpen;
    render();
  },
  "select-device": async (element) => {
    state.deviceId = element.dataset.id;
    store.deviceId = state.deviceId;
    state.deviceMenuOpen = false;
    await refreshAll();
    render();
  },
  "center-map": () => {
    const latest = state.geo?.points?.[state.geo.points.length - 1];
    if (latest && state.map) state.map.panTo(latest.lat, latest.lon, 16);
  },
  "quick-command": async (element) => {
    const type = element.dataset.command;
    const labels = {
      lock_reminder: "lock reminder",
      pause_sharing: "pause sharing",
      add_time: "15 extra minutes",
    };
    try {
      const result = await api(`/devices/${state.deviceId}/commands`, {
        method: "POST",
        body: { type, minutes: 15 },
      });
      toast(`Sent a ${labels[type]} request to the device`);
      if (type === "pause_sharing") {
        await refreshAll();
        render();
      }
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "device-health": () => {
    const device = currentDevice();
    if (!device) return;
    openModal(`
      <div class="modal__head">
        <div><h2 class="modal__title">${esc(device.label)}</h2>
          <p class="modal__sub">${esc(device.model || "Android device")} · ${esc(
            device.os_version || "unknown OS"
          )} · ${device.online ? "connected now" : `last seen ${esc(fmtWhen(device.last_seen_at))}`}</p></div>
        <button class="icon-btn icon-btn--ghost" data-action="close-modal">${icon("close")}</button>
      </div>
      <div class="modal__body">
        <div class="list">
          <div class="list-row"><div class="list-row__body"><div class="list-row__title">Battery</div>
            <div class="list-row__meta">${device.battery_pct ?? "—"}% ${device.charging ? "· charging" : ""}</div></div></div>
          <div class="list-row"><div class="list-row__body"><div class="list-row__title">Storage</div>
            <div class="list-row__meta">${
              device.storage_free_mb ? `${Math.round(device.storage_free_mb / 1024)} GB free` : "not reported"
            }</div></div></div>
          <div class="list-row"><div class="list-row__body"><div class="list-row__title">Network</div>
            <div class="list-row__meta">${esc(device.connectivity || "not reported")}</div></div></div>
          <div class="list-row"><div class="list-row__body"><div class="list-row__title">App version</div>
            <div class="list-row__meta">${esc(device.app_version || "—")}</div></div></div>
          <div class="list-row"><div class="list-row__body"><div class="list-row__title">Permissions granted</div>
            <div class="list-row__meta">${device.consent_health.granted} of ${device.consent_health.total}</div></div></div>
          ${(device.media_grants || [])
            .map(
              (grant) => `
          <div class="list-row"><div class="list-row__body">
            <div class="list-row__title">${esc(grant.capability)} · standing access</div>
            <div class="list-row__meta">${
              grant.active
                ? grant.until_revoked
                  ? "on until the phone switches it off"
                  : `on until ${esc(fmtWhen(grant.expires_at))}`
                : grant.status === "revoked"
                  ? `revoked${grant.revoked_reason ? ` · ${esc(grant.revoked_reason)}` : ""}`
                  : "not granted — each request asks the phone"
            }</div></div>
            ${grant.active
              ? `<button class="btn btn--xs btn--danger" data-action="revoke-grant" data-device="${device.id}" data-capability="${esc(grant.capability)}">Revoke</button>`
              : ""}
          </div>`,
            )
            .join("")}
        </div>
        <p class="tiny muted">Health values are platform APIs and may be approximate or restricted on newer Android versions.</p>
      </div>
      <div class="modal__foot"><button class="btn" data-action="close-modal">Close</button></div>`);
  },
  "close-modal": () => closeModal(),

  "request-session": () => {
    const device = currentDevice();
    if (!device) return;
    const standing = (device.media_grants || []).filter((grant) => grant.active);
    const standingNote = standing.length
      ? `<p class="tiny">Standing access is on for ${standing
          .map((grant) => esc(grant.capability))
          .join(", ")} — a request for one of those starts immediately instead of waiting for the phone to approve again.</p>`
      : `<p class="tiny muted">The phone has not pre-approved anything, so it will ask the person holding it before this starts.</p>`;
    openModal(`
      <div class="modal__head">
        <div><h2 class="modal__title">Request a visible session</h2>
          <p class="modal__sub">${esc(device.label)} shows this request on screen. Nothing starts without the phone user's approval and Android's own consent dialog.</p></div>
        <button class="icon-btn icon-btn--ghost" data-action="close-modal">${icon("close")}</button>
      </div>
      <form class="modal__body" id="session-form">
        <div class="field"><label class="field__label" for="session-type">Capability</label>
          <select class="input" id="session-type" name="type">
            <option value="screen">Screen sharing</option>
            <option value="camera_rear">Rear camera</option>
            <option value="camera_front">Front camera</option>
            <option value="microphone">Microphone</option>
          </select></div>
        <div class="field"><label class="field__label" for="session-purpose">Why (shown on the device)</label>
          <input class="input" id="session-purpose" name="purpose" maxlength="200" required placeholder="Checking homework" /></div>
        <div class="field"><label class="field__label" for="session-duration">Maximum duration</label>
          <select class="input" id="session-duration" name="duration">
            <option value="2">2 minutes</option><option value="5" selected>5 minutes</option>
            <option value="10">10 minutes</option><option value="20">20 minutes</option>
          </select></div>
        ${standingNote}
        <div class="modal__foot">
          <button type="button" class="btn" data-action="close-modal">Cancel</button>
          <button class="btn btn--primary" type="submit">Send request</button>
        </div>
      </form>`);
  },
  "stop-session": async (element) => {
    if (state.viewer) {
      state.viewer.stop("stopped");
      state.viewer = null;
    }
    try {
      await api(`/media-sessions/${element.dataset.id}/stop`, { method: "POST" });
      modalRoot.innerHTML = "";
      await refreshAll();
      render();
      toast("Session stopped and logged");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "watch-session": (element) => openLiveView(element.dataset.id),
  "revoke-grant": async (element) => {
    try {
      await api(`/devices/${element.dataset.device}/media-grants/${element.dataset.capability}`, {
        method: "DELETE",
      });
      closeModal();
      await refreshAll();
      render();
      toast("Standing access revoked — the phone will be asked again");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "close-live": () => closeModal(),
  "companion-share": () => companionStartShare(false),
  "companion-share-test": () => companionStartShare(true),

  "add-geofence": () => {
    const latest = state.geo?.points?.[state.geo.points.length - 1];
    openModal(`
      <div class="modal__head">
        <div><h2 class="modal__title">Add a place</h2>
          <p class="modal__sub">Alerts need a confirmed transition plus dwell, so boundary jitter will not spam you.</p></div>
        <button class="icon-btn icon-btn--ghost" data-action="close-modal">${icon("close")}</button>
      </div>
      <form class="modal__body" id="geofence-form">
        <div class="field"><label class="field__label" for="fence-name">Name</label>
          <input class="input" id="fence-name" name="name" required maxlength="80" placeholder="School" /></div>
        <div class="field"><label class="field__label" for="fence-radius">Radius (metres)</label>
          <input class="input" id="fence-radius" name="radius" type="number" min="25" max="5000" value="200" /></div>
        <div class="field"><label class="field__label">Centre</label>
          <div class="row">
            <input class="input" name="lat" type="number" step="0.000001" value="${latest ? latest.lat : 52.2297}" aria-label="Latitude" />
            <input class="input" name="lon" type="number" step="0.000001" value="${latest ? latest.lon : 21.0122}" aria-label="Longitude" />
          </div>
          <p class="tiny muted">Pre-filled with the device's latest known position. OpenStreetMap coordinates, WGS84.</p>
        </div>
        <div class="modal__foot">
          <button type="button" class="btn" data-action="close-modal">Cancel</button>
          <button class="btn btn--primary" type="submit">Save place</button>
        </div>
      </form>`);
  },
  "toggle-geofence": async (element) => {
    const fenceId = element.dataset.id;
    const fence = (state.geo?.geofences || []).find((item) => item.id === fenceId);
    if (!fence) return;
    try {
      await api(`/geofences/${fenceId}`, { method: "PATCH", body: { enabled: element.getAttribute("aria-checked") !== "true" } });
      await refreshAll();
      render();
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "open-audit": async () => {
    try {
      const data = await api(`/families/${state.familyId}/audit?limit=60`);
      openModal(`
        <div class="modal__head">
          <div><h2 class="modal__title">Audit log</h2>
            <p class="modal__sub">Who requested, approved, viewed or deleted sensitive information.</p></div>
          <button class="icon-btn icon-btn--ghost" data-action="close-modal">${icon("close")}</button>
        </div>
        <div class="modal__body">
          <div class="audit-list">
            ${(data.events || [])
              .map(
                (event) => `<div class="audit-item">
                  <span class="audit-item__time">${esc(fmtWhen(event.created_at))}</span>
                  <span>${esc(event.action.replace(/\./g, " · "))}${
                    event.device_id ? ` <span class="muted">(${esc(event.device_id.slice(0, 8))})</span>` : ""
                  }</span>
                </div>`
              )
              .join("") || `<p class="empty">No audit events yet.</p>`}
          </div>
        </div>
        <div class="modal__foot"><button class="btn" data-action="close-modal">Close</button></div>`);
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "edit-limit": (element) => {
    const packageName = element.dataset.package;
    const app = (state.usage?.apps || []).find((item) => item.package_name === packageName);
    const limit = (state.usage?.app_limits || []).find((item) => item.package_name === packageName);
    openModal(`
      <div class="modal__head">
        <div><h2 class="modal__title">Daily limit</h2>
          <p class="modal__sub">${esc(app?.label || packageName)} — a recommendation the Companion shows, not a hard block.</p></div>
        <button class="icon-btn icon-btn--ghost" data-action="close-modal">${icon("close")}</button>
      </div>
      <form class="modal__body" id="limit-form" data-package="${esc(packageName)}">
        <div class="field"><label class="field__label" for="limit-minutes">Minutes per day</label>
          <input class="input" id="limit-minutes" name="minutes" type="number" min="5" max="600" value="${
            limit?.minutes || 30
          }" required /></div>
        <div class="banner banner--info">${icon(
          "warning"
        )}<span>Used today: ${esc(fmtClock(app?.seconds || 0))}. A device-owner managed phone can enforce this; an ordinary app cannot force-stop another app.</span></div>
        <div class="modal__foot">
          <button type="button" class="btn" data-action="close-modal">Cancel</button>
          <button class="btn btn--primary" type="submit">Save limit</button>
        </div>
      </form>`);
  },
  "toggle-limit": async (element) => {
    const packageName = element.dataset.package;
    const limit = (state.usage?.app_limits || []).find((item) => item.package_name === packageName);
    const enabled = element.getAttribute("aria-checked") !== "true";
    try {
      await updateAppLimit(packageName, limit?.minutes || 30, enabled);
      toast(`${enabled ? "Limit on" : "Limit off"} for ${limit?.label || packageName}`);
    } catch (error) {
      toast(error.message, { error: true });
    }
  },

  "open-pairing": async () => {
    try {
      const data = await api("/enrollment-tokens", { method: "POST", body: { family_id: state.familyId } });
      openModal(`
        <div class="modal__head">
          <div><h2 class="modal__title">Pair a device</h2>
            <p class="modal__sub">Enter this code in the Companion app. It expires in ${data.ttl_minutes} minutes and can be used once.</p></div>
          <button class="icon-btn icon-btn--ghost" data-action="close-modal">${icon("close")}</button>
        </div>
        <div class="modal__body">
          <div class="card" style="background:var(--surface-2);box-shadow:none">
            <div class="big-time"><span class="big-time__value" style="font-size:22px;letter-spacing:0.06em">${esc(
              data.code
            )}</span></div>
            <p class="card__hint">Expires ${esc(fmtTime(data.expires_at))}</p>
          </div>
          <button class="btn btn--ghost btn--block" data-action="copy-code" data-code="${esc(data.code)}">Copy code</button>
          <p class="tiny muted">The phone must approve the link before any credential is issued. Nothing is collected until it does.</p>
        </div>
        <div class="modal__foot">
          <a class="btn" href="${viewPath("companion")}" data-action="switch-view" data-view="companion">Open Companion</a>
          <button class="btn btn--primary" data-action="close-modal">Done</button>
        </div>`);
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "copy-code": async (element) => {
    const code = element.dataset.code;
    try {
      await navigator.clipboard.writeText(code);
      toast("Pairing code copied");
    } catch {
      toast("Select the code and copy it manually", { error: true });
    }
  },
  "revoke-device": async (element) => {
    const deviceId = element.dataset.id;
    const device = state.devices.find((item) => item.id === deviceId);
    if (!device) return;
    if (!confirm(`Revoke ${device.label}? Its credential stops working immediately and history stays until retention expires.`)) return;
    try {
      await api(`/devices/${deviceId}/link`, { method: "DELETE" });
      await refreshAll();
      render();
      toast("Device link revoked");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "export-data": async () => {
    try {
      const data = await api(`/families/${state.familyId}/export`);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `guardianx-export-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      toast("Export downloaded");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "delete-family": () => {
    openModal(`
      <div class="modal__head">
        <div><h2 class="modal__title">Delete family data</h2>
          <p class="modal__sub">Removes devices, location history, usage, policies and place data for ${esc(
            currentFamily()?.name || "this family"
          )}. This cannot be undone.</p></div>
        <button class="icon-btn icon-btn--ghost" data-action="close-modal">${icon("close")}</button>
      </div>
      <form class="modal__body" id="delete-form">
        <div class="field"><label class="field__label" for="delete-confirm">Type the family name to confirm</label>
          <input class="input" id="delete-confirm" name="confirm" placeholder="${esc(
            currentFamily()?.name || ""
          )}" required /></div>
        <div class="banner banner--danger">${icon("warning")}<span>Export first if you need a copy. Only the family owner can do this.</span></div>
        <div class="modal__foot">
          <button type="button" class="btn" data-action="close-modal">Cancel</button>
          <button class="btn btn--danger" type="submit">Delete data</button>
        </div>
      </form>`);
  },
  logout: async () => {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      /* ignore */
    }
    signedOut();
  },
  "unlink-companion": () => {
    store.deviceToken = "";
    state.companion = null;
    toast("Companion credential cleared from this browser");
    render();
  },

  /* companion */
  "companion-approve": async () => {
    try {
      const result = await api(`/devices/enroll/${state.enrollment.enrollment_id}/decision`, {
        method: "POST",
        body: { decision: "approve" },
        token: "",
      });
      store.deviceToken = result.device_token;
      state.enrollment = null;
      await loadCompanion();
      render();
      toast("This phone is linked. Every category starts switched off.");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-reject": async () => {
    try {
      await api(`/devices/enroll/${state.enrollment.enrollment_id}/decision`, {
        method: "POST",
        body: { decision: "reject" },
        token: "",
      });
      state.enrollment = null;
      render();
      toast("Link request rejected");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-consent": async (element) => {
    const category = element.dataset.category;
    const granted = element.getAttribute("aria-checked") !== "true";
    try {
      await setConsent(category, granted);
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-approve-session": async (element) => {
    try {
      await api(`/media-sessions/${element.dataset.id}/decision`, {
        method: "POST",
        body: { decision: "approve" },
        token: store.deviceToken,
      });
      await loadCompanion();
      render();
      toast("Session running — visible on this device");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-deny-session": async (element) => {
    try {
      await api(`/media-sessions/${element.dataset.id}/decision`, {
        method: "POST",
        body: { decision: "deny", reason: "Declined on the device" },
        token: store.deviceToken,
      });
      await loadCompanion();
      render();
      toast("Session denied");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-stop-session": async (element) => {
    try {
      await api(`/media-sessions/${element.dataset.id}/stop`, {
        method: "POST",
        token: store.deviceToken,
      });
      await loadCompanion();
      render();
      toast("Session stopped");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-ack": async (element) => {
    try {
      await api(`/device/policies/${element.dataset.id}/ack`, {
        method: "POST",
        body: { applied_version: Number(element.dataset.version), status: "applied" },
        token: store.deviceToken,
      });
      await loadCompanion();
      render();
      toast("Policy acknowledged");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-command": async (element) => {
    try {
      await api(`/device/commands/${element.dataset.id}/ack`, {
        method: "POST",
        body: {
          status: element.dataset.result,
          note: element.dataset.result === "applied" ? "Applied by the Companion" : "Not supported by this Android version",
        },
        token: store.deviceToken,
      });
      await loadCompanion();
      render();
      toast("Response sent to the parent");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-forget": () => {
    store.deviceToken = "";
    state.companion = null;
    state.enrollment = null;
    stopCompanionPolling();
    render();
    toast("Credentials forgotten on this browser");
  },
  "companion-sim": () => {
    if (state.simTimer) {
      clearInterval(state.simTimer);
      state.simTimer = null;
      render();
      toast("Simulation stopped");
      return;
    }
    const basePoint = state.geo?.points?.[state.geo.points.length - 1] || { lat: 52.1868, lon: 21.0333 };
    let tick = 0;
    const step = async () => {
      tick += 1;
      try {
        await api("/device/heartbeat", {
          method: "POST",
          token: store.deviceToken,
          body: {
            battery_pct: Math.max(18, 82 - Math.floor(tick / 3)),
            connectivity: "wifi",
            storage_free_mb: 18_400,
            timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
          },
        });
        if (state.companion?.me?.consents?.location) {
          await api("/locations", {
            method: "POST",
            token: store.deviceToken,
            body: {
              points: [
                {
                  latitude: basePoint.lat + Math.sin(tick / 3) * 0.0014,
                  longitude: basePoint.lon + Math.cos(tick / 4) * 0.002,
                  accuracy_m: 9,
                  captured_at: new Date().toISOString(),
                  event_id: crypto.randomUUID(),
                },
              ],
            },
          });
          toast("Location sent to the family");
        }
        await loadCompanion();
        if (store.view === "companion" && !state.media?.active) {
          const body = $("#screen-body");
          const scroll = body?.scrollTop || 0;
          render();
          const next = $("#screen-body");
          if (next) next.scrollTop = scroll;
        } else {
          scheduleRefresh();
        }
      } catch (error) {
        toast(error.message, { error: true });
        clearInterval(state.simTimer);
        state.simTimer = null;
      }
    };
    step();
    state.simTimer = setInterval(step, 7000);
    render();
  },
};

/* --------------------------------------------------------- form handlers */
const submits = {
  "auth-form": (form) => submitAuth(form),
  "otp-form": (form) => submitOtp(form),
  "reset-form": (form) => submitReset(form),
  "session-form": async () => {
    const form = $("#session-form");
    try {
      const created = await api("/media-sessions", {
        method: "POST",
        body: {
          device_id: state.deviceId,
          type: $("#session-type").value,
          purpose: $("#session-purpose").value,
          duration_minutes: Number($("#session-duration").value),
        },
      });
      closeModal();
      await refreshAll();
      render();
      toast(
        created && created.status === "ACTIVE"
          ? "Standing access is on — the live session started immediately"
          : "Session request sent — waiting for the phone to approve",
      );
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "geofence-form": async () => {
    const form = $("#geofence-form");
    const data = new FormData(form);
    try {
      await api("/geofences", {
        method: "POST",
        body: {
          family_id: state.familyId,
          name: String(data.get("name") || "").trim(),
          radius_m: Number(data.get("radius")),
          center_lat: Number(data.get("lat")),
          center_lon: Number(data.get("lon")),
        },
      });
      closeModal();
      await refreshAll();
      render();
      toast("Place saved");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "limit-form": async (form) => {
    const packageName = form.dataset.package;
    const minutes = Number($("#limit-minutes").value);
    try {
      await updateAppLimit(packageName, minutes, true);
      closeModal();
      toast(`Limit set to ${minutes} minutes a day`);
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "delete-form": async () => {
    const value = $("#delete-confirm").value.trim();
    try {
      await api(`/families/${state.familyId}/data?confirm=${encodeURIComponent(value)}`, {
        method: "DELETE",
      });
      closeModal();
      await refreshAll();
      render();
      toast("Family data deleted");
    } catch (error) {
      toast(error.message, { error: true });
    }
  },
  "companion-pair-form": async () => {
    const errorEl = $("#pair-error");
    errorEl.hidden = true;
    try {
      state.enrollment = await api("/devices/enroll", {
        method: "POST",
        token: "",
        body: {
          code: $("#pair-code").value.trim(),
          label: "This browser",
          model: "Reference Companion (web)",
          os_version: navigator.userAgent.includes("Windows") ? "Windows" : "Web",
          platform: "web",
          app_version: "1.0.0",
          timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        },
      });
      render();
    } catch (error) {
      errorEl.textContent = error.message;
      errorEl.hidden = false;
    }
  },
};

/* -------------------------------------------------------------- listener */
document.addEventListener("click", (event) => {
  const element = event.target.closest("[data-action]");
  if (!element) return;
  const handler = actions[element.dataset.action];
  if (!handler) return;
  event.preventDefault();
  const result = handler(element);
  if (result?.catch) result.catch((error) => toast(error.message, { error: true }));
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  const handler = submits[form.id];
  if (!handler) return;
  event.preventDefault();
  const result = handler(form);
  if (result?.catch) result.catch((error) => toast(error.message, { error: true }));
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeModal();
});

window.addEventListener("popstate", async () => {
  state.deviceMenuOpen = false;
  if (store.view === "companion") {
    try {
      await loadCompanion();
    } catch (error) {
      toast(error.message, { error: true });
    }
  }
  if (!state.devices.length && state.user && store.view !== "profile" && store.view !== "companion") {
    try {
      await refreshAll();
    } catch {
      /* ignore */
    }
  }
  render();
});

boot();
