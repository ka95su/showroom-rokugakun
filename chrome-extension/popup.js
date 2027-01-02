import { EVENT_TYPES, DEFAULT_SETTINGS, typeEnabled } from "./event-types.js";

const $ = (id) => document.getElementById(id);

async function getSettings() {
  const { settings } = await chrome.storage.local.get("settings");
  return { ...DEFAULT_SETTINGS, ...(settings || {}) };
}
async function saveSettings(settings) {
  await chrome.storage.local.set({ settings });
}

function renderStatus(status, hasUrl) {
  const el = $("status");
  if (!hasUrl || status === "unconfigured") {
    el.textContent = "未設定";
    el.className = "pill off";
  } else if (status === "connected") {
    el.textContent = "接続中";
    el.className = "pill ok";
  } else {
    el.textContent = "接続不可";
    el.className = "pill warn";
  }
  $("setup-note").hidden = Boolean(hasUrl);
}

function renderEvents(recent) {
  const list = $("events");
  list.textContent = "";
  $("events-empty").hidden = recent.length > 0;
  for (const ev of recent) {
    const meta = EVENT_TYPES[ev.type];
    const li = document.createElement("li");
    li.style.borderLeftColor = meta?.color || "#334155";
    const msg = document.createElement("div");
    msg.className = "msg";
    msg.textContent = ev.message || "";
    const time = document.createElement("div");
    time.className = "time";
    const d = new Date(ev.created_at);
    time.textContent = Number.isNaN(d.getTime())
      ? ""
      : d.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
    li.append(msg, time);
    li.addEventListener("click", () =>
      chrome.runtime.sendMessage({ type: "open-admin", view: meta?.view || "dashboard" })
    );
    list.append(li);
  }
}

async function refresh() {
  const settings = await getSettings();
  const { status, recent = [] } = await chrome.storage.local.get(["status", "recent"]);
  renderStatus(status, Boolean(settings.baseUrl));
  renderEvents(recent);
  return settings;
}

async function init() {
  const settings = await refresh();
  $("base-url").value = settings.baseUrl || "";
  $("sound").checked = settings.sound !== false;
  $("keep-failure").checked = Boolean(settings.keepFailure);

  const toggles = $("type-toggles");
  for (const [type, meta] of Object.entries(EVENT_TYPES)) {
    const label = document.createElement("label");
    label.className = "check";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = typeEnabled(settings, type);
    input.addEventListener("change", async () => {
      const s = await getSettings();
      s.notifyTypes = { ...(s.notifyTypes || {}), [type]: input.checked };
      await saveSettings(s);
    });
    const dot = document.createElement("span");
    dot.className = "dot";
    dot.style.background = meta.color;
    label.append(input, dot, document.createTextNode(meta.label));
    toggles.append(label);
  }

  // ポップアップを開いたら未読をクリア
  await chrome.storage.local.set({ unread: 0 });
  const { status } = await chrome.storage.local.get("status");
  if (status !== "unreachable") await chrome.action.setBadgeText({ text: "" });

  $("sound").addEventListener("change", async (e) => {
    const s = await getSettings();
    s.sound = e.target.checked;
    await saveSettings(s);
  });
  $("keep-failure").addEventListener("change", async (e) => {
    const s = await getSettings();
    s.keepFailure = e.target.checked;
    await saveSettings(s);
  });

  $("save").addEventListener("click", async () => {
    const raw = $("base-url").value.trim().replace(/\/+$/, "");
    const result = $("save-result");
    let origin;
    try {
      origin = new URL(raw).origin;
    } catch {
      result.textContent = "URLの形式が正しくありません（例：http://192.168.1.10:3200）";
      return;
    }
    // 接続先オリジンへのホスト権限を要求（ユーザー操作の中で呼ぶ必要がある）
    const granted = await chrome.permissions.request({ origins: [`${origin}/*`] });
    if (!granted) {
      result.textContent = "アクセス許可が得られなかったため保存しませんでした";
      return;
    }
    const s = await getSettings();
    const changed = s.baseUrl !== raw;
    s.baseUrl = raw;
    await saveSettings(s);
    if (changed) {
      // 接続先が変わったら過去分を通知しないよう同期し直す
      await chrome.storage.local.set({ lastId: null, recent: [], unread: 0 });
    }
    result.textContent = "保存しました。接続確認中…";
    await chrome.runtime.sendMessage({ type: "poll-now" });
    await refresh();
    const { status: st } = await chrome.storage.local.get("status");
    result.textContent =
      st === "connected"
        ? "接続できました。30秒ごとに確認して通知します"
        : "保存しましたが接続できません。URLとネットワークを確認してください";
  });

  $("poll-now").addEventListener("click", async () => {
    await chrome.runtime.sendMessage({ type: "poll-now" });
    await refresh();
  });
  $("test").addEventListener("click", () =>
    chrome.runtime.sendMessage({ type: "test-notification" })
  );

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && (changes.recent || changes.status)) refresh();
  });
}

init();
