<script setup>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import LiveWatch from './LiveWatch.vue'

const VIEWS = ['dashboard', 'live', 'users', 'recordings', 'uploads', 'stats', 'logs', 'settings']
const view = ref(VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'dashboard')
watch(view, v => { if (location.hash.slice(1) !== v) history.replaceState(null, '', '#' + v) })
window.addEventListener('hashchange', () => {
  const v = location.hash.slice(1)
  if (VIEWS.includes(v) && v !== view.value) openView(v)
})
const sidebarOpen = ref(false)
const rooms = ref([])
const recordings = ref([])
const nasUsed = ref(0)
const ytConnected = ref(false)
const checkInterval = ref(15)
const checkIntervalInput = ref(15)
const ytChannel = ref(null)
const toast = ref('')
let toastTimer = null
let pollTimer = null

const nav = [
  { key: 'dashboard', label: 'ダッシュボード', icon: '⌂' },
  { key: 'live', label: 'ライブ視聴', icon: '📺' },
  { key: 'users', label: '登録ユーザー', icon: '☰' },
  { key: 'recordings', label: '録画一覧', icon: '▶' },
  { key: 'uploads', label: 'アップロード', icon: '⬆' },
  { key: 'stats', label: '配信統計', icon: '▦' },
  { key: 'logs', label: 'ログ', icon: '≡' },
]
const recordingNow = computed(() => recordings.value.filter(r => r.status === 'recording'))
const uploadWaiting = computed(() => recordings.value.filter(r => ['pending', 'failed', 'uploading'].includes(r.upload_status) && r.status === 'completed'))

function showToast(msg) {
  toast.value = msg
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => toast.value = '', 3500)
}
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opts })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.detail || 'エラーが発生しました')
  return data
}
async function load() {
  try {
    const d = await api('/api/dashboard')
    rooms.value = d.rooms
    recordings.value = d.recordings
    nasUsed.value = d.nas_used_bytes
    ytConnected.value = d.youtube_connected
    ytChannel.value = d.youtube_channel
    if (d.check_interval) checkInterval.value = d.check_interval
  } catch (e) { /* keep last state */ }
}
onMounted(() => { load(); openView(view.value); pollTimer = setInterval(load, 5000) })
onUnmounted(() => clearInterval(pollTimer))

