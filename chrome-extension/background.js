import { EVENT_TYPES, DEFAULT_SETTINGS, typeEnabled } from "./event-types.js";

const ALARM = "poll-events";
const POLL_MINUTES = 0.5; // MV3の最小間隔（30秒）
const FETCH_TIMEOUT_MS = 10_000;
const STALE_MS = 15 * 60_000; // これより古いイベントはOS通知しない
const SUMMARY_THRESHOLD = 4; // 新着がこれ以上ならまとめ通知1件
const RECENT_LIMIT = 20;

let polling = false;

async function getSettings() {
  const { settings } = await chrome.storage.local.get("settings");
  return { ...DEFAULT_SETTINGS, ...(settings || {}) };
}

async function setStatus(status) {
  // status: "unconfigured" | "connected" | "unreachable"
  await chrome.storage.local.set({ status, statusAt: Date.now() });
  if (status === "unreachable") {
    await chrome.action.setBadgeText({ text: "!" });
    await chrome.action.setBadgeBackgroundColor({ color: "#64748b" });
  }
}

async function updateBadge() {
  const { unread = 0, status } = await chrome.storage.local.get(["unread", "status"]);
  if (status === "unreachable") return; // "!" を維持
  await chrome.action.setBadgeText({ text: unread > 0 ? String(Math.min(unread, 99)) : "" });
  await chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });
}

function formatTime(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });
}

async function notifyEvent(settings, ev) {
  const meta = EVENT_TYPES[ev.type] || {
    title: "Showroom録画くん",
    icon: "icons/icon128.png",
    view: "dashboard",
    failure: false,
  };
  const id = `ev-${ev.id}`;
  // クリック先を引けるよう保存（セッション内）
  const { notifViews = {} } = await chrome.storage.session.get("notifViews");
  notifViews[id] = meta.view;
  await chrome.storage.session.set({ notifViews });
  await chrome.notifications.create(id, {
    type: "basic",
    iconUrl: meta.icon,
    title: meta.title,
    message: ev.message || "",
    contextMessage: formatTime(ev.created_at),
    buttons: [{ title: "管理画面を開く" }],
    silent: !settings.sound,
    requireInteraction: Boolean(settings.keepFailure && meta.failure),
  });
}

async function notifySummary(settings, count) {
  const id = `summary-${Date.now()}`;
  const { notifViews = {} } = await chrome.storage.session.get("notifViews");
  notifViews[id] = "dashboard";
  await chrome.storage.session.set({ notifViews });
  await chrome.notifications.create(id, {
    type: "basic",
    iconUrl: "icons/summary.png",
    title: "Showroom録画くん",
    message: `新着イベントが${count}件あります`,
    buttons: [{ title: "管理画面を開く" }],
    silent: !settings.sound,
  });
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    const settings = await getSettings();
    const baseUrl = (settings.baseUrl || "").replace(/\/+$/, "");
    if (!baseUrl) {
      await setStatus("unconfigured");
      return;
    }
    const { lastId = null, recent = [], unread = 0 } =
      await chrome.storage.local.get(["lastId", "recent", "unread"]);

    let data;
    try {
      const res = await fetch(`${baseUrl}/api/events?since_id=${lastId ?? 0}`, {
        signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
        cache: "no-store",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      data = await res.json();
    } catch {
      // 到達不可：静かに失敗し、lastIdは進めない
      await setStatus("unreachable");
      return;
    }

    const events = Array.isArray(data.events) ? data.events : [];
    const maxId = Number(data.max_id) || 0;
    await setStatus("connected");

    if (lastId === null) {
      // 初回：過去分は通知せず、同期だけする
      const tail = events.slice(-RECENT_LIMIT).reverse();
      await chrome.storage.local.set({ lastId: maxId, recent: tail });
      await updateBadge();
      return;
    }

    const fresh = events.filter((ev) => ev.id > lastId);
    if (fresh.length === 0) {
      await updateBadge();
      return;
    }

    const now = Date.now();
    const notifiable = fresh.filter(
      (ev) =>
        typeEnabled(settings, ev.type) &&
        now - new Date(ev.created_at).getTime() <= STALE_MS
    );
    if (notifiable.length >= SUMMARY_THRESHOLD) {
      await notifySummary(settings, notifiable.length);
    } else {
      for (const ev of notifiable) await notifyEvent(settings, ev);
    }

    const merged = [...fresh].reverse().concat(recent).slice(0, RECENT_LIMIT);
    await chrome.storage.local.set({
      lastId: Math.max(maxId, fresh[fresh.length - 1].id),
      recent: merged,
      unread: unread + fresh.length,
    });
    await updateBadge();
  } finally {
    polling = false;
  }
}

async function openAdmin(view) {
  const settings = await getSettings();
  const baseUrl = (settings.baseUrl || "").replace(/\/+$/, "");
  if (!baseUrl) return;
  const url = `${baseUrl}/#${view || "dashboard"}`;
  const tabs = await chrome.tabs.query({ url: `${baseUrl}/*` });
  if (tabs.length > 0) {
    await chrome.tabs.update(tabs[0].id, { active: true, url });
    if (tabs[0].windowId != null) {
      await chrome.windows.update(tabs[0].windowId, { focused: true });
    }
  } else {
    await chrome.tabs.create({ url });
  }
}

async function handleNotificationClick(notificationId) {
  const { notifViews = {} } = await chrome.storage.session.get("notifViews");
  await openAdmin(notifViews[notificationId] || "dashboard");
  await chrome.notifications.clear(notificationId);
}

chrome.notifications.onClicked.addListener(handleNotificationClick);
chrome.notifications.onButtonClicked.addListener(handleNotificationClick);

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) poll();
});

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.alarms.create(ALARM, { periodInMinutes: POLL_MINUTES });
  poll();
});
chrome.runtime.onStartup.addListener(async () => {
  await chrome.alarms.create(ALARM, { periodInMinutes: POLL_MINUTES });
  poll();
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "poll-now") {
    poll().then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg?.type === "open-admin") {
    openAdmin(msg.view).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg?.type === "test-notification") {
    getSettings().then(async (settings) => {
      await notifyEvent(settings, {
        id: `test-${Date.now()}`,
        type: "recording_started",
        message: "テスト通知です：ユーザーA「配信タイトル」",
        created_at: new Date().toISOString(),
      });
      sendResponse({ ok: true });
    });
    return true;
  }
  return false;
});
