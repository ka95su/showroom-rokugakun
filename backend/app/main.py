import os, re, json, time, sqlite3, threading, subprocess, shutil, unicodedata, logging
from logging.handlers import RotatingFileHandler
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

JST = timezone(timedelta(hours=9))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
SAVE_DIR = Path(os.environ.get("SAVE_DIR", "/recordings"))
DB_PATH = DATA_DIR / "app.db"
CHECK_INTERVAL = 15  # default seconds; overridable in settings (check_interval)
GRACE_SECONDS = 300
UPLOAD_DELAY_HOURS = 0
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

DATA_DIR.mkdir(parents=True, exist_ok=True)
SAVE_DIR.mkdir(parents=True, exist_ok=True)
(DATA_DIR / "thumbs").mkdir(exist_ok=True)

# --- technical log (engineer-facing) ---
tech = logging.getLogger("showroom")
tech.setLevel(logging.DEBUG)
_fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
_fh = RotatingFileHandler(DATA_DIR / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
_fh.setFormatter(_fmt)
tech.addHandler(_fh)
_sh = logging.StreamHandler()
_sh.setFormatter(_fmt)
tech.addHandler(_sh)
tech.propagate = False

app = FastAPI(title="Showroom録画くん")
db_lock = threading.Lock()
active = {}  # room_id -> {"recording_id": int, "proc": Popen|None, "stop": bool}
active_lock = threading.Lock()

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db_lock, db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS rooms(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          room_id INTEGER UNIQUE NOT NULL,
          room_url_key TEXT NOT NULL,
          display_name TEXT NOT NULL,
          avatar_url TEXT,
          enabled INTEGER NOT NULL DEFAULT 1,
          is_onlive INTEGER NOT NULL DEFAULT 0,
          live_id INTEGER,
          suppressed_live_id INTEGER,
          playlist_id TEXT,
          last_checked_at TEXT,
          last_live_at TEXT,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS recordings(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          room_pk INTEGER NOT NULL REFERENCES rooms(id),
          live_id INTEGER,
          title TEXT,
          status TEXT NOT NULL DEFAULT 'recording',
          started_at TEXT NOT NULL,
          ended_at TEXT,
          file_path TEXT,
          file_size INTEGER,
          duration_sec REAL,
          parts_count INTEGER NOT NULL DEFAULT 0,
          reconnects INTEGER NOT NULL DEFAULT 0,
          upload_status TEXT NOT NULL DEFAULT 'pending',
          upload_at TEXT,
          youtube_video_id TEXT,
          youtube_url TEXT,
          upload_error TEXT,
          error TEXT,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          type TEXT NOT NULL,
          message TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        """)
        cols = {r[1] for r in c.execute("PRAGMA table_info(rooms)")}
        for col in ("notify_start","notify_completed","notify_failed","notify_upload"):
            if col not in cols:
                c.execute(f"ALTER TABLE rooms ADD COLUMN {col} INTEGER NOT NULL DEFAULT 1")

def now_iso():
    return datetime.now(JST).isoformat(timespec="seconds")

def parse_iso(s):
    return datetime.fromisoformat(s) if s else None

NOTIFY_COL = {"recording_started":"notify_start","recording_completed":"notify_completed",
              "recording_failed":"notify_failed","upload_completed":"notify_upload","upload_failed":"notify_upload"}
def add_event(type_, message, room_pk=None):
    if room_pk is not None and type_ in NOTIFY_COL:
        with db() as c:
            row = c.execute(f"SELECT {NOTIFY_COL[type_]} v FROM rooms WHERE id=?", (room_pk,)).fetchone()
        if row and not row["v"]:
            return
    with db_lock, db() as c:
        c.execute("INSERT INTO events(type,message,created_at) VALUES(?,?,?)", (type_, message, now_iso()))

def get_setting(key, default=None):
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key, value):
    with db_lock, db() as c:
        if value is None:
            c.execute("DELETE FROM settings WHERE key=?", (key,))
        else:
            c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

def sanitize(name, maxlen=60):
    name = unicodedata.normalize("NFC", name or "")
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    # drop emoji/symbols that break some filesystems/tools
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] not in ("S",) or ch in "♡♥★☆♪")
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:maxlen].strip() or "無題"

# ---------- SHOWROOM API ----------
def sr_profile(room_id):
    r = requests.get("https://www.showroom-live.com/api/room/profile",
                     params={"room_id": room_id}, headers=UA, timeout=15)
    r.raise_for_status()
    return r.json()

def sr_streaming_hls(room_id):
    r = requests.get("https://www.showroom-live.com/api/live/streaming_url",
                     params={"room_id": room_id, "_": int(time.time()*1000)}, headers=UA, timeout=15)
    r.raise_for_status()
    lst = r.json().get("streaming_url_list", [])
    hls = [x for x in lst if x.get("type") == "hls"]
    for pref in ("original", "Automatic", "Medium", "low"):
        for x in hls:
            if pref.lower() in (x.get("label") or "").lower():
                return x["url"]
    return hls[0]["url"] if hls else None

def resolve_room(url_or_key):
    s = url_or_key.strip()
    m = re.search(r"showroom-live\.com/(?:r/)?([A-Za-z0-9_\-]+)", s)
    key = m.group(1) if m else s.strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
        raise HTTPException(400, "SHOWROOMのURLまたはルームIDを入力してください")
    r = requests.get(f"https://www.showroom-live.com/{key}", headers=UA, timeout=20)
    if r.status_code != 200:
        raise HTTPException(404, "ルームが見つかりませんでした")
    m2 = re.search(r"room_id[\"'=:\s]+(\d+)", r.text)
    if not m2:
        raise HTTPException(502, "room_idを取得できませんでした")
    room_id = int(m2.group(1))
    prof = sr_profile(room_id)
    return room_id, prof.get("room_url_key") or key, prof

# ---------- Recording ----------
def parts_dir(recording_id):
    d = SAVE_DIR / ".parts" / str(recording_id)
    d.mkdir(parents=True, exist_ok=True)
    return d

def run_ffmpeg_record(hls_url, out_path, room_id):
    cmd = ["ffmpeg", "-y", "-rw_timeout", "15000000", "-i", hls_url,
           "-c", "copy", "-f", "mpegts", str(out_path)]
    tech.info("[ffmpeg] start room_id=%s out=%s", room_id, out_path.name)
    started = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    with active_lock:
        if room_id in active:
            active[room_id]["proc"] = proc
    tail = []
    try:
        for line in proc.stderr:
            line = line.rstrip()
            if line:
                tail.append(line)
                tail = tail[-15:]
    except Exception:
        pass
    proc.wait()
    size = out_path.stat().st_size if out_path.exists() else 0
    tech.info("[ffmpeg] exit room_id=%s rc=%s elapsed=%.0fs size=%.1fMB",
              room_id, proc.returncode, time.time() - started, size / 1024 / 1024)
    if proc.returncode != 0:
        for line in tail:
            tech.warning("[ffmpeg] %s", line)
    return proc.returncode

def probe_duration(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
        return float(json.loads(r.stdout)["format"]["duration"])
    except Exception:
        return None

def finalize_recording(recording_id):
    with db() as c:
        rec = c.execute("SELECT r.*, rm.display_name, rm.room_url_key FROM recordings r JOIN rooms rm ON rm.id=r.room_pk WHERE r.id=?",
                        (recording_id,)).fetchone()
    if not rec:
        return
    pdir = parts_dir(recording_id)
    parts = sorted(pdir.glob("part*.ts"))
    parts = [p for p in parts if p.stat().st_size > 10240]
    ended = now_iso()
    tech.info("[finalize] recording_id=%s parts=%d", recording_id, len(parts))
    if not parts:
        with db_lock, db() as c:
            c.execute("UPDATE recordings SET status='failed', ended_at=?, error=? WHERE id=?",
                      (ended, "録画データがありませんでした", recording_id))
        add_event("recording_failed", f"録画に失敗しました：{rec['display_name']}（データなし）", rec["room_pk"])
        shutil.rmtree(pdir, ignore_errors=True)
        return
    started = parse_iso(rec["started_at"])
    folder = SAVE_DIR / sanitize(rec["display_name"], 40)
    folder.mkdir(parents=True, exist_ok=True)
    raw_title = (rec["title"] or "").strip()
    core = re.sub(r'[（(].*?[）)]', '', rec['display_name']).strip()
    if raw_title and not (core and core in raw_title):
        base = f"{started:%Y.%m.%d}_{sanitize(rec['display_name'],30)}_{sanitize(raw_title,50)}_{started:%H%M}"
    else:
        base = f"{started:%Y.%m.%d}_{sanitize(rec['display_name'],30)}_{started:%H%M}"
    out = folder / f"{base}.mp4"
    n = 2
    while out.exists():
        out = folder / f"{base}_{n}.mp4"; n += 1
    tmp_out = pdir / "merged.mp4"
    ok = False
    if len(parts) == 1:
        r = subprocess.run(["ffmpeg", "-y", "-i", str(parts[0]), "-c", "copy",
                            "-movflags", "+faststart", str(tmp_out)],
                           capture_output=True, timeout=3600)
        ok = r.returncode == 0 and tmp_out.exists()
        tech.info("[finalize] remux rc=%s ok=%s", r.returncode, ok)
        if not ok:
            tech.warning("[finalize] ffmpeg stderr: %s", r.stderr.decode(errors="ignore")[-500:])
    else:
        listfile = pdir / "concat.txt"
        listfile.write_text("".join(f"file '{p}'\n" for p in parts))
        r = subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
                            "-c", "copy", "-movflags", "+faststart", str(tmp_out)],
                           capture_output=True, timeout=3600)
        ok = r.returncode == 0 and tmp_out.exists()
        tech.info("[finalize] concat-copy rc=%s ok=%s", r.returncode, ok)
        if not ok:
            tech.warning("[finalize] ffmpeg stderr: %s", r.stderr.decode(errors="ignore")[-500:])
        if not ok:  # fallback: re-encode concat
            inputs = []
            for p in parts:
                inputs += ["-i", str(p)]
            filt = "".join(f"[{i}:v][{i}:a]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=1[v][a]"
            r = subprocess.run(["ffmpeg", "-y", *inputs, "-filter_complex", filt,
                                "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast",
                                "-c:a", "aac", str(tmp_out)], capture_output=True, timeout=7200)
            ok = r.returncode == 0 and tmp_out.exists()
            tech.info("[finalize] concat-reencode rc=%s ok=%s", r.returncode, ok)
    if not ok or probe_duration(tmp_out) is None:
        with db_lock, db() as c:
            c.execute("UPDATE recordings SET status='failed', ended_at=?, error=? WHERE id=?",
                      (ended, "結合・mp4化に失敗しました（細切れファイルは保持）", recording_id))
        add_event("recording_failed", f"録画の結合に失敗しました：{rec['display_name']} {rec['title'] or ''}", rec["room_pk"])
        return
    tech.info("[finalize] done recording_id=%s out=%s", recording_id, out.name)
    shutil.move(str(tmp_out), str(out))
    duration = probe_duration(out)
    # thumbnail
    try:
        subprocess.run(["ffmpeg", "-y", "-ss", "5", "-i", str(out), "-frames:v", "1",
                        "-vf", "scale=480:-1", str(DATA_DIR / "thumbs" / f"{recording_id}.jpg")],
                       capture_output=True, timeout=60)
    except Exception:
        pass
    upload_at = (datetime.now(JST) + timedelta(hours=UPLOAD_DELAY_HOURS)).isoformat(timespec="seconds")
    with db_lock, db() as c:
        c.execute("""UPDATE recordings SET status='completed', ended_at=?, file_path=?, file_size=?,
                     duration_sec=?, parts_count=?, upload_at=? WHERE id=?""",
                  (ended, str(out), out.stat().st_size, duration, len(parts), upload_at, recording_id))
    shutil.rmtree(pdir, ignore_errors=True)
    mins = int((duration or 0) // 60)
    add_event("recording_completed",
              f"録画が完了しました：{rec['display_name']}「{rec['title'] or ''}」約{mins}分・{out.stat().st_size/1024/1024:.0f}MB。順次YouTubeへアップロードします。", rec["room_pk"])

def record_session(room_pk, room_id, live_id, title):
    with db_lock, db() as c:
        cur = c.execute("""INSERT INTO recordings(room_pk,live_id,title,status,started_at,created_at)
                           VALUES(?,?,?,'recording',?,?)""",
                        (room_pk, live_id, title, now_iso(), now_iso()))
        recording_id = cur.lastrowid
    with active_lock:
        active[room_id] = {"recording_id": recording_id, "proc": None, "stop": False}
    with db() as c:
        room = c.execute("SELECT display_name FROM rooms WHERE id=?", (room_pk,)).fetchone()
    tech.info("[record] session start recording_id=%s room_id=%s live_id=%s title=%r",
              recording_id, room_id, live_id, title)
    add_event("recording_started", f"録画を開始しました：{room['display_name']}「{title or ''}」", room_pk)
    part_no = 0
    reconnects = 0
    try:
        while True:
            with active_lock:
                stopped = active.get(room_id, {}).get("stop", False)
            if stopped:
                break
            try:
                hls = sr_streaming_hls(room_id)
            except Exception as e:
                tech.warning("[record] streaming_url failed room_id=%s: %s", room_id, e)
                hls = None
            if hls:
                part_no += 1
                out = parts_dir(recording_id) / f"part{part_no:03d}.ts"
                run_ffmpeg_record(hls, out, room_id)
                if out.exists() and out.stat().st_size <= 10240:
                    tech.warning("[record] part too small, discarded: %s (%d bytes)",
                                 out.name, out.stat().st_size)
                    out.unlink(missing_ok=True)
                    part_no -= 1
            with active_lock:
                stopped = active.get(room_id, {}).get("stop", False)
            if stopped:
                break
            # grace period: wait up to 5 min for the live to resume (same session)
            resumed = False
            deadline = time.time() + GRACE_SECONDS
            while time.time() < deadline:
                with active_lock:
                    if active.get(room_id, {}).get("stop"):
                        break
                try:
                    prof = sr_profile(room_id)
                except Exception:
                    prof = {}
                if prof.get("is_onlive"):
                    resumed = True
                    break
                time.sleep(10)
            if not resumed:
                tech.info("[record] live ended (grace %ds expired) recording_id=%s parts=%d",
                          GRACE_SECONDS, recording_id, part_no)
                break
            reconnects += 1
            tech.info("[record] resumed within grace, reconnect #%d recording_id=%s",
                      reconnects, recording_id)
            with db_lock, db() as c:
                c.execute("UPDATE recordings SET reconnects=? WHERE id=?", (reconnects, recording_id))
            time.sleep(3)
    except Exception as e:
        tech.exception("[record] session error recording_id=%s", recording_id)
        with db_lock, db() as c:
            c.execute("UPDATE recordings SET error=? WHERE id=?", (str(e), recording_id))
    finally:
        with active_lock:
            active.pop(room_id, None)
    finalize_recording(recording_id)

_backoff_until = [0.0]  # epoch; watcher pauses profile checks until then after 403s
_backoff_level = [0]
_backoff_last_raise = [0.0]

def _check_room(room):
    try:
        prof = sr_profile(room["room_id"])
    except Exception as e:
        if "403" in str(e):
            if time.time() - _backoff_last_raise[0] > 10:
                _backoff_level[0] = min(_backoff_level[0] + 1, 5)
                _backoff_last_raise[0] = time.time()
            wait = min(30 * (2 ** (_backoff_level[0] - 1)), 480)
            _backoff_until[0] = max(_backoff_until[0], time.time() + wait)
            tech.warning("[watcher] 403 room_id=%s backoff level=%s wait=%ss",
                         room["room_id"], _backoff_level[0], wait)
        else:
            tech.warning("[watcher] profile failed room_id=%s: %s", room["room_id"], e)
        return
    if _backoff_level[0]:
        _backoff_level[0] = max(0, _backoff_level[0] - 1)
    is_onlive = 1 if prof.get("is_onlive") else 0
    live_id = prof.get("live_id")
    if True:
        with db_lock, db() as c:
            c.execute("""UPDATE rooms SET is_onlive=?, live_id=?, last_checked_at=?,
                         avatar_url=COALESCE(?,avatar_url),
                         last_live_at=CASE WHEN ? THEN ? ELSE last_live_at END WHERE id=?""",
                      (is_onlive, live_id, now_iso(), prof.get("image") or prof.get("avatar_url"),
                       is_onlive, now_iso(), room["id"]))
    with active_lock:
        already = room["room_id"] in active
    if is_onlive != room["is_onlive"]:
        tech.info("[watcher] %s room_id=%s live_id=%s",
                  "ONLIVE" if is_onlive else "OFFLINE", room["room_id"], live_id)
    if is_onlive and not already and live_id != room["suppressed_live_id"]:
        title = prof.get("room_name") or prof.get("main_name") or ""
        t = threading.Thread(target=record_session,
                             args=(room["id"], room["room_id"], live_id, title), daemon=True)
        t.start()

def watcher():
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=16)
    while True:
        started = time.time()
        try:
            with db() as c:
                rooms = c.execute("SELECT * FROM rooms WHERE enabled=1").fetchall()
            if rooms and time.time() >= _backoff_until[0]:
                list(pool.map(_check_room, rooms))
            elif rooms:
                tech.info("[watcher] backoff中 あと%.0f秒", _backoff_until[0] - time.time())
        except Exception:
            tech.exception("[watcher] loop error")
        elapsed = time.time() - started
        try:
            interval = max(3, min(300, int(get_setting("check_interval") or CHECK_INTERVAL)))
        except Exception:
            interval = CHECK_INTERVAL
        time.sleep(max(0.2, interval - elapsed))

# ---------- YouTube ----------
YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube"

def yt_access_token():
    cid, secret, refresh = get_setting("yt_client_id"), get_setting("yt_client_secret"), get_setting("yt_refresh_token")
    if not (cid and secret and refresh):
        return None
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": cid, "client_secret": secret, "refresh_token": refresh,
        "grant_type": "refresh_token"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"YouTube認証エラー: {r.text[:200]}")
    return r.json()["access_token"]

def yt_headers(token):
    return {"Authorization": f"Bearer {token}"}

def yt_ensure_playlist(token, room):
    if room["playlist_id"]:
        return room["playlist_id"]
    r = requests.post("https://www.googleapis.com/youtube/v3/playlists",
                      params={"part": "snippet,status"}, headers=yt_headers(token),
                      json={"snippet": {"title": f"SHOWROOM {room['display_name']}",
                                        "description": "Showroom録画くん 自動保存"},
                            "status": {"privacyStatus": "unlisted"}}, timeout=30)
    if r.status_code not in (200, 201):
        return None
    pid = r.json()["id"]
    with db_lock, db() as c:
        c.execute("UPDATE rooms SET playlist_id=? WHERE id=?", (pid, room["id"]))
    return pid

def yt_upload(rec, room):
    tech.info("[upload] start recording_id=%s file=%s", rec["id"], rec["file_path"])
    token = yt_access_token()
    if not token:
        raise RuntimeError("YouTube未連携")
    path = Path(rec["file_path"])
    started, ended = parse_iso(rec["started_at"]), parse_iso(rec["ended_at"])
    stream_title = (rec['title'] or '').strip()
    core = re.sub(r'[（(].*?[）)]', '', room['display_name']).strip()
    if not stream_title or (core and core in stream_title):
        title = f"{started:%Y.%m.%d} {room['display_name']} {started:%H:%M}"[:100]
    else:
        title = f"{started:%Y.%m.%d} {room['display_name']} {stream_title} {started:%H:%M}"[:100]
    desc = (f"SHOWROOM配信の自動録画（Showroom録画くん）\n\n"
            f"配信者: {room['display_name']}\n"
            f"ルーム: https://www.showroom-live.com/{room['room_url_key']}\n"
            f"配信タイトル: {rec['title'] or ''}\n"
            f"録画開始: {started:%Y-%m-%d %H:%M} JST\n"
            f"録画終了: {ended:%Y-%m-%d %H:%M} JST\n" if ended else
            f"SHOWROOM配信の自動録画（Showroom録画くん）\n\n配信者: {room['display_name']}\n")
    if rec["reconnects"]:
        desc += f"切断・再接続: {rec['reconnects']}回（結合済み）\n"
    meta = {"snippet": {"title": title, "description": desc[:4900], "categoryId": "24"},
            "status": {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False}}
    size = path.stat().st_size
    r = requests.post("https://www.googleapis.com/upload/youtube/v3/videos",
                      params={"uploadType": "resumable", "part": "snippet,status"},
                      headers={**yt_headers(token), "Content-Type": "application/json",
                               "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"},
                      json=meta, timeout=60)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"アップロード開始エラー {r.status_code}: {r.text[:200]}")
    session_url = r.headers["Location"]
    video_id = None
    chunk = 8 * 1024 * 1024
    with open(path, "rb") as f:
        offset = 0
        while offset < size:
            data = f.read(chunk)
            for attempt in range(5):
                try:
                    r = requests.put(session_url, data=data, headers={
                        "Content-Length": str(len(data)),
                        "Content-Range": f"bytes {offset}-{offset+len(data)-1}/{size}"}, timeout=600)
                    break
                except requests.RequestException:
                    if attempt == 4:
                        raise
                    time.sleep(10 * (attempt + 1))
            if r.status_code in (200, 201):
                video_id = r.json()["id"]
                break
            if r.status_code != 308:
                raise RuntimeError(f"アップロードエラー {r.status_code}: {r.text[:200]}")
            offset += len(data)
            with db_lock, db() as c:
                c.execute("UPDATE recordings SET upload_error=? WHERE id=?",
                          (f"アップロード中 {offset*100//size}%", rec["id"]))
    if not video_id:
        raise RuntimeError("動画IDを取得できませんでした")
    # wait for processing, verify privacy
    for _ in range(120):
        time.sleep(30)
        token = yt_access_token()
        r = requests.get("https://www.googleapis.com/youtube/v3/videos",
                         params={"part": "status,processingDetails", "id": video_id},
                         headers=yt_headers(token), timeout=30)
        items = r.json().get("items", [])
        if not items:
            continue
        st = items[0].get("status", {})
        if st.get("uploadStatus") == "rejected":
            raise RuntimeError(f"YouTubeで拒否されました: {st.get('rejectionReason','')}")
        if st.get("uploadStatus") == "processed":
            if st.get("privacyStatus") != "unlisted":
                requests.put("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": "status"}, headers=yt_headers(token),
                             json={"id": video_id, "status": {"privacyStatus": "unlisted",
                                   "selfDeclaredMadeForKids": False}}, timeout=30)
            break
    else:
        raise RuntimeError("YouTube処理完了を確認できませんでした")
    # playlist
    try:
        pid = yt_ensure_playlist(token, room)
        if pid:
            requests.post("https://www.googleapis.com/youtube/v3/playlistItems",
                          params={"part": "snippet"}, headers=yt_headers(token),
                          json={"snippet": {"playlistId": pid,
                                            "resourceId": {"kind": "youtube#video", "videoId": video_id}}},
                          timeout=30)
    except Exception:
        pass
    return video_id

def upload_worker():
    while True:
        try:
            if get_setting("yt_refresh_token"):
                with db() as c:
                    rows = c.execute("""SELECT r.*, rm.display_name, rm.room_url_key, rm.playlist_id, rm.id AS room_pk2
                                        FROM recordings r JOIN rooms rm ON rm.id=r.room_pk
                                        WHERE r.status='completed' AND r.upload_status IN ('pending','failed')
                                        AND r.upload_at IS NOT NULL AND r.upload_at<=?
                                        ORDER BY r.upload_at LIMIT 1""", (now_iso(),)).fetchall()
                for rec in rows:
                    room = {"id": rec["room_pk2"], "display_name": rec["display_name"],
                            "room_url_key": rec["room_url_key"], "playlist_id": rec["playlist_id"]}
                    with db_lock, db() as c:
                        c.execute("UPDATE recordings SET upload_status='uploading', upload_error=NULL WHERE id=?", (rec["id"],))
                    try:
                        video_id = yt_upload(rec, room)
                        url = f"https://youtu.be/{video_id}"
                        with db_lock, db() as c:
                            c.execute("""UPDATE recordings SET upload_status='uploaded', youtube_video_id=?,
                                         youtube_url=?, upload_error=NULL WHERE id=?""", (video_id, url, rec["id"]))
                        # delete local file after confirmed upload
                        try:
                            if rec["file_path"]:
                                Path(rec["file_path"]).unlink(missing_ok=True)
                        except Exception:
                            pass
                        add_event("upload_completed",
                                  f"YouTubeへアップロードしました（限定公開）：{room['display_name']}「{rec['title'] or ''}」 {url} ローカルファイルは削除しました。", room["id"])
                    except Exception as e:
                        with db_lock, db() as c:
                            c.execute("""UPDATE recordings SET upload_status='failed', upload_error=?,
                                         upload_at=? WHERE id=?""",
                                      (str(e)[:300], (datetime.now(JST)+timedelta(hours=1)).isoformat(timespec="seconds"), rec["id"]))
                        add_event("upload_failed",
                                  f"YouTubeアップロードに失敗しました：{room['display_name']}「{rec['title'] or ''}」 {str(e)[:150]} 1時間後に再試行します。ローカルファイルは保持しています。", room["id"])
        except Exception:
            pass
        time.sleep(60)

def recover_orphans():
    # uploads interrupted by a restart go back to pending so the worker retries
    with db_lock, db() as c:
        cur = c.execute("UPDATE recordings SET upload_status='pending' WHERE upload_status='uploading'")
        if cur.rowcount:
            tech.warning("[upload] reset %d interrupted upload(s) to pending", cur.rowcount)
    with db() as c:
        rows = c.execute("SELECT id FROM recordings WHERE status='recording'").fetchall()
    for row in rows:
        threading.Thread(target=finalize_recording, args=(row["id"],), daemon=True).start()

# ---------- API ----------
class RoomIn(BaseModel):
    url: str
    display_name: str | None = None

class RoomPatch(BaseModel):
    display_name: str | None = None
    enabled: bool | None = None
    notify_start: bool | None = None
    notify_completed: bool | None = None
    notify_failed: bool | None = None
    notify_upload: bool | None = None

class YtCredIn(BaseModel):
    client_id: str
    client_secret: str

class YtCodeIn(BaseModel):
    code: str

@app.get("/api/dashboard")
def dashboard():
    with db() as c:
        rooms = [dict(r) for r in c.execute("SELECT * FROM rooms ORDER BY created_at").fetchall()]
        recs = [dict(r) for r in c.execute(
            """SELECT r.*, COALESCE(rm.display_name, '(削除済みユーザー)') AS display_name
               FROM recordings r LEFT JOIN rooms rm ON rm.id=r.room_pk
               ORDER BY r.id DESC LIMIT 50""").fetchall()]
    total_size = 0
    for p in SAVE_DIR.rglob("*.mp4"):
        try:
            total_size += p.stat().st_size
        except Exception:
            pass
    with active_lock:
        active_ids = {v["recording_id"] for v in active.values()}
    return {"rooms": rooms, "recordings": recs, "nas_used_bytes": total_size,
            "active_recording_ids": list(active_ids),
            "youtube_connected": bool(get_setting("yt_refresh_token")),
            "youtube_channel": get_setting("yt_channel_title"),
            "check_interval": int(get_setting("check_interval") or CHECK_INTERVAL)}

@app.post("/api/rooms")
def create_room(body: RoomIn):
    room_id, key, prof = resolve_room(body.url)
    name = (body.display_name or "").strip() or sanitize(prof.get("main_name") or prof.get("room_name") or key, 30)
    with db_lock, db() as c:
        exists = c.execute("SELECT id FROM rooms WHERE room_id=?", (room_id,)).fetchone()
        if exists:
            raise HTTPException(409, "すでに登録されています")
        cur = c.execute("""INSERT INTO rooms(room_id,room_url_key,display_name,avatar_url,is_onlive,live_id,created_at)
                           VALUES(?,?,?,?,?,?,?)""",
                        (room_id, key, name, prof.get("image"), 1 if prof.get("is_onlive") else 0,
                         prof.get("live_id"), now_iso()))
        rid = cur.lastrowid
    return {"id": rid, "display_name": name, "room_url_key": key}

@app.patch("/api/rooms/{room_pk}")
def patch_room(room_pk: int, body: RoomPatch):
    with db_lock, db() as c:
        if body.display_name is not None:
            c.execute("UPDATE rooms SET display_name=? WHERE id=?", (body.display_name.strip(), room_pk))
        if body.enabled is not None:
            c.execute("UPDATE rooms SET enabled=? WHERE id=?", (1 if body.enabled else 0, room_pk))
        for col in ("notify_start","notify_completed","notify_failed","notify_upload"):
            v = getattr(body, col)
            if v is not None:
                c.execute(f"UPDATE rooms SET {col}=? WHERE id=?", (1 if v else 0, room_pk))
    return {"ok": True}

@app.delete("/api/rooms/{room_pk}")
def delete_room(room_pk: int):
    with db_lock, db() as c:
        c.execute("DELETE FROM rooms WHERE id=?", (room_pk,))
    return {"ok": True}

@app.post("/api/recordings/{recording_id}/stop")
def stop_recording(recording_id: int):
    with db() as c:
        rec = c.execute("SELECT r.*, rm.room_id FROM recordings r JOIN rooms rm ON rm.id=r.room_pk WHERE r.id=?",
                        (recording_id,)).fetchone()
    if not rec:
        raise HTTPException(404, "見つかりません")
    with active_lock:
        entry = active.get(rec["room_id"])
        if entry:
            entry["stop"] = True
            proc = entry.get("proc")
        else:
            proc = None
    with db_lock, db() as c:
        c.execute("UPDATE rooms SET suppressed_live_id=? WHERE id=?", (rec["live_id"], rec["room_pk"]))
    if proc and proc.poll() is None:
        proc.terminate()
    return {"ok": True}

@app.post("/api/recordings/{recording_id}/upload-now")
def upload_now(recording_id: int):
    with db_lock, db() as c:
        c.execute("UPDATE recordings SET upload_status='pending', upload_at=?, upload_error=NULL WHERE id=? AND status='completed'",
                  (now_iso(), recording_id))
    return {"ok": True}

@app.post("/api/recordings/{recording_id}/upload-cancel")
def upload_cancel(recording_id: int):
    with db_lock, db() as c:
        c.execute("UPDATE recordings SET upload_status='cancelled' WHERE id=?", (recording_id,))
    return {"ok": True}

@app.delete("/api/recordings/{recording_id}")
def delete_recording(recording_id: int):
    with db() as c:
        rec = c.execute("SELECT * FROM recordings WHERE id=?", (recording_id,)).fetchone()
    if rec and rec["file_path"]:
        Path(rec["file_path"]).unlink(missing_ok=True)
    with db_lock, db() as c:
        c.execute("DELETE FROM recordings WHERE id=?", (recording_id,))
    return {"ok": True}

@app.get("/api/recordings/{recording_id}/thumb")
def thumb(recording_id: int):
    p = DATA_DIR / "thumbs" / f"{recording_id}.jpg"
    if not p.exists():
        raise HTTPException(404, "no thumb")
    return FileResponse(p, media_type="image/jpeg")

@app.get("/api/recordings/{recording_id}/media")
def media(recording_id: int):
    with db() as c:
        rec = c.execute("SELECT file_path FROM recordings WHERE id=?", (recording_id,)).fetchone()
    if not rec or not rec["file_path"] or not Path(rec["file_path"]).exists():
        raise HTTPException(404, "ファイルが見つかりません（移動または削除されています）")
    return FileResponse(rec["file_path"], media_type="video/mp4")

@app.get("/api/logs")
def logs(limit: int = 100):
    with db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
    return {"logs": rows}

@app.get("/api/techlogs")
def techlogs(limit: int = 300):
    path = DATA_DIR / "app.log"
    if not path.exists():
        return {"lines": []}
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    return {"lines": lines[-limit:]}

@app.get("/api/stats")
def stats():
    with db() as c:
        per_room = [dict(r) for r in c.execute(
            """SELECT rm.display_name, COUNT(r.id) AS count,
                      COALESCE(SUM(r.duration_sec),0) AS duration_sec,
                      COALESCE(SUM(r.file_size),0) AS file_size,
                      SUM(CASE WHEN r.upload_status='uploaded' THEN 1 ELSE 0 END) AS uploaded
               FROM rooms rm LEFT JOIN recordings r ON r.room_pk=rm.id AND r.status='completed'
               GROUP BY rm.id ORDER BY count DESC""").fetchall()]
        daily = [dict(r) for r in c.execute(
            """SELECT substr(started_at,1,10) AS day, COUNT(*) AS count,
                      COALESCE(SUM(duration_sec),0) AS duration_sec
               FROM recordings WHERE status='completed'
               AND started_at >= date('now','-29 days')
               GROUP BY day ORDER BY day""").fetchall()]
    return {"per_room": per_room, "daily": daily}

@app.get("/api/events")
def events(since_id: int = 0):
    with db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM events WHERE id>? ORDER BY id LIMIT 50", (since_id,)).fetchall()]
        max_id = c.execute("SELECT COALESCE(MAX(id),0) m FROM events").fetchone()["m"]
    return {"events": rows, "max_id": max_id}

@app.get("/api/settings")
def get_settings():
    try:
        interval = int(get_setting("check_interval") or CHECK_INTERVAL)
    except Exception:
        interval = CHECK_INTERVAL
    return {"check_interval": interval}

class SettingsIn(BaseModel):
    check_interval: int

@app.post("/api/settings")
def post_settings(body: SettingsIn):
    interval = max(3, min(300, body.check_interval))
    set_setting("check_interval", str(interval))
    tech.info("[app] check_interval set to %ds", interval)
    return {"check_interval": interval}

# Live watch (HLS + comments)
@app.get("/api/live/info")
def live_info(url: str = "", room_id: int = 0):
    if room_id:
        prof = sr_profile(room_id)
        key = prof.get("room_url_key")
    elif url:
        room_id, key, prof = resolve_room(url)
    else:
        raise HTTPException(400, "URLまたはroom_idを指定してください")
    streams = []
    if prof.get("is_onlive"):
        r = requests.get("https://www.showroom-live.com/api/live/streaming_url",
                         params={"room_id": room_id, "_": int(time.time()*1000)}, headers=UA, timeout=15)
        r.raise_for_status()
        for x in r.json().get("streaming_url_list", []):
            if x.get("type") in ("hls", "hls_all"):
                streams.append({"label": x.get("label"), "url": x.get("url")})
    return {"room_id": room_id, "room_url_key": key,
            "room_name": prof.get("room_name"), "main_name": prof.get("main_name"),
            "is_onlive": bool(prof.get("is_onlive")), "live_id": prof.get("live_id"),
            "image_url": prof.get("image_url") or prof.get("room_image_url"),
            "streams": streams}

@app.get("/api/live/comments")
def live_comments(room_id: int):
    r = requests.get("https://www.showroom-live.com/api/live/comment_log",
                     params={"room_id": room_id}, headers=UA, timeout=15)
    r.raise_for_status()
    out = []
    for c in r.json().get("comment_log", []):
        out.append({"name": c.get("name"), "comment": c.get("comment"),
                    "created_at": c.get("created_at"), "user_id": c.get("user_id")})
    out.sort(key=lambda x: x["created_at"] or 0)
    return {"comments": out}

# YouTube settings
@app.get("/api/youtube/credentials")
def yt_credentials_get():
    return {"client_id": get_setting("yt_client_id") or "",
            "client_secret": get_setting("yt_client_secret") or ""}

@app.post("/api/youtube/credentials")
def yt_credentials(body: YtCredIn):
    set_setting("yt_client_id", body.client_id.strip())
    set_setting("yt_client_secret", body.client_secret.strip())
    return {"ok": True}

@app.get("/api/youtube/auth-url")
def yt_auth_url():
    cid = get_setting("yt_client_id")
    if not cid:
        raise HTTPException(400, "先にクライアントIDとシークレットを保存してください")
    from urllib.parse import urlencode
    params = {"client_id": cid, "redirect_uri": "http://localhost:3200/api/youtube/callback",
              "response_type": "code", "scope": YT_SCOPES,
              "access_type": "offline", "prompt": "consent"}
    return {"url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)}

@app.post("/api/youtube/code")
def yt_code(body: YtCodeIn):
    code = body.code.strip()
    m = re.search(r"[?&]code=([^&]+)", code)
    if m:
        from urllib.parse import unquote
        code = unquote(m.group(1))
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": get_setting("yt_client_id"), "client_secret": get_setting("yt_client_secret"),
        "code": code, "grant_type": "authorization_code",
        "redirect_uri": "http://localhost:3200/api/youtube/callback"}, timeout=30)
    if r.status_code != 200:
        raise HTTPException(400, f"認証に失敗しました: {r.text[:200]}")
    data = r.json()
    if not data.get("refresh_token"):
        raise HTTPException(400, "リフレッシュトークンを取得できませんでした。もう一度お試しください")
    set_setting("yt_refresh_token", data["refresh_token"])
    try:
        token = yt_access_token()
        r2 = requests.get("https://www.googleapis.com/youtube/v3/channels",
                          params={"part": "snippet", "mine": "true"}, headers=yt_headers(token), timeout=30)
        items = r2.json().get("items", [])
        if items:
            set_setting("yt_channel_title", items[0]["snippet"]["title"])
    except Exception:
        pass
    return {"ok": True, "channel": get_setting("yt_channel_title")}

@app.post("/api/youtube/disconnect")
def yt_disconnect():
    set_setting("yt_refresh_token", None)
    set_setting("yt_channel_title", None)
    return {"ok": True}

@app.on_event("startup")
def startup():
    tech.info("[app] startup SAVE_DIR=%s DATA_DIR=%s", SAVE_DIR, DATA_DIR)
    init_db()
    recover_orphans()
    threading.Thread(target=watcher, daemon=True).start()
    threading.Thread(target=upload_worker, daemon=True).start()

STATIC_DIR = Path(os.environ.get("STATIC_DIR", "/app/static"))
if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        f = STATIC_DIR / path
        if path and f.is_file():
            return FileResponse(f)
        return FileResponse(STATIC_DIR / "index.html")
