// イベント種類ごとの見た目定義（DESIGN.md 参照）。background / popup 共通。
export const EVENT_TYPES = {
  recording_started: {
    label: "録画開始",
    title: "● 録画開始",
    color: "#dc2626",
    icon: "icons/recording_started.png",
    view: "dashboard",
    failure: false,
  },
  recording_completed: {
    label: "録画完了",
    title: "録画完了",
    color: "#059669",
    icon: "icons/recording_completed.png",
    view: "recordings",
    failure: false,
  },
  recording_failed: {
    label: "録画失敗",
    title: "録画失敗",
    color: "#f59e0b",
    icon: "icons/recording_failed.png",
    view: "logs",
    failure: true,
  },
  upload_completed: {
    label: "アップロード完了",
    title: "アップロード完了",
    color: "#2563eb",
    icon: "icons/upload_completed.png",
    view: "uploads",
    failure: false,
  },
  upload_failed: {
    label: "アップロード失敗",
    title: "アップロード失敗",
    color: "#ef4444",
    icon: "icons/upload_failed.png",
    view: "uploads",
    failure: true,
  },
};

export const DEFAULT_SETTINGS = {
  baseUrl: "",
  // 種類ごとの通知ON/OFF。未設定はON。
  notifyTypes: {},
  sound: true,
  keepFailure: false,
};

export function typeEnabled(settings, type) {
  return settings.notifyTypes?.[type] !== false;
}
