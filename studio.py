"""AI video studio. Runs on GitHub Actions.  Usage: python studio.py create|publish|reject"""
import base64, datetime, json, math, os, pathlib, random, re, struct, subprocess, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request, wave
import xml.etree.ElementTree as ET

ENV = lambda k, d="": os.environ.get(k, "").strip() or d
QUEUE = pathlib.Path("queue")
GEMINI = "https://generativelanguage.googleapis.com/v1beta/interactions"
GRAPH = "https://graph.facebook.com/v25.0"
W, H, FPS = 1080, 1920, 30


def http(url, data=None, headers=None, method=None, tries=4):
    """One web request. Returns (bytes, headers). Retries busy/limit errors."""
    for n in range(tries):
        req = urllib.request.Request(url, data=data, headers={"User-Agent": "ai-studio", **(headers or {})}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return r.read(), r.headers
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:600]
            if e.code in (429, 500, 502, 503) and n < tries - 1:
                time.sleep(30 * (n + 1))
                continue
            # never print the URL query: it can hold tokens
            raise RuntimeError(f"{url.split('?')[0]} -> {e.code}: {body}") from None


def post_json(url, obj, headers=None, **kw):
    body, _ = http(url, json.dumps(obj).encode(), {"Content-Type": "application/json", **(headers or {})}, "POST", **kw)
    return json.loads(body)


def form(url, fields, **kw):
    body, _ = http(url, urllib.parse.urlencode(fields).encode(), method="POST", **kw)
    return json.loads(body)


# ---------- 1 + 2. Topic and script ----------
def gemini(payload):
    return post_json(GEMINI, payload, {"x-goog-api-key": ENV("GEMINI_API_KEY")})


def outputs(res, kind):
    return [c for s in res.get("steps", []) if s.get("type") == "model_output"
            for c in s.get("content", []) if c.get("type") == kind]


def trends():
    try:
        xml, _ = http(f"https://trends.google.com/trending/rss?geo={ENV('COUNTRY', 'IN')}", tries=1)
        return [t.text for t in ET.fromstring(xml).findall("./channel/item/title")][:20]
    except Exception:
        return []


def past_titles():
    f = QUEUE / "history.json"
    return json.loads(f.read_text()) if f.exists() else []


def write_script():
    s = {"type": "string"}
    schema = {"type": "object", "required": ["title", "description", "hashtags", "scenes"], "properties": {
        "title": s, "description": s, "hashtags": {"type": "array", "items": s},
        "scenes": {"type": "array", "items": {"type": "object", "required": ["narration", "image_prompt"],
                   "properties": {"narration": s, "image_prompt": s}}}}}
    prompt = f"""Create one original short vertical video.
Channel niche: {ENV('NICHE', 'surprising science and nature facts')}
Narration language: {ENV('LANGUAGE', 'English')}
Trending searches today (use one ONLY if it fits the niche and is safe): {trends()}
Do not repeat these past titles: {past_titles()[-60:]}
Rules:
- Exactly 6 scenes. Total narration 90 to 120 words. Scene 1 is a strong hook. The last scene gives a payoff.
- Only well-established facts. No news claims, medical or money advice, politics, or real people.
- image_prompt: in English, a vivid vertical scene, subject centred, no text, no logos, no real people.
- title under 70 characters; description 2 sentences; 5 to 8 hashtags."""
    res = gemini({"model": ENV("TEXT_MODEL", "gemini-3.8-flash"), "input": prompt,
                  "response_format": {"type": "text", "mime_type": "application/json", "schema": schema}})
    return json.loads("".join(c["text"] for c in outputs(res, "text")))


# ---------- 3. Voice ----------
def voiceover(text, path):
    res = gemini({"model": ENV("TTS_MODEL", "gemini-3.8-flash-tts"), "input": text,
                  "response_format": {"type": "audio"},
                  "generation_config": {"speech_config": [{"voice": ENV("VOICE", "Kore")}]}})
    audio = base64.b64decode(outputs(res, "audio")[-1]["data"])
    if audio[:4] == b"RIFF":
        path.write_bytes(audio)
    else:  # raw 24 kHz 16-bit mono
        with wave.open(str(path), "wb") as w:
            w.setparams((1, 2, 24000, 0, "NONE", ""))
            w.writeframes(audio)


# ---------- 4. Images ----------
def image(prompt, path):
    url = f"https://api.cloudflare.com/client/v4/accounts/{ENV('CF_ACCOUNT_ID')}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    res = post_json(url, {"prompt": prompt[:2000], "steps": 4, "seed": random.randint(1, 10**6)},
                    {"Authorization": "Bearer " + ENV("CF_API_TOKEN")})
    path.write_bytes(base64.b64decode(res["result"]["image"]))


