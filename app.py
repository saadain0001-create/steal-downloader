"""STEAL downloader - save YouTube, Instagram and Pinterest videos, audio, clips and images.

Run:  python app.py   then open http://127.0.0.1:5000
Needs: pip install flask yt-dlp   and ffmpeg on PATH.
"""
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.request
import uuid
from urllib.parse import urlparse

from flask import Flask, jsonify, request, send_file, send_from_directory
import yt_dlp
from yt_dlp.utils import download_range_func

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WORK_DIR = os.path.join(tempfile.gettempdir(), "steal-downloader")
COOKIES = os.path.join(BASE_DIR, "cookies.txt")  # optional, for login-only posts
# Optional residential proxy, e.g. http://user:pass@host:port. Only used when a site
# blocks the server ("not a bot" / login required), and never for Pinterest.
PROXY = os.environ.get("STEAL_PROXY", "").strip()
JOB_TTL = 60 * 60            # delete finished files after an hour
MAX_PARALLEL = int(os.environ.get("STEAL_MAX_PARALLEL", "3"))  # downloads at once (others wait in line)
# Small servers: cut clips at the nearest keyframe instead of re-encoding (fast, low memory,
# but the clip may start a second or two early).
FAST_CLIPS = os.environ.get("STEAL_FAST_CLIPS") == "1"
MAX_FILESIZE = 2 * 1024**3   # refuse single files over 2 GB
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# Only these sites are accepted, so nobody can point the server at other addresses.
ALLOWED_HOSTS = re.compile(
    r"(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com|instagram\.com|"
    r"pinterest\.[a-z.]{2,8}|pin\.it)$")
IMAGE_HOSTS = re.compile(r"(^|\.)(pinimg\.com|cdninstagram\.com|fbcdn\.net|ytimg\.com|ggpht\.com)$")

os.makedirs(WORK_DIR, exist_ok=True)
app = Flask(__name__, static_folder="static", static_url_path="/static")
jobs = {}
jobs_lock = threading.Lock()
slots = threading.Semaphore(MAX_PARALLEL)


# ---------------------------------------------------------------- helpers
def base_opts(use_proxy=False):
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True,
            "ignore_no_formats_error": True}  # photo pins/posts have no video
    if os.path.isfile(COOKIES):
        opts["cookiefile"] = COOKIES
    if use_proxy and PROXY:
        opts["proxy"] = PROXY
    return opts


def is_blocked(exc):
    low = str(exc).lower()
    return any(k in low for k in ("not a bot", "sign in", "login", "rate-limit", "403", "429"))


def with_proxy_fallback(url, fn):
    """Run fn(use_proxy) directly; if the site blocks us and a proxy is set, retry through it."""
    try:
        return fn(False)
    except Exception as exc:
        if PROXY and is_blocked(exc) and "pinterest" not in host_of(url) and "pin.it" not in host_of(url):
            return fn(True)
        raise


def host_of(url):
    return (urlparse(url).hostname or "").lower()


def clean_url(url):
    """Check the link is from a supported site and expand pin.it short links."""
    url = (url or "").strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    host = host_of(url)
    if not ALLOWED_HOSTS.search(host):
        raise ValueError("Only YouTube, Instagram and Pinterest links are supported.")
    if host.endswith("pin.it"):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            url = resp.geturl()
        if not ALLOWED_HOSTS.search(host_of(url)):
            raise ValueError("That short link doesn't lead to a Pinterest pin.")
        url = url.split("?")[0]
    return url


def parse_time(value):
    """Accept '90', '1:30', '01:02:03' or '1:30.5' and return seconds."""
    if value is None or str(value).strip() == "":
        return None
    parts = str(value).strip().split(":")
    if len(parts) > 3 or not all(re.fullmatch(r"\d+(\.\d+)?", p) for p in parts):
        raise ValueError(f"Bad time: {value}")
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + float(p)
    return seconds


def friendly_error(exc):
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).replace("ERROR: ", "")
    low = msg.lower()
    if "login" in low or "rate-limit" in low or "cookies" in low or "sign in" in low:
        return "This post needs a logged-in session, so it can't be downloaded right now."
    if "unsupported url" in low:
        return "That link isn't supported. Paste a YouTube, Instagram or Pinterest link."
    if "private" in low:
        return "This post is private."
    if "larger than max-filesize" in low or "file is larger" in low:
        return "That file is over 2 GB. Pick a lower quality or a shorter clip."
    return msg.split("\n")[0][:300]