function fmtBytes(b) {
  if (!b) return '0 MB'
  if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(1) + ' GB'
  return Math.round(b / 1024 ** 2) + ' MB'
}
function fmtDateFull(s) {
  if (!s) return '-'
  const d = new Date(s)
  const w = ['日','月','火','水','木','金','土'][d.getDay()]
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}(${w}) ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
function fmtTime(s) {
  if (!s) return '-'
  const d = new Date(s)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
function untilText(s) {
  if (!s) return ''
  const diff = new Date(s) - Date.now()
  if (diff <= 0) return 'まもなく'
  const h = Math.floor(diff / 3600000), m = Math.floor(diff % 3600000 / 60000)
  return h > 0 ? `あと約${h}時間${m}分` : `あと約${m}分`
}
function ytTitle(rec) {
  const d = new Date(rec.started_at)
  const date = `${d.getFullYear()}.${String(d.getMonth() + 1).padStart(2, '0')}.${String(d.getDate()).padStart(2, '0')}`
  const core = rec.display_name.replace(/[（(].*?[）)]/g, '').trim()
  const t = (rec.title || '').trim()
  if (!t || (core && t.includes(core))) return `${date} ${rec.display_name} ${fmtTime(rec.started_at)}`
  return `${date} ${rec.display_name} ${t} ${fmtTime(rec.started_at)}`
}
function fmtDate(s) {
  if (!s) return '-'
  const d = new Date(s)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
function elapsed(s) {
  const sec = Math.floor((Date.now() - new Date(s)) / 1000)
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60)
  return h > 0 ? `${h}時間${m}分` : `${m}分`
}
function roomRecording(room) {
  return recordingNow.value.find(r => r.room_pk === room.id)
}

// --- user registration ---
const newUrl = ref('')
const newName = ref('')
const registering = ref(false)
async function registerRoom() {
  if (!newUrl.value.trim()) return
  registering.value = true
  try {
    const r = await api('/api/rooms', { method: 'POST', body: JSON.stringify({ url: newUrl.value, display_name: newName.value || null }) })
    showToast(`「${r.display_name}」を登録しました`)
    newUrl.value = ''; newName.value = ''
    await load()
  } catch (e) { showToast(e.message) } finally { registering.value = false }
}
async function toggleRoom(room) {
  await api(`/api/rooms/${room.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: !room.enabled }) })
  showToast(room.enabled ? '無効化しました' : '有効化しました')
  load()
}
async function renameRoom(room) {
  const name = prompt('表示名（フォルダ名にも使われます）', room.display_name)
  if (!name) return
  await api(`/api/rooms/${room.id}`, { method: 'PATCH', body: JSON.stringify({ display_name: name }) })
  showToast('名前を変更しました')
  load()
}
async function deleteRoom(room) {
  if (!confirm(`「${room.display_name}」の登録を削除しますか？録画ファイルは消えません。`)) return
  await api(`/api/rooms/${room.id}`, { method: 'DELETE' })
  showToast('削除しました')
  load()
}
async function stopRecording(rec) {
  if (!confirm('録画を停止しますか？この配信は再開しません。')) return
  await api(`/api/recordings/${rec.id}/stop`, { method: 'POST' })
  showToast('停止しました。結合しています…')
  load()
}
async function uploadNow(rec) {
  await api(`/api/recordings/${rec.id}/upload-now`, { method: 'POST' })
  showToast('アップロード待ちに入れました')
  load()
}
async function uploadCancel(rec) {
  await api(`/api/recordings/${rec.id}/upload-cancel`, { method: 'POST' })
  showToast('アップロードをキャンセルしました')
  load()
}
async function deleteRecording(rec) {
  if (!confirm('この録画を削除しますか？ローカルファイルも消えます。')) return
  await api(`/api/recordings/${rec.id}`, { method: 'DELETE' })
  showToast('削除しました')
  load()
}
function uploadPill(rec) {
  if (rec.status === 'recording') return ['live', '● 録画中']
  if (rec.status === 'failed') return ['err', '失敗']
  switch (rec.upload_status) {
    case 'uploaded': return ['ok', 'YouTube保存済み']
    case 'uploading': return ['warn', 'アップロード中']
    case 'failed': return ['err', 'アップロード失敗']
    case 'cancelled': return ['off', 'アップロードなし']
    default: return ['wait', `アップロード待ち（${fmtDate(rec.upload_at)}）`]
  }
}

// --- live watch ---
const liveWatchRef = ref(null)
const liveInitialUrl = ref('')
function watchRoom(room) {
  liveInitialUrl.value = 'https://www.showroom-live.com/' + room.room_url_key
  openView('live')
  setTimeout(() => liveWatchRef.value?.start(liveInitialUrl.value), 50)
}

// --- player ---
const playing = ref(null)
function play(rec) { playing.value = rec }

// --- logs & stats ---
const logs = ref([])
const logTab = ref('events')
const techLines = ref([])
async function loadTechLogs() { try { techLines.value = (await api('/api/techlogs?limit=300')).lines } catch (e) {} }
const statsData = ref({ per_room: [], daily: [] })
async function loadLogs() { try { logs.value = (await api('/api/logs')).logs } catch (e) {} }
async function loadStats() { try { statsData.value = await api('/api/stats') } catch (e) {} }
function openView(key) {
  view.value = key; sidebarOpen.value = false
  if (key === 'logs') { loadLogs(); loadTechLogs() }
  if (key === 'stats') loadStats()
  if (key === 'settings') { loadYtCreds(); loadSettings() }
}
async function toggleNotify(room, col) {
  await api(`/api/rooms/${room.id}`, { method: 'PATCH', body: JSON.stringify({ [col]: !room[col] }) })
  load()
}
const notifyTypes = [
  { col: 'notify_start', label: '録画開始' },
  { col: 'notify_completed', label: '録画完了' },
  { col: 'notify_failed', label: '失敗' },
  { col: 'notify_upload', label: 'アップロード' },
]
function maxDaily() { return Math.max(1, ...statsData.value.daily.map(d => d.count)) }

// --- YouTube settings ---
const ytClientId = ref('')
const ytClientSecret = ref('')
const showClientId = ref(false)
const showClientSecret = ref(false)
async function loadSettings() {
  try { const d = await api('/api/settings'); checkInterval.value = d.check_interval; checkIntervalInput.value = d.check_interval } catch (e) {}
}
async function saveSettings() {
  try {
    const d = await api('/api/settings', { method: 'POST', body: JSON.stringify({ check_interval: Number(checkIntervalInput.value) }) })
    checkInterval.value = d.check_interval; checkIntervalInput.value = d.check_interval
    showToast(`チェック間隔を${d.check_interval}秒にしました`)
  } catch (e) { showToast(e.message) }
}
async function loadYtCreds() {
  try {
    const d = await api('/api/youtube/credentials')
    ytClientId.value = d.client_id || ''
    ytClientSecret.value = d.client_secret || ''
  } catch (e) {}
}
const ytCode = ref('')
async function saveYtCreds() {
  try {
    await api('/api/youtube/credentials', { method: 'POST', body: JSON.stringify({ client_id: ytClientId.value, client_secret: ytClientSecret.value }) })
    showToast('保存しました。次に連携URLを開いてください')
  } catch (e) { showToast(e.message) }
}
async function openYtAuth() {
  try {
    const d = await api('/api/youtube/auth-url')
    window.open(d.url, '_blank')
  } catch (e) { showToast(e.message) }
}
async function submitYtCode() {
  try {
    const d = await api('/api/youtube/code', { method: 'POST', body: JSON.stringify({ code: ytCode.value }) })
    showToast(`YouTubeと連携しました${d.channel ? '：' + d.channel : ''}`)
    ytCode.value = ''
    load()
  } catch (e) { showToast(e.message) }
}
async function disconnectYt() {
  if (!confirm('YouTube連携を解除しますか？')) return
  await api('/api/youtube/disconnect', { method: 'POST' })
  showToast('解除しました')
  load()
}
</script>

<template>
  <div class="layout">
    <div class="overlay" :class="{ show: sidebarOpen }" @click="sidebarOpen = false"></div>
    <aside class="sidebar" :class="{ open: sidebarOpen }">
      <div class="brand">
        <h1>Showroom録画くん</h1>
        <p>自動録画・YouTube保存</p>
      </div>
      <nav class="nav">
        <button v-for="item in nav" :key="item.key" :class="{ active: view === item.key }"
                @click="openView(item.key)">
          <span>{{ item.icon }}</span>{{ item.label }}
          <span v-if="item.key === 'uploads' && uploadWaiting.length" class="badge">{{ uploadWaiting.length }}</span>
        </button>
      </nav>
      <div class="side-foot">
        <nav class="nav" style="padding:0">
          <button :class="{ active: view === 'settings' }" @click="openView('settings')">
            <span>⚙</span>設定
          </button>
        </nav>
      </div>
    </aside>

    <div class="main">
      <header class="mobile-head">
        <button class="btn" @click="sidebarOpen = !sidebarOpen">☰</button>
        <span style="font-weight:600">Showroom録画くん</span>
      </header>
      <main class="content">

        <!-- Dashboard -->
        <template v-if="view === 'dashboard'">
          <div class="head-row">
            <div>
              <h2>ダッシュボード</h2>
              <p class="sub">登録ユーザーを{{ checkInterval }}秒ごとにチェック中</p>
            </div>
            <button class="btn primary" @click="openView('users')">＋ ユーザー登録</button>
          </div>
          <div class="stats">
            <div class="stat"><div class="label">録画中</div><div class="value red">● {{ recordingNow.length }}</div></div>
            <div class="stat"><div class="label">アップロード待ち</div><div class="value">{{ uploadWaiting.length }}</div></div>
            <div class="stat"><div class="label">NAS使用量</div><div class="value">{{ fmtBytes(nasUsed).split(' ')[0] }}<small> {{ fmtBytes(nasUsed).split(' ')[1] }}</small></div></div>
          </div>
          <div v-if="!rooms.length" class="empty">まだ誰も登録されていません。「ユーザー登録」からSHOWROOMのURLを登録してください。</div>
          <div v-for="room in rooms" :key="room.id" class="card">
            <img v-if="room.avatar_url" class="avatar" :src="room.avatar_url" alt="">
            <div v-else class="avatar-fallback">{{ room.display_name.slice(0, 1) }}</div>
            <div class="grow">
              <div class="name">{{ room.display_name }}
                <span v-if="roomRecording(room)" class="pill live">● LIVE 録画中</span>
                <span v-else-if="!room.enabled" class="pill off">無効</span>
                <span v-else-if="room.is_onlive" class="pill warn">配信中</span>
                <span v-else class="pill wait">待機中</span>
              </div>
              <div class="meta">
                <template v-if="roomRecording(room)">{{ roomRecording(room).title }} ・ {{ fmtDate(roomRecording(room).started_at) }}開始 ・ 経過{{ elapsed(roomRecording(room).started_at) }}</template>
                <template v-else>最終配信 {{ fmtDate(room.last_live_at) }} ・ https://www.showroom-live.com/{{ room.room_url_key }}</template>
              </div>
            </div>
            <button v-if="room.is_onlive" class="btn primary" @click="watchRoom(room)">▶ アプリで見る</button>
            <button v-if="roomRecording(room)" class="btn danger" @click="stopRecording(roomRecording(room))">停止</button>
            <button v-else class="btn" @click="toggleRoom(room)">{{ room.enabled ? '無効化' : '有効化' }}</button>
          </div>
        </template>

        <!-- Live watch -->
        <template v-if="view === 'live'">
          <LiveWatch ref="liveWatchRef" :initial-url="liveInitialUrl" />
        </template>

        <!-- Users -->
        <template v-if="view === 'users'">
          <h2>登録ユーザー</h2>
          <p class="sub">配信が始まると自動で録画します</p>
          <div class="form-card">
            <h3>ユーザーを登録</h3>
            <div class="field">
              <label>SHOWROOMのURL</label>
              <input v-model="newUrl" placeholder="https://www.showroom-live.com/xxxx" @keyup.enter="registerRoom">
            </div>
            <div class="field">
              <label>表示名（省略可・フォルダ名になります）</label>
              <input v-model="newName" placeholder="省略するとルーム名から自動設定" @keyup.enter="registerRoom">
            </div>
            <button class="btn primary" :disabled="registering" @click="registerRoom">{{ registering ? '確認中…' : '登録する' }}</button>
          </div>
          <div v-for="room in rooms" :key="room.id" class="card">
            <img v-if="room.avatar_url" class="avatar" :src="room.avatar_url" alt="">
            <div v-else class="avatar-fallback">{{ room.display_name.slice(0, 1) }}</div>
            <div class="grow">
              <div class="name">{{ room.display_name }}
                <span v-if="room.is_onlive" class="pill live">● LIVE</span>
                <span v-else-if="!room.enabled" class="pill off">無効</span>
              </div>
              <div class="meta">https://www.showroom-live.com/{{ room.room_url_key }} ・ 最終配信 {{ fmtDate(room.last_live_at) }}</div>
              <div style="display:flex;gap:12px;margin-top:8px;flex-wrap:wrap">
                <label v-for="t in notifyTypes" :key="t.col" style="font-size:12px;color:#94a3b8;display:flex;gap:5px;align-items:center;cursor:pointer">
                  <input type="checkbox" :checked="!!room[t.col]" @change="toggleNotify(room, t.col)">通知：{{ t.label }}
                </label>
              </div>
            </div>
            <button class="btn" @click="renameRoom(room)">名前変更</button>
            <button class="btn" @click="toggleRoom(room)">{{ room.enabled ? '無効化' : '有効化' }}</button>
            <button class="btn danger" @click="deleteRoom(room)">削除</button>
          </div>
        </template>

        <!-- Recordings -->
        <template v-if="view === 'recordings'">
          <h2>録画一覧</h2>
          <p class="sub">録画完了後、順次YouTubeへ限定公開アップロードし、完了後にローカルファイルは削除されます</p>
          <div v-if="!recordings.length" class="empty">録画はまだありません。</div>
          <div v-for="rec in recordings" :key="rec.id" class="card">
            <img class="thumb" :src="`/api/recordings/${rec.id}/thumb`" alt="" @error="$event.target.style.visibility='hidden'">
            <div class="grow">
              <div class="name">{{ ytTitle(rec) }}
                <span class="pill" :class="uploadPill(rec)[0]">{{ uploadPill(rec)[1] }}</span>
                <span v-if="rec.upload_status === 'uploaded'" class="pill wait">ローカル削除済み</span>
                <span v-if="rec.reconnects" class="pill wait">再接続{{ rec.reconnects }}回</span>
              </div>
              <div class="meta">
                <template v-if="rec.duration_sec">{{ Math.round(rec.duration_sec / 60) }}分</template>
                <template v-if="rec.file_size && rec.upload_status !== 'uploaded'"> ・ {{ fmtBytes(rec.file_size) }}</template>
                <template v-if="rec.ended_at"> ・ 〜{{ fmtTime(rec.ended_at) }}終了</template>
                <template v-if="rec.status === 'recording'"> ・ 経過{{ elapsed(rec.started_at) }}</template>
              </div>
              <div v-if="rec.error" class="meta" style="color:#f87171">{{ rec.error }}</div>
              <div v-if="rec.upload_error && rec.upload_status === 'failed'" class="meta" style="color:#f87171">{{ rec.upload_error }}</div>
            </div>
            <button v-if="rec.status === 'completed'" class="btn" @click="play(rec)">▶ 再生</button>
            <a v-if="rec.youtube_url" class="btn" :href="rec.youtube_url" target="_blank" rel="noopener" style="text-decoration:none">YouTubeで見る</a>
            <button v-if="rec.status === 'recording'" class="btn danger" @click="stopRecording(rec)">停止</button>
            <button v-if="rec.status === 'completed' && ['pending','failed','cancelled'].includes(rec.upload_status)" class="btn" @click="uploadNow(rec)">今すぐアップロード</button>
            <button class="btn danger" @click="deleteRecording(rec)">削除</button>
          </div>
        </template>

        <!-- Uploads -->
        <template v-if="view === 'uploads'">
          <h2>アップロード</h2>
          <p class="sub">
            <template v-if="ytConnected">YouTube連携済み{{ ytChannel ? `：${ytChannel}` : '' }}。録画完了後、順次限定公開アップロードします。</template>
            <template v-else>YouTube未連携です。設定画面から連携してください。</template>
          </p>
          <div v-if="!uploadWaiting.length" class="empty">アップロード待ちはありません。</div>
          <div v-for="rec in uploadWaiting" :key="rec.id" class="card">
            <img class="thumb" :src="`/api/recordings/${rec.id}/thumb`" alt="" @error="$event.target.style.visibility='hidden'">
            <div class="grow">
              <div class="name">{{ ytTitle(rec) }}
                <span class="pill" :class="uploadPill(rec)[0]">{{ uploadPill(rec)[1] }}</span>
                <span v-if="rec.reconnects" class="pill wait">再接続{{ rec.reconnects }}回</span>
              </div>
              <div class="meta">
                <template v-if="rec.duration_sec">{{ Math.round(rec.duration_sec / 60) }}分 ・ </template>{{ fmtBytes(rec.file_size) }}
                <template v-if="rec.ended_at"> ・ 〜{{ fmtTime(rec.ended_at) }}終了</template>
              </div>
              <div class="meta">アップロード予定 {{ fmtDateFull(rec.upload_at) }}（{{ untilText(rec.upload_at) }}）</div>
              <div v-if="rec.upload_error" class="meta" style="color:#fbbf24">{{ rec.upload_error }}</div>
            </div>
            <button v-if="rec.status === 'completed'" class="btn" @click="play(rec)">▶ 再生</button>
            <button class="btn" @click="uploadNow(rec)">今すぐ</button>
            <button class="btn danger" @click="uploadCancel(rec)">キャンセル</button>
          </div>
        </template>

        <!-- Stats -->
        <template v-if="view === 'stats'">
          <h2>配信統計</h2>
          <p class="sub">録画済み配信の集計</p>
          <div class="form-card" style="max-width:none">
            <h3>直近30日の録画数</h3>
            <div v-if="!statsData.daily.length" class="note">まだ録画がありません。</div>
            <div v-else style="display:flex;align-items:flex-end;gap:4px;height:110px">
              <div v-for="d in statsData.daily" :key="d.day" style="flex:1;display:flex;flex-direction:column;align-items:center;gap:4px" :title="`${d.day}: ${d.count}本`">
                <div style="font-size:10px;color:#94a3b8">{{ d.count }}</div>
                <div :style="{ height: Math.max(6, d.count / maxDaily() * 80) + 'px', width: '100%', maxWidth: '28px', background: '#059669', borderRadius: '4px 4px 0 0' }"></div>
                <div style="font-size:9px;color:#64748b">{{ d.day.slice(5) }}</div>
              </div>
            </div>
          </div>
          <div v-for="r in statsData.per_room" :key="r.display_name" class="card">
            <div class="grow">
              <div class="name">{{ r.display_name }}</div>
              <div class="meta">録画 {{ r.count }}本 ・ 合計 {{ Math.round(r.duration_sec / 60) }}分 ・ {{ fmtBytes(r.file_size) }} ・ YouTube保存済み {{ r.uploaded || 0 }}本</div>
            </div>
          </div>
        </template>

        <!-- Logs -->
        <template v-if="view === 'logs'">
          <h2>ログ</h2>
          <p class="sub">録画・アップロードのイベント履歴と技術ログ</p>
          <div style="display:flex;gap:8px;margin-bottom:14px">
            <button class="btn" :class="{ primary: logTab === 'events' }" @click="logTab = 'events'; loadLogs()">イベント</button>
            <button class="btn" :class="{ primary: logTab === 'tech' }" @click="logTab = 'tech'; loadTechLogs()">技術ログ</button>
            <button v-if="logTab === 'tech'" class="btn" @click="loadTechLogs()">再読み込み</button>
          </div>
          <div v-if="logTab === 'tech'" style="background:#020617;border:1px solid #1e293b;border-radius:12px;padding:14px;overflow:auto;max-height:65vh">
            <div v-if="!techLines.length" class="note">技術ログはまだありません。</div>
            <pre v-else style="margin:0;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;line-height:1.7;color:#cbd5e1;white-space:pre-wrap;word-break:break-all">{{ techLines.join('\n') }}</pre>
          </div>
          <template v-if="logTab === 'events'">
          <div v-if="!logs.length" class="empty">ログはまだありません。</div>
          <div v-for="log in logs" :key="log.id" class="card" style="padding:12px 16px">
            <div class="grow">
              <div style="font-size:13px">{{ log.message }}</div>
              <div class="meta">{{ fmtDate(log.created_at) }} ・ {{ log.type }}</div>
            </div>
          </div>
          </template>
        </template>

        <!-- Settings -->
        <template v-if="view === 'settings'">
          <h2>設定</h2>
          <p class="sub">YouTube連携</p>
          <div class="form-card">
            <h3>連携状態</h3>
            <p class="note" v-if="ytConnected">連携済み{{ ytChannel ? `：${ytChannel}` : '' }}</p>
            <p class="note" v-else>未連携です。下の手順で連携してください。</p>
            <button v-if="ytConnected" class="btn danger" style="margin-top:12px" @click="disconnectYt">連携を解除</button>
          </div>
          <div class="form-card">
            <h3>配信チェック間隔</h3>
            <div class="field"><label>チェック間隔（秒）</label><input v-model="checkIntervalInput" type="number" min="3" max="300" step="1"></div>
            <button class="btn primary" @click="saveSettings">保存</button>
            <p class="note" style="margin-top:12px">
              登録ユーザー全員分をこの間隔で確認します。短くすると録画開始は早くなりますが、
              SHOWROOM側へのリクエストが増えます（登録11人・5秒間隔では403が多発しました）。目安は15秒です。
            </p>
          </div>
          <div class="form-card">
            <h3>1. Google Cloudの認証情報を保存</h3>
            <div class="field"><label>クライアントID</label>
              <div style="display:flex;gap:8px;align-items:center">
                <input v-model="ytClientId" :type="showClientId ? 'text' : 'password'" placeholder="xxxx.apps.googleusercontent.com" style="flex:1">
                <button class="btn" style="display:inline-flex;align-items:center;padding:8px 10px" :title="showClientId ? '隠す' : '表示'" @click="showClientId = !showClientId"><svg v-if="!showClientId" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg><svg v-else width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c6.5 0 10 8 10 8a18.5 18.5 0 0 1-2.16 3.19M6.61 6.61A13.526 13.526 0 0 0 2 12s3.5 8 10 8a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/></svg></button>
              </div>
            </div>
            <div class="field"><label>クライアントシークレット</label>
              <div style="display:flex;gap:8px;align-items:center">
                <input v-model="ytClientSecret" :type="showClientSecret ? 'text' : 'password'" style="flex:1">
                <button class="btn" style="display:inline-flex;align-items:center;padding:8px 10px" :title="showClientSecret ? '隠す' : '表示'" @click="showClientSecret = !showClientSecret"><svg v-if="!showClientSecret" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg><svg v-else width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c6.5 0 10 8 10 8a18.5 18.5 0 0 1-2.16 3.19M6.61 6.61A13.526 13.526 0 0 0 2 12s3.5 8 10 8a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/></svg></button>
              </div>
            </div>
            <button class="btn primary" @click="saveYtCreds">保存</button>
            <p class="note" style="margin-top:12px">
              Google Cloud Consoleでプロジェクトを作成し、YouTube Data API v3を有効化。
              OAuthクライアント（ウェブアプリケーション）を作成し、リダイレクトURIに
              <span class="mono">http://localhost:3200/api/youtube/callback</span> を登録してください。
              OAuth同意画面は「本番」公開にしておくと認証が7日で切れません。
            </p>
          </div>
          <div class="form-card">
            <h3>2. YouTubeアカウントを許可</h3>
            <button class="btn primary" @click="openYtAuth">連携URLを開く</button>
            <p class="note" style="margin:12px 0">
              許可するとブラウザが localhost へ移動してエラー画面になりますが、それで正常です。
              アドレスバーのURL全体をコピーして、下に貼り付けてください。
            </p>
            <div class="field"><label>リダイレクト先URL（またはcode）</label><input v-model="ytCode" placeholder="http://localhost:3200/api/youtube/callback?code=..."></div>
            <button class="btn primary" @click="submitYtCode">連携を完了</button>
          </div>
        </template>

      </main>
    </div>
    <div v-if="playing" style="position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:120;display:flex;align-items:center;justify-content:center;padding:20px" @click.self="playing = null">
      <div style="width:min(880px,100%)">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
          <span style="font-weight:600">{{ playing.display_name }}「{{ playing.title }}」</span>
          <button class="btn" @click="playing = null">閉じる</button>
        </div>
        <iframe v-if="playing.upload_status === 'uploaded' && playing.youtube_video_id"
          :src="`https://www.youtube-nocookie.com/embed/${playing.youtube_video_id}?autoplay=1&rel=0`"
          style="width:100%;aspect-ratio:16/9;border:0;border-radius:12px;background:#000"
          allow="accelerometer; autoplay; encrypted-media; picture-in-picture" allowfullscreen></iframe>
        <video v-else :src="`/api/recordings/${playing.id}/media`" controls autoplay style="width:100%;border-radius:12px;background:#000"></video>
      </div>
    </div>
    <div v-if="toast" class="toast">{{ toast }}</div>
  </div>
</template>