# ---------- 5 + 6. Combine with subtitles, music, effects ----------
def music(path, seconds):
    """Original soft chord loop, so there is no copyright problem."""
    rate = 22050
    chords = [(220, 261.6, 329.6), (174.6, 220, 261.6), (196, 246.9, 293.7), (164.8, 207.7, 246.9)]
    frames = bytearray()
    for i in range(int(seconds * rate)):
        t = i / rate
        local = t % 4
        env = min(1, local / 0.6, (4 - local) / 0.6)
        v = sum(math.sin(2 * math.pi * f * t) for f in chords[int(t // 4) % 4]) / 3
        frames += struct.pack("<h", int(v * env * 12000))
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(bytes(frames))


def ass_time(t):
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def subtitles(text, seconds, path):
    words = text.split()
    groups = [" ".join(words[i:i + 4]) for i in range(0, len(words), 4)]
    total, t = sum(len(g) for g in groups), 0.0
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: S,Noto Sans,82,&H004DE3FF,&H00000000,1,1,6,2,2,90,90,520

[Events]
Format: Layer, Start, End, Style, Text
"""
    lines = []
    for g in groups:
        d = seconds * len(g) / total
        safe = re.sub(r"[{}\\]", "", g)
        lines.append(f"Dialogue: 0,{ass_time(t)},{ass_time(t + d)},S,{safe}")
        t += d
    path.write_text(head + "\n".join(lines), encoding="utf-8")


def ff(*args, cwd=None):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)], check=True, cwd=cwd)


def render(script, images, voice, out, tmp):
    with wave.open(str(voice)) as w:
        speech = w.getnframes() / w.getframerate()
    total = speech + 0.8
    weights = [len(s["narration"]) for s in script["scenes"]]
    clips, done = [], 0
    for i, (img, weight) in enumerate(zip(images, weights)):
        before = round(total * FPS * done / sum(weights))
        done += weight
        frames = max(2, round(total * FPS * done / sum(weights)) - before)
        zoom = f"1+0.12*on/{frames}" if i % 2 == 0 else f"1.12-0.12*on/{frames}"
        vf = (f"scale=1620:2880:force_original_aspect_ratio=increase,crop=1620:2880,"
              f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
              f"fade=t=in:d=0.25,format=yuv420p")
        clip = tmp / f"scene{i}.mp4"
        ff("-i", img, "-vf", vf, "-frames:v", frames, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", clip)
        clips.append(clip)
    (tmp / "list.txt").write_text("".join(f"file '{c.name}'\n" for c in clips))
    subtitles(" ".join(s["narration"] for s in script["scenes"]), speech, tmp / "subs.ass")
    own = pathlib.Path("music.mp3").resolve()
    if own.exists():
        track = ["-stream_loop", "-1", "-i", own]
    else:
        music(tmp / "music.wav", total)
        track = ["-i", "music.wav"]
    ff("-f", "concat", "-safe", "0", "-i", "list.txt", "-i", voice.resolve(), *track,
       "-filter_complex",
       "[0:v]ass=subs.ass[v];[1:a]apad[sp];[2:a]volume=0.12[m];[sp][m]amix=inputs=2:duration=longest:normalize=0[a]",
       "-map", "[v]", "-map", "[a]", "-t", f"{total:.2f}",
       "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", FPS,
       "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", out.resolve(), cwd=tmp)


def demo_assets(tmp):
    """Test mode: no keys needed. Coloured pictures and a beep instead of AI."""
    script = {"title": "Demo video", "description": "A test of the video builder.", "hashtags": ["demo"],
              "scenes": [{"narration": f"This is test scene number {i} of your video studio.", "image_prompt": ""} for i in range(1, 4)]}
    images = []
    for i, colour in enumerate(["teal", "purple", "orange"]):
        images.append(tmp / f"img{i}.jpg")
        ff("-f", "lavfi", "-i", f"color={colour}:s=1024x1024", "-frames:v", "1", images[-1])
    ff("-f", "lavfi", "-i", "sine=frequency=300:duration=9", "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", tmp / "voice.wav")
    return script, images


def create():
    QUEUE.mkdir(exist_ok=True)
    if len(list(QUEUE.glob("*.mp4"))) >= 7:
        print("7 videos are already waiting. Delete some in the app first.")
        return
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        voice = tmp / "voice.wav"
        if ENV("DEMO") == "true":
            script, images = demo_assets(tmp)
        else:
            missing = [k for k in ("GEMINI_API_KEY", "CF_ACCOUNT_ID", "CF_API_TOKEN") if not ENV(k)]
            if missing:
                sys.exit("Add these GitHub secrets first: " + ", ".join(missing))
            script = write_script()
            voiceover(" ".join(s["narration"] for s in script["scenes"]), voice)
            images = []
            for i, scene in enumerate(script["scenes"]):
                images.append(tmp / f"img{i}.jpg")
                image(scene["image_prompt"], images[-1])
        vid = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
        render(script, images, voice, QUEUE / f"{vid}.mp4", tmp)
    tags = " ".join("#" + re.sub(r"[#\s]", "", t) for t in script["hashtags"])
    save(vid, {"id": vid, "title": script["title"][:95], "caption": f"{script['description']}\n\n{tags}",
               "script": [s["narration"] for s in script["scenes"]], "posted": {}, "errors": {}})
    (QUEUE / "history.json").write_text(json.dumps(past_titles() + [script["title"]], ensure_ascii=False))
    print("Ready for approval:", script["title"])


def save(vid, item):
    (QUEUE / f"{vid}.json").write_text(json.dumps(item, indent=1, ensure_ascii=False))


# ---------- 11. Publishing ----------
def meta_upload(url, video):
    data = video.read_bytes()
    http(url, data, {"Authorization": "OAuth " + ENV("META_PAGE_TOKEN"), "offset": "0",
                     "file_size": str(len(data)), "Content-Type": "application/octet-stream"}, "POST", tries=1)


def instagram(video, item):
    token, user = ENV("META_PAGE_TOKEN"), ENV("IG_USER_ID")
    box = form(f"{GRAPH}/{user}/media", {"upload_type": "resumable", "media_type": "REELS",
               "caption": f"{item['title']}\n\n{item['caption']}"[:2200], "access_token": token})
    meta_upload(box.get("uri") or f"https://rupload.facebook.com/ig-api-upload/v25.0/{box['id']}", video)
    for _ in range(60):
        time.sleep(10)
        q = urllib.parse.urlencode({"fields": "status_code,status", "access_token": token})
        state = json.loads(http(f"{GRAPH}/{box['id']}?{q}")[0])
        if state.get("status_code") == "FINISHED":
            break
        if state.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError("Instagram rejected the video: " + str(state.get("status")))
    else:
        raise RuntimeError("Instagram is still processing after 10 minutes")
    return form(f"{GRAPH}/{user}/media_publish", {"creation_id": box["id"], "access_token": token}, tries=1)["id"]


def facebook(video, item):
    token, url = ENV("META_PAGE_TOKEN"), f"{GRAPH}/{ENV('FB_PAGE_ID')}/video_reels"
    start = form(url, {"upload_phase": "start", "access_token": token})
    meta_upload(start["upload_url"], video)
    form(url, {"upload_phase": "finish", "video_id": start["video_id"], "video_state": "PUBLISHED",
               "title": item["title"], "description": item["caption"], "access_token": token}, tries=1)
    return start["video_id"]


def youtube(video, item):
    token = form("https://oauth2.googleapis.com/token", {
        "client_id": ENV("YT_CLIENT_ID"), "client_secret": ENV("YT_CLIENT_SECRET"),
        "refresh_token": ENV("YT_REFRESH_TOKEN"), "grant_type": "refresh_token"})["access_token"]
    meta = {"snippet": {"title": item["title"][:100], "description": item["caption"] + "\n#Shorts", "categoryId": "22"},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True}}
    data = video.read_bytes()
    _, head = http("https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                   json.dumps(meta).encode(), {"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=UTF-8",
                   "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(len(data))}, "POST")
    body, _ = http(head["Location"], data, {"Authorization": "Bearer " + token, "Content-Type": "video/mp4"}, "PUT", tries=1)
    return json.loads(body)["id"]


PLATFORMS = {"instagram": (instagram, ["META_PAGE_TOKEN", "IG_USER_ID"]),
             "facebook": (facebook, ["META_PAGE_TOKEN", "FB_PAGE_ID"]),
             "youtube": (youtube, ["YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"])}


def valid_id():
    vid = ENV("VIDEO_ID")
    if not re.fullmatch(r"\d{8}-\d{6}", vid):
        sys.exit("Bad video id")
    return vid


def publish():
    vid = valid_id()
    item = json.loads((QUEUE / f"{vid}.json").read_text())
    item["title"] = ENV("TITLE", item["title"])
    item["caption"] = ENV("CAPTION", item["caption"])
    failed = False
    for name in filter(None, ENV("PLATFORMS").split(",")):
        if name not in PLATFORMS or name in item["posted"]:
            continue  # never post the same video twice
        func, needs = PLATFORMS[name]
        try:
            missing = [k for k in needs if not ENV(k)]
            if missing:
                raise RuntimeError("Not connected. Missing secrets: " + ", ".join(missing))
            item["posted"][name] = func(QUEUE / f"{vid}.mp4", item)
            item["errors"].pop(name, None)
        except Exception as e:
            item["errors"][name] = str(e)[:400]
            failed = True
            print(name, "failed:", e)
        save(vid, item)
    sys.exit(1 if failed else 0)


def reject():
    vid = valid_id()
    for ext in ("mp4", "json"):
        (QUEUE / f"{vid}.{ext}").unlink(missing_ok=True)


if __name__ == "__main__":
    {"create": create, "publish": publish, "reject": reject}[sys.argv[1]]()