def extract(url, use_proxy=None):
    def go(proxy):
        with yt_dlp.YoutubeDL(base_opts(proxy)) as ydl:
            return ydl.extract_info(url, download=False)
    data = go(use_proxy) if use_proxy is not None else with_proxy_fallback(url, go)
    if data.get("_type") == "playlist" and data.get("entries"):
        data = next(e for e in data["entries"] if e)
    return data


def best_image(data):
    thumbs = [t for t in data.get("thumbnails") or [] if t.get("url")]
    if not thumbs:
        return data.get("thumbnail")
    originals = [t for t in thumbs if "/originals/" in t["url"]]
    if originals:
        return originals[-1]["url"]
    return max(thumbs, key=lambda t: (t.get("width") or 0, t.get("preference") or 0))["url"]


def has_video(data):
    return bool(data.get("formats") or data.get("url"))


def platform_name(data, url):
    key = (data.get("extractor_key") or "").lower()
    host = host_of(url)
    for name in ("youtube", "instagram", "pinterest"):
        if name in key or name in host:
            return name.capitalize()
    return data.get("extractor_key", "")


def cleanup_old_jobs():
    now = time.time()
    with jobs_lock:
        for jid in [j for j, v in jobs.items() if now - v["created"] > JOB_TTL]:
            shutil.rmtree(jobs[jid]["dir"], ignore_errors=True)
            jobs.pop(jid, None)


# ---------------------------------------------------------------- routes
@app.after_request
def allow_extension(resp):
    """Let the STEAL Chrome extension (and the installed phone app) call the API."""
    origin = request.headers.get("Origin", "")
    if origin.startswith(("chrome-extension://", "moz-extension://")):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


@app.route("/api/<path:_any>", methods=["OPTIONS"])
def preflight(_any):
    return ("", 204)


@app.route("/")
def index():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "manifest.webmanifest",
                               mimetype="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(os.path.join(BASE_DIR, "static"), "sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/api/ping")
def ping():
    return jsonify(app="steal", ok=True)


@app.post("/api/info")
def info():
    try:
        url = clean_url((request.json or {}).get("url"))
        with slots:  # on small servers, lookups wait their turn too, to stay within memory
            data = extract(url)
    except Exception as exc:  # yt-dlp raises many types
        return jsonify(error=friendly_error(exc)), 400

    video = has_video(data)
    if not video and platform_name(data, url) == "Youtube":
        return jsonify(error="YouTube didn't return any video for this link. Try again in a minute."), 400
    title = data.get("title") or ""
    if not video and (not title or re.fullmatch(r"Pinterest video #\d+", title)):
        title = data.get("description") or "Pinterest image"
    # "720p" means the short side, so vertical reels/pins are labelled correctly too.
    heights = sorted({min(f["height"], f.get("width") or f["height"]) for f in data.get("formats") or []
                      if f.get("height") and f.get("vcodec") not in (None, "none")}, reverse=True)
    return jsonify(
        title=title[:200] or "Untitled",
        uploader=data.get("uploader") or data.get("channel") or "",
        thumbnail=best_image(data),
        duration=data.get("duration") or 0,
        platform=platform_name(data, url),
        webpage_url=data.get("webpage_url") or url,
        heights=heights,
        kind="video" if video else "image",
    )


def save_image(data, job, use_proxy=False):
    img_url = best_image(data)
    if not img_url or not IMAGE_HOSTS.search(host_of(img_url)):
        raise RuntimeError("Couldn't find an image in this post.")
    req = urllib.request.Request(img_url, headers={"User-Agent": UA, "Referer": data.get("webpage_url", "")})
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))
              if use_proxy and PROXY else urllib.request.build_opener())
    with opener.open(req, timeout=30) as resp:
        ctype = resp.headers.get("Content-Type", "")
        ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(ctype.split(";")[0], "jpg")
        title = re.sub(r"^Pinterest video #\d+$", "Pinterest image", data.get("title") or "image")
        name = re.sub(r'[\\/:*?"<>|\n\r\t]+', " ", title)[:80].strip() or "image"
        path = os.path.join(job["dir"], f"{name} [{data.get('id', 'img')}].{ext}")
        with open(path, "wb") as fh:
            shutil.copyfileobj(resp, fh)
    return os.path.basename(path)


def run_job(jid, url, mode, quality, audio_format, start, end):
    job = jobs[jid]
    with slots:
        _run_job(job, url, mode, quality, audio_format, start, end)


