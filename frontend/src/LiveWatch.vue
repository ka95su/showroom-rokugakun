<script setup>
import { ref, onMounted, onUnmounted, nextTick } from 'vue'
import Hls from 'hls.js'

const props = defineProps({ initialUrl: { type: String, default: '' } })
const urlInput = ref(props.initialUrl || '')
const info = ref(null)
const error = ref('')
const loading = ref(false)
const quality = ref('')
const commentOn = ref(true)
const delaySec = ref(8)
const flowComments = ref([])
const recentComments = ref([])
const videoEl = ref(null)
let hls = null
let pollTimer = null
let scheduleTimer = null
const seen = new Set()
let queue = [] // {text, name, at}
const laneFreeAt = new Array(12).fill(0)
let flowId = 0

async function api(path) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' } })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.detail || 'エラーが発生しました')
  return data
}

async function start(target) {
  const t = (target || urlInput.value).trim()
  if (!t) return
  loading.value = true
  error.value = ''
  stopPlayback()
  try {
    const d = await api('/api/live/info?url=' + encodeURIComponent(t))
    info.value = d
    urlInput.value = 'https://www.showroom-live.com/' + d.room_url_key
    if (!d.is_onlive) { error.value = '現在配信中ではありません'; return }
    if (!d.streams.length) { error.value = '再生URLを取得できませんでした'; return }
    const pref = d.streams.find(s => /original/i.test(s.label)) || d.streams[0]
    quality.value = pref.url
    await nextTick()
    playStream(pref.url)
    seen.clear(); queue = []; flowComments.value = []; recentComments.value = []
    await pollComments(true)
    pollTimer = setInterval(() => pollComments(false), 3000)
    scheduleTimer = setInterval(emitDue, 100)
  } catch (e) { error.value = e.message } finally { loading.value = false }
}

function playStream(url) {
  const v = videoEl.value
  if (!v) return
  if (hls) { hls.destroy(); hls = null }
  if (v.canPlayType('application/vnd.apple.mpegurl')) {
    v.src = url
  } else if (Hls.isSupported()) {
    hls = new Hls({ liveSyncDurationCount: 3 })
    hls.loadSource(url)
    hls.attachMedia(v)
  } else {
    error.value = 'このブラウザはHLS再生に対応していません'
    return
  }
  v.play().catch(() => {})
}

function changeQuality() { playStream(quality.value) }

async function pollComments(first) {
  if (!info.value) return
  try {
    const d = await api('/api/live/comments?room_id=' + info.value.room_id)
    const now = Date.now()
    let stagger = 0
    for (const c of d.comments) {
      const key = `${c.user_id}:${c.created_at}:${c.comment}`
      if (seen.has(key)) continue
      seen.add(key)
      if (!c.comment || !c.user_id) continue
      let at = c.created_at * 1000 + delaySec.value * 1000
      if (at < now) { at = now + stagger; stagger += first ? 350 : 150 }
      queue.push({ name: c.name, text: c.comment, at })
      recentComments.value.push(c)
    }
    if (recentComments.value.length > 80) recentComments.value = recentComments.value.slice(-80)
    queue.sort((a, b) => a.at - b.at)
  } catch (e) { /* keep trying */ }
}

function emitDue() {
  const now = Date.now()
  while (queue.length && queue[0].at <= now) {
    const c = queue.shift()
    if (!commentOn.value) continue
    let lane = laneFreeAt.findIndex(t => t <= now)
    if (lane === -1) lane = laneFreeAt.indexOf(Math.min(...laneFreeAt))
    laneFreeAt[lane] = now + 3500
    const id = ++flowId
    flowComments.value.push({ id, text: c.text, lane })
    setTimeout(() => { flowComments.value = flowComments.value.filter(f => f.id !== id) }, 7500)
  }
}

function stopPlayback() {
  if (pollTimer) clearInterval(pollTimer)
  if (scheduleTimer) clearInterval(scheduleTimer)
  pollTimer = scheduleTimer = null
  if (hls) { hls.destroy(); hls = null }
}

onMounted(() => { if (props.initialUrl) start(props.initialUrl) })
onUnmounted(stopPlayback)
defineExpose({ start })
</script>

<template>
  <h2>ライブ視聴</h2>
  <p class="sub">SHOWROOMの配信をアプリ内で再生します。コメントはニコニコ風に流れます（HLSのため映像は10秒前後遅れます）</p>
  <div class="form-card" style="max-width:none">
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <input v-model="urlInput" placeholder="https://www.showroom-live.com/xxxx" style="flex:1;min-width:240px"
             @keyup.enter="start()">
      <button class="btn primary" :disabled="loading" @click="start()">{{ loading ? '接続中…' : '▶ 再生' }}</button>
    </div>
    <div v-if="error" class="note" style="color:#f87171;margin-top:10px">{{ error }}</div>
  </div>

  <div v-if="info && info.is_onlive" class="form-card" style="max-width:none">
    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px">
      <span class="pill live">● LIVE</span>
      <strong>{{ info.main_name || info.room_name }}</strong>
      <span class="meta">{{ info.room_name }}</span>
      <span style="flex:1"></span>
      <label style="font-size:12px;color:#94a3b8">画質
        <select v-model="quality" @change="changeQuality">
          <option v-for="s in info.streams" :key="s.url" :value="s.url">{{ s.label }}</option>
        </select>
      </label>
      <label style="font-size:12px;color:#94a3b8;display:flex;gap:5px;align-items:center;cursor:pointer">
        <input type="checkbox" v-model="commentOn">コメント表示
      </label>
      <label style="font-size:12px;color:#94a3b8">コメント遅延
        <input v-model.number="delaySec" type="number" min="0" max="60" style="width:56px">秒
      </label>
    </div>
    <div class="live-stage">
      <video ref="videoEl" controls playsinline autoplay muted></video>
      <div class="flow-layer">
        <div v-for="f in flowComments" :key="f.id" class="flow-comment"
             :style="{ top: (f.lane * 8) + '%' }">{{ f.text }}</div>
      </div>
    </div>
    <div class="comment-list">
      <div v-for="(c, i) in [...recentComments].reverse()" :key="i" class="comment-row">
        <span class="comment-name">{{ c.name }}</span>
        <span>{{ c.comment }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.live-stage { position: relative; background: #000; border-radius: 12px; overflow: hidden; }
.live-stage video { width: 100%; display: block; aspect-ratio: 16 / 9; }
.flow-layer { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
.flow-comment {
  position: absolute; left: 100%; white-space: nowrap; color: #fff; font-weight: 700;
  font-size: clamp(14px, 2.6vw, 24px); line-height: 1.3;
  text-shadow: 1px 1px 2px #000, -1px -1px 2px #000, 1px -1px 2px #000, -1px 1px 2px #000;
  animation: flow 7s linear forwards;
}
@keyframes flow { from { transform: translateX(0); } to { transform: translateX(calc(-100vw - 100%)); } }
.comment-list { margin-top: 12px; max-height: 220px; overflow: auto; display: flex; flex-direction: column; gap: 4px; }
.comment-row { font-size: 13px; color: #e2e8f0; word-break: break-all; }
.comment-name { color: #34d399; margin-right: 8px; }
select, input[type="number"] { background:#0f172a; color:#e2e8f0; border:1px solid #334155; border-radius:8px; padding:6px 8px; }
</style>