def _run_job(job, url, mode, quality, audio_format, start, end):
    def on_progress(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            job.update(status="downloading",
                       percent=round(done / total * 100, 1) if total else None,
                       speed=d.get("speed"), eta=d.get("eta"))
        elif d["status"] == "finished":
            job.update(status="processing", percent=100)

    def on_post(d):
        if d["status"] == "started":
            job.update(status="processing")

    job.update(status="downloading")
    try:
        if mode == "image":
            job.update(file=with_proxy_fallback(url, lambda p: save_image(extract(url, p), job, p)),
                       status="done", percent=100)
            return
        with_proxy_fallback(url, lambda p: _download(job, url, mode, quality, audio_format, start, end,
                                                     on_progress, on_post, p))
        files = [f for f in os.listdir(job["dir"])
                 if not f.endswith((".part", ".ytdl")) and ".temp." not in f]
        if not files:
            raise RuntimeError("Download finished but no file was produced.")
        files.sort(key=lambda f: os.path.getsize(os.path.join(job["dir"], f)), reverse=True)
        job.update(status="done", percent=100, file=files[0])
    except Exception as exc:
        job.update(status="error", error=friendly_error(exc))


def _download(job, url, mode, quality, audio_format, start, end, on_progress, on_post, use_proxy):
    for f in os.listdir(job["dir"]):  # clear leftovers from a blocked first try
        os.remove(os.path.join(job["dir"], f))
    opts = base_opts(use_proxy)
    opts.update(
        outtmpl=os.path.join(job["dir"], "%(title).80B [%(id)s].%(ext)s"),
        progress_hooks=[on_progress],
        postprocessor_hooks=[on_post],
        windowsfilenames=True,
        max_filesize=MAX_FILESIZE,
        ignore_no_formats_error=False,
    )
    want_audio = mode == "audio" or (mode == "clip" and audio_format != "video")
    if want_audio:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": audio_format if audio_format in ("mp3", "m4a", "wav") else "mp3",
            "preferredquality": "320" if audio_format == "mp3" else "0",
        }]
    else:
        # Highest resolution up to the cap; at equal resolution prefer H.264/AAC,
        # which plays everywhere (AV1/VP9 don't open in some default players).
        opts["format"] = "bv*+ba/b"
        opts["format_sort"] = [f"res:{quality}" if str(quality).isdigit() else "res",
                               "vcodec:h264", "acodec:m4a"]
        opts["merge_output_format"] = "mp4"
    if mode == "clip":
        opts["download_ranges"] = download_range_func(None, [(start, end)])
        opts["force_keyframes_at_cuts"] = not FAST_CLIPS

    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])


@app.post("/api/download")
def download():
    cleanup_old_jobs()
    body = request.json or {}
    mode = body.get("mode", "video")
    try:
        url = clean_url(body.get("url"))
    except Exception as exc:
        return jsonify(error=friendly_error(exc)), 400
    if mode not in ("video", "audio", "clip", "image"):
        return jsonify(error="Unknown download type."), 400

    start = end = None
    if mode == "clip":
        try:
            start, end = parse_time(body.get("start")), parse_time(body.get("end"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if start is None or end is None or end <= start:
            return jsonify(error="End time must be after start time."), 400

    jid = uuid.uuid4().hex
    with jobs_lock:
        jobs[jid] = {"status": "queued", "percent": 0, "created": time.time(),
                     "dir": tempfile.mkdtemp(dir=WORK_DIR)}
    threading.Thread(target=run_job, daemon=True, args=(
        jid, url, mode, body.get("quality", "best"),
        body.get("audio_format", "mp3"), start, end)).start()
    return jsonify(job=jid)


@app.get("/api/progress/<jid>")
def progress(jid):
    job = jobs.get(jid)
    if not job:
        return jsonify(error="Unknown job."), 404
    return jsonify({k: v for k, v in job.items() if k not in ("dir", "created")})


@app.get("/api/file/<jid>")
def get_file(jid):
    job = jobs.get(jid)
    if not job or job.get("status") != "done":
        return jsonify(error="File not ready."), 404
    return send_file(os.path.join(job["dir"], job["file"]), as_attachment=True,
                     download_name=job["file"])


if __name__ == "__main__":
    print("\n  STEAL downloader running at http://127.0.0.1:5000\n")
    app.run(host=os.environ.get("STEAL_HOST", "127.0.0.1"), port=int(os.environ.get("STEAL_PORT", "5000")),
            debug=False, threaded=True)
