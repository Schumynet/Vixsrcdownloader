#!/usr/bin/env python3
"""
run.py - ricerca TMDB, estrazione link VixSRC, streaming o download con yt-dlp + ffmpeg.
Include proxy locale avviato come processo separato scritto temporaneamente da questo file:
il proxy rimane attivo anche dopo la terminazione del processo principale.
Requisiti: pip install requests yt-dlp flask
Assicurati che ffmpeg, ffprobe, vlc (opzionale) siano nel PATH.
"""

import requests
import re
import subprocess
import sys
import os
import json
import webbrowser
import tempfile
import socket
import time
import urllib.parse
import logging
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

TMDB_API_KEY = "1e8c9083f94c62dd66fb2105cd7b613b"
VIX_DOMAIN = "vixsrc.to"
PROXY_PORT = int(os.environ.get("PROXY_PORT", 8000))
logging.basicConfig(level=logging.INFO)

# --- Utility I/O ---
def safe_input(prompt):
    try:
        return input(prompt)
    except EOFError:
        return ""

def choose_from_list(items, description):
    if not items:
        return None
    print(f"\n📋 Seleziona {description}:")
    for i, it in enumerate(items, 1):
        print(f"{i}. {it}")
    while True:
        s = safe_input("👉 Numero: ").strip()
        if not s:
            continue
        try:
            idx = int(s)
            if 1 <= idx <= len(items):
                return items[idx - 1]
        except ValueError:
            pass
        print("❌ Scelta non valida, riprova.")

def yes_no(prompt, default=True):
    d = "S/n" if default else "s/N"
    s = safe_input(f"{prompt} [{d}]: ").strip().lower()
    if s == "":
        return default
    return s[0] == "s"

def http_get(url, **kwargs):
    try:
        return requests.get(url, timeout=10, **kwargs)
    except requests.exceptions.RequestException as e:
        print(f"⚠️ HTTP error: {e}")
        return None

# --- TMDB / VixSRC helpers ---
def tmdb_search_id(title, kind):
    endpoint = "movie" if kind == "movie" else "tv"
    q = requests.utils.requote_uri(title)
    url = f"https://api.themoviedb.org/3/search/{endpoint}?api_key={TMDB_API_KEY}&language=it-IT&query={q}"
    r = http_get(url)
    if r is None or r.status_code != 200:
        print("❌ Errore TMDB")
        return None
    results = r.json().get("results", [])
    if not results:
        print("❌ Nessun risultato TMDB")
        return None
    choices = []
    for item in results[:8]:
        name = item.get("title") or item.get("name") or "Unknown"
        date = item.get("release_date") or item.get("first_air_date") or ""
        choices.append(f"{name} ({date}) | id:{item.get('id')}")
    pick = choose_from_list(choices, "risultato TMDB")
    if not pick:
        return None
    m = re.search(r"id:(\d+)$", pick)
    return int(m.group(1)) if m else None

def get_all_seasons_info(tmdb_id):
    url = f"https://api.themoviedb.org/3/tv/{tmdb_id}?api_key={TMDB_API_KEY}&language=it-IT"
    r = http_get(url)
    if r is None or r.status_code != 200:
        return []
    data = r.json()
    seasons = data.get("seasons", []) or []
    return [s for s in seasons if s.get("season_number", 0) > 0]

def get_tmdb_episodes(tmdb_id, season_number):
    url = f"https://api.themoviedb.org/3/tv/{tmdb_id}/season/{season_number}?api_key={TMDB_API_KEY}&language=it-IT"
    r = http_get(url)
    if r is None or r.status_code != 200:
        return []
    return r.json().get("episodes", []) or []

def get_tmdb_title(tmdb_id, kind, season=None, episode=None):
    base = "https://api.themoviedb.org/3"
    if kind == "movie":
        r = http_get(f"{base}/movie/{tmdb_id}?language=it-IT&api_key={TMDB_API_KEY}")
        if r is None or r.status_code != 200:
            return f"movie_{tmdb_id}"
        j = r.json()
        return j.get("title") or j.get("original_title") or f"movie_{tmdb_id}"
    else:
        r1 = http_get(f"{base}/tv/{tmdb_id}?language=it-IT&api_key={TMDB_API_KEY}")
        r2 = http_get(f"{base}/tv/{tmdb_id}/season/{season}/episode/{episode}?language=it-IT&api_key={TMDB_API_KEY}")
        name = "serie_" + str(tmdb_id)
        ep_name = f"Episodio_{episode}"
        if r1 is not None and r1.status_code == 200:
            j1 = r1.json()
            name = j1.get("name") or j1.get("original_name") or name
        if r2 is not None and r2.status_code == 200:
            j2 = r2.json()
            ep_name = j2.get("name") or ep_name
        return f"{name} - S{season}E{episode} - {ep_name}"

def is_episode_available_vixsrc(tmdb_id, season, episode):
    url = f"https://{VIX_DOMAIN}/tv/{tmdb_id}/{season}/{episode}/?lang=it"
    r = http_get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": f"https://{VIX_DOMAIN}"})
    return False if r is None else (r.status_code == 200 and "token': '" in r.text)

def get_episodi_disponibili(tmdb_id, season_number):
    all_eps = get_tmdb_episodes(tmdb_id, season_number)
    available = []
    for ep in all_eps:
        epnum = ep.get("episode_number")
        if epnum is None:
            continue
        if is_episode_available_vixsrc(tmdb_id, season_number, epnum):
            available.append(ep)
    return available

# Vixsrc extraction
def estrai_url(tmdb_id, kind, season=None, episode=None):
    if kind == "movie":
        page_url = f"https://{VIX_DOMAIN}/movie/{tmdb_id}?lang=it"
        referer = f"https://{VIX_DOMAIN}"
    else:
        page_url = f"https://{VIX_DOMAIN}/tv/{tmdb_id}/{season}/{episode}/?lang=it"
        referer = f"https://{VIX_DOMAIN}"
    r = http_get(page_url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    if r is None or r.status_code != 200:
        return None
    html = r.text
    match = re.search(
        r"token':\s*'(?P<token>[^']+)',\s*'expires':\s*'(?P<expires>[^']+)',\s*.*?url:\s*'(?P<url>[^']+)',\s*}\s*window\.canPlayFHD\s*=\s*(?P<fhd>false|true)",
        html,
        re.DOTALL,
    )
    if not match:
        m = re.search(r"(https?://[^\s'\"<>]+?/playlist/[0-9]+\?[^\s'\"<>]+)", html)
        if m:
            return m.group(1)
        return None
    token = match.group("token")
    expires = match.group("expires")
    raw_url = match.group("url")
    can_fhd = match.group("fhd")
    parsed = urlparse(raw_url)
    q = parse_qs(parsed.query)
    q["token"] = [token]
    q["expires"] = [expires]
    if "b" in q:
        q["b"] = q["b"]
    if can_fhd == "true":
        q["h"] = ["1"]
    new_q = urlencode(q, doseq=True)
    return urlunparse(parsed._replace(query=new_q))

def parse_m3u8_manifest(m3u8_url):
    r = http_get(m3u8_url, headers={"User-Agent": "Mozilla/5.0"})
    if r is None or r.status_code != 200:
        return [], [], []
    lines = r.text.splitlines()
    variants = []
    audios = set()
    subs = set()
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF"):
            res = re.search(r"RESOLUTION=(\d+x\d+)", line)
            bw = re.search(r"BANDWIDTH=(\d+)", line)
            uri = lines[i + 1] if i + 1 < len(lines) else ""
            variants.append({"uri": uri, "resolution": res.group(1) if res else "N/A", "bandwidth": int(bw.group(1)) if bw else 0})
        elif line.startswith("#EXT-X-MEDIA"):
            if "TYPE=AUDIO" in line:
                m = re.search(r'LANGUAGE="([^"]+)"', line)
                audios.add(m.group(1) if m else "und")
            if "TYPE=SUBTITLES" in line:
                m = re.search(r'LANGUAGE="([^"]+)"', line)
                subs.add(m.group(1) if m else "und")
    return variants, sorted(audios), sorted(subs)

# --- ffprobe / inspect / mux helpers ---
def ffprobe_streams(path):
    cmd = ["ffprobe", "-v", "error", "-show_entries", "stream=index,codec_type:stream_tags=language:stream_tags=title", "-of", "json", path]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        return []
    try:
        data = json.loads(out.stdout)
        return data.get("streams", [])
    except Exception:
        return []

def inspect_and_choose_streams(merged_file, prefer_audio_lang=None, prefer_sub_lang=None):
    streams = ffprobe_streams(merged_file)
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    subtitle_streams = [s for s in streams if s.get("codec_type") == "subtitle"]
    print("\n🔎 Streams trovati nel file scaricato:")
    for s in streams:
        idx = s.get("index")
        ctype = s.get("codec_type")
        tags = s.get("tags") or {}
        lang = tags.get("language") or tags.get("lang") or ""
        title = tags.get("title") or ""
        print(f"- index:{idx} type:{ctype} lang:{lang} title:{title}")

    chosen_audio_idx = None
    if audio_streams:
        if prefer_audio_lang:
            for s in audio_streams:
                tags = s.get("tags") or {}
                lang = tags.get("language") or tags.get("lang") or ""
                if lang and lang.lower().startswith(prefer_audio_lang.lower()):
                    chosen_audio_idx = s.get("index")
                    break
        if chosen_audio_idx is None and len(audio_streams) > 1:
            print("\n📋 Più tracce audio trovate. Seleziona indice audio da usare:")
            for s in audio_streams:
                idx = s.get("index")
                tags = s.get("tags") or {}
                lang = tags.get("language") or tags.get("lang") or ""
                title = tags.get("title") or ""
                print(f"{idx}. audio index:{idx} lang:{lang} title:{title}")
            sel = safe_input("👉 Inserisci index audio (o invio per primo): ").strip()
            if sel:
                try:
                    chosen_audio_idx = int(sel)
                except Exception:
                    chosen_audio_idx = audio_streams[0].get("index")
            else:
                chosen_audio_idx = audio_streams[0].get("index")
        elif chosen_audio_idx is None and audio_streams:
            chosen_audio_idx = audio_streams[0].get("index")

    chosen_sub_idx = None
    if subtitle_streams:
        if prefer_sub_lang:
            for s in subtitle_streams:
                tags = s.get("tags") or {}
                lang = tags.get("language") or tags.get("lang") or ""
                if lang and lang.lower().startswith(prefer_sub_lang.lower()):
                    chosen_sub_idx = s.get("index")
                    break
        if chosen_sub_idx is None and len(subtitle_streams) > 1:
            print("\n📋 Più tracce sottotitoli trovate. Seleziona index sottotitoli da usare:")
            for s in subtitle_streams:
                idx = s.get("index")
                tags = s.get("tags") or {}
                lang = tags.get("language") or tags.get("lang") or ""
                title = tags.get("title") or ""
                print(f"{idx}. sub index:{idx} lang:{lang} title:{title}")
            sel = safe_input("👉 Inserisci index sottotitoli (o invio per primo): ").strip()
            if sel:
                try:
                    chosen_sub_idx = int(sel)
                except Exception:
                    chosen_sub_idx = subtitle_streams[0].get("index")
            else:
                chosen_sub_idx = subtitle_streams[0].get("index")
        elif chosen_sub_idx is None and subtitle_streams:
            chosen_sub_idx = subtitle_streams[0].get("index")

    return chosen_audio_idx, chosen_sub_idx

# helper to clean folder/file names
def clean_folder_name(name):
    s = re.sub(r'[\\/:*?"<>|]', "", name)
    s = s.replace("-", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s

# --- Download + post-mux strategy ---
def download_best_then_mux(url, title, prefer_audio_lang=None, chosen_sub=None, kind="movie", series_title=None, season=None, episode=None):
    if kind == "movie":
        parent_folder = os.path.join("video", "movie", clean_folder_name(series_title or title))
    else:
        series_folder = clean_folder_name(series_title or title.split(" - ")[0])
        season_folder = f"S{season}" if season is not None else "S?"
        parent_folder = os.path.join("video", "TV", series_folder, season_folder)
    os.makedirs(parent_folder, exist_ok=True)

    assembly_folder = os.path.join(parent_folder, f".assem_{clean_folder_name(title)}")
    if os.path.exists(assembly_folder):
        try:
            for f in os.listdir(assembly_folder):
                p = os.path.join(assembly_folder, f)
                if os.path.isfile(p):
                    os.remove(p)
                else:
                    try:
                        os.rmdir(p)
                    except Exception:
                        pass
        except Exception:
            pass
    os.makedirs(assembly_folder, exist_ok=True)

    safe_title = clean_folder_name(title)
    tmp_base = os.path.join(assembly_folder, f"{safe_title}.tmp")
    merged_ext = "mkv"
    merged_file = f"{tmp_base}.{merged_ext}"
    final_file = os.path.join(parent_folder, f"{safe_title}.mp4")

    ytdlp_cmd = ["yt-dlp", "--no-part", "--no-check-certificate", "-o", f"{tmp_base}.%(ext)s", "-f", "bestvideo+bestaudio/best", "--merge-output-format", merged_ext]
    if chosen_sub and isinstance(chosen_sub, dict) and chosen_sub.get("download"):
        lang = chosen_sub.get("lang")
        if lang:
            ytdlp_cmd += ["--write-sub", "--sub-lang", lang, "--sub-format", "srt/best,vtt/best"]
        else:
            ytdlp_cmd += ["--write-sub", "--sub-format", "srt/best,vtt/best"]
    ytdlp_cmd.append(url)

    print("⏳ Eseguo yt-dlp:", " ".join(ytdlp_cmd))
    rc = subprocess.run(ytdlp_cmd).returncode
    if rc != 0:
        print("❌ yt-dlp ha fallito, rimuovo cartella di assemblamento e salto.")
        try:
            if os.path.exists(assembly_folder):
                for f in os.listdir(assembly_folder):
                    os.remove(os.path.join(assembly_folder, f))
                os.rmdir(assembly_folder)
        except Exception:
            pass
        return

    if not os.path.exists(merged_file):
        candidates = [f for f in os.listdir(assembly_folder) if f.startswith(os.path.basename(tmp_base) + ".")]
        if not candidates:
            print("❌ File scaricato non trovato nell'assembly folder.")
            try:
                for f in os.listdir(assembly_folder):
                    os.remove(os.path.join(assembly_folder, f))
                os.rmdir(assembly_folder)
            except Exception:
                pass
            return
        merged_file = os.path.join(assembly_folder, candidates[0])

    sub_path = None
    for ext in (".srt", ".vtt"):
        for f in os.listdir(assembly_folder):
            if f.lower().endswith(ext) and f.startswith(os.path.basename(tmp_base)):
                sub_path = os.path.join(assembly_folder, f)
                break
        if sub_path:
            break

    streams = ffprobe_streams(merged_file)
    if not streams:
        print("⚠️ Impossibile analizzare i flussi con ffprobe, salto mux e pulisco assembly.")
        try:
            for f in os.listdir(assembly_folder):
                os.remove(os.path.join(assembly_folder, f))
            os.rmdir(assembly_folder)
        except Exception:
            pass
        return

    prefer_sub_lang = chosen_sub.get("lang") if (chosen_sub and chosen_sub.get("download")) else None
    audio_idx, sub_idx_in_container = inspect_and_choose_streams(merged_file, prefer_audio_lang, prefer_sub_lang)

    ff_cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "info", "-i", merged_file]
    if sub_path:
        ff_cmd += ["-i", sub_path]
    maps = ["-map", "0:v:0"]
    if audio_idx is not None:
        maps += ["-map", f"0:{audio_idx}"]
    else:
        maps += ["-map", "0:a:0"]
    if sub_idx_in_container is not None:
        maps += ["-map", f"0:{sub_idx_in_container}"]
    elif sub_path:
        maps += ["-map", f"{1 if sub_path else 0}:0"]
    ff_cmd += maps

    if sub_idx_in_container is not None or sub_path:
        ff_cmd += ["-c:v", "copy", "-c:a", "copy", "-c:s", "mov_text"]
    else:
        ff_cmd += ["-c", "copy"]
    ff_cmd += [final_file]

    print("⏳ Eseguo ffmpeg (remux):", " ".join(ff_cmd))
    rc2 = subprocess.run(ff_cmd).returncode
    if rc2 != 0:
        print("❌ ffmpeg ha fallito nel remuxing, pulisco assembly.")
        try:
            for f in os.listdir(assembly_folder):
                os.remove(os.path.join(assembly_folder, f))
            os.rmdir(assembly_folder)
        except Exception:
            pass
        return

    print(f"✔️ File finale: {final_file}")

    try:
        for f in os.listdir(assembly_folder):
            os.remove(os.path.join(assembly_folder, f))
        os.rmdir(assembly_folder)
    except Exception:
        pass

# --- UI helpers for seasons/episodes ---
def choose_season_from_info(seasons_info):
    if not seasons_info:
        return None
    choices = []
    for s in seasons_info:
        num = s.get("season_number")
        name = s.get("name") or f"Stagione {num}"
        count = s.get("episode_count", "?")
        choices.append(f"S{num} - {name} (episodi: {count})")
    pick = choose_from_list(choices, "stagione")
    if not pick:
        return None
    m = re.search(r"S(\d+)", pick)
    return int(m.group(1)) if m else None

def choose_episode_from_available(available_eps, season_number):
    if not available_eps:
        return None
    choices = []
    for ep in available_eps:
        epnum = ep.get("episode_number")
        name = ep.get("name") or f"Episodio {epnum}"
        date = ep.get("air_date") or ""
        choices.append(f"S{season_number}E{epnum} - {name} ({date})")
    pick = choose_from_list(choices, "episodio")
    if not pick:
        return None
    m = re.search(r"E(\d+)", pick)
    return int(m.group(1)) if m else None

# --- Embedded proxy utilities (writes temporary proxy file and starts as separate process) ---
def is_proxy_running(port=PROXY_PORT):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except Exception:
        return False

def start_embedded_proxy():
    if is_proxy_running():
        print(f"🔁 Proxy già attivo su http://127.0.0.1:{PROXY_PORT}/proxy")
        return

    proxy_code = f'''#!/usr/bin/env python3
from flask import Flask, request, Response, stream_with_context
import requests, urllib.parse, sys
app = Flask(__name__)
DEFAULT_HEADERS = {{
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://{VIX_DOMAIN}"
}}
TIMEOUT = 15

def forward_request(url, extra_cookie=None):
    headers = dict(DEFAULT_HEADERS)
    # allow header_... query params
    for k, v in request.args.items():
        if k.startswith("header_"):
            hname = k[len("header_"):]
            headers[hname] = urllib.parse.unquote(v)
    if extra_cookie:
        headers["Cookie"] = extra_cookie
    elif "cookie" in request.args:
        headers["Cookie"] = urllib.parse.unquote(request.args.get("cookie"))
    try:
        r = requests.get(url, headers=headers, stream=True, timeout=TIMEOUT, allow_redirects=True)
        return r
    except Exception as e:
        return None

@app.route("/proxy")
def proxy():
    u = request.args.get("u")
    if not u:
        return "Missing url param 'u'", 400
    target = urllib.parse.unquote(u)
    cookie = request.args.get("cookie")
    cookie = urllib.parse.unquote(cookie) if cookie else None
    r = forward_request(target, extra_cookie=cookie)
    if r is None:
        return "Upstream error", 502
    content_type = r.headers.get("Content-Type", "application/octet-stream")
    headers_out = {{
        "Content-Type": content_type,
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-cache"
    }}
    return Response(stream_with_context(r.iter_content(chunk_size=8192)), status=r.status_code, headers=headers_out)

@app.route("/proxy-head")
def proxy_head():
    u = request.args.get("u")
    if not u:
        return "Missing url param 'u'", 400
    target = urllib.parse.unquote(u)
    cookie = request.args.get("cookie")
    cookie = urllib.parse.unquote(cookie) if cookie else None
    r = forward_request(target, extra_cookie=cookie)
    if r is None:
        return "Upstream error", 502
    headers_out = dict(r.headers)
    headers_out["X-Upstream-Status"] = str(r.status_code)
    headers_out["Access-Control-Allow-Origin"] = "*"
    return (r.text if r.status_code < 400 else r.text), r.status_code, headers_out

if __name__ == "__main__":
    # ensure we use a deterministic port
    try:
        app.run(host="127.0.0.1", port={PROXY_PORT}, threaded=True)
    except Exception as e:
        print("Proxy failed to start:", e, file=sys.stderr)
'''
    temp_dir = tempfile.gettempdir()
    temp_path = os.path.join(temp_dir, f"run_proxy_{PROXY_PORT}.py")
    with open(temp_path, "w", encoding="utf-8") as f:
        f.write(proxy_code)

    # Start proxy as a separate process so it survives when current script exits
    try:
        # Use python executable from sys.executable
        subprocess.Popen([sys.executable, temp_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # wait briefly for proxy to come up
        for i in range(10):
            if is_proxy_running():
                break
            time.sleep(0.2)
        if is_proxy_running():
            print(f"🚀 Proxy avviato su http://127.0.0.1:{PROXY_PORT}/proxy")
        else:
            print("⚠️ Proxy avviato ma non risponde ancora (verifica).")
    except Exception as e:
        print("❌ Errore avvio proxy:", e)

# --- Main flow ---
def main():
    print("🎬 Cosa vuoi fare?")
    mode = choose_from_list(["Scarica contenuto", "Visualizza senza scaricare"], "modalità")
    if not mode:
        print("Uscita.")
        return

    kind = choose_from_list(["movie", "tv"], "tipo contenuto")
    if not kind:
        print("Uscita.")
        return

    title_query = safe_input("🔎 Inserisci titolo: ").strip()
    if not title_query:
        print("Nessun titolo inserito, esco.")
        return

    tmdb_id = tmdb_search_id(title_query, kind)
    if not tmdb_id:
        print("TMDB id non trovato, esco.")
        return

    if mode == "Visualizza senza scaricare":
        use_proxy = False
        if yes_no("Vuoi avviare il proxy locale per lo streaming? (richiede Flask)", default=True):
            start_embedded_proxy()
            use_proxy = True
        if kind == "movie":
            url = estrai_url(tmdb_id, "movie")
            if not url:
                print("❌ URL non trovato su VixSRC per il film.")
                return
            print(f"🎬 Apri streaming: {url}")
            if use_proxy:
                prox = f"http://127.0.0.1:{PROXY_PORT}/proxy?u={urllib.parse.quote(url, safe='')}"
                print(f"🔁 Usa manifest tramite proxy: {prox}")
                if yes_no("Aprire nel browser il proxy URL?", default=True):
                    webbrowser.open(prox)
                elif yes_no("Aprire con VLC il proxy URL?", default=False):
                    subprocess.run(["vlc", prox])
            else:
                if yes_no("Vuoi aprirlo nel browser?", default=True):
                    webbrowser.open(url)
                elif yes_no("Vuoi aprirlo con VLC?", default=False):
                    subprocess.run(["vlc", url])
            return
        else:
            seasons_info = get_all_seasons_info(tmdb_id)
            if not seasons_info:
                print("❌ Nessuna stagione trovata su TMDB.")
                return
            season_num = choose_season_from_info(seasons_info)
            if season_num is None:
                print("Nessuna stagione selezionata, esco.")
                return
            available = get_episodi_disponibili(tmdb_id, season_num)
            if not available:
                print(f"⚠️ Nessun episodio disponibile per S{season_num}")
                return
            ep_choice = choose_episode_from_available(available, season_num)
            if ep_choice is None:
                print("Nessun episodio selezionato, esco.")
                return
            url = estrai_url(tmdb_id, "tv", season_num, ep_choice)
            if not url:
                print("❌ URL non trovato per l'episodio.")
                return
            print(f"🎬 Apri streaming: {url}")
            if use_proxy:
                prox = f"http://127.0.0.1:{PROXY_PORT}/proxy?u={urllib.parse.quote(url, safe='')}"
                print(f"🔁 Usa manifest tramite proxy: {prox}")
                if yes_no("Aprire nel browser il proxy URL?", default=True):
                    webbrowser.open(prox)
                elif yes_no("Aprire con VLC il proxy URL?", default=False):
                    subprocess.run(["vlc", prox])
            else:
                if yes_no("Vuoi aprirlo nel browser?", default=True):
                    webbrowser.open(url)
                elif yes_no("Vuoi aprirlo con VLC?", default=False):
                    subprocess.run(["vlc", url])
            return

    # mode == Scarica contenuto
    if kind == "movie":
        url = estrai_url(tmdb_id, "movie")
        if not url:
            print("❌ URL non trovato su VixSRC per il film.")
            return
        display_title = get_tmdb_title(tmdb_id, "movie")
        variants, audios, subs = parse_m3u8_manifest(url)
        chosen_audio = choose_from_list(audios, "lingua audio") if audios else None
        chosen_sub = None
        if subs:
            if yes_no("Vuoi scaricare i sottotitoli?", default=True):
                chosen_sub_lang = choose_from_list(subs, "lingua sottotitoli")
                chosen_sub = {"lang": chosen_sub_lang, "download": True}
        download_best_then_mux(url, display_title, chosen_audio, chosen_sub, kind="movie", series_title=display_title, season=None)
        return

    print("\n📥 Modalità download:")
    modes = ["Singolo episodio", "Intervallo episodi", "Stagione completa", "Serie completa"]
    mode_dl = choose_from_list(modes, "modalità")
    if not mode_dl:
        print("Uscita.")
        return

    seasons_info = get_all_seasons_info(tmdb_id)
    if not seasons_info:
        print("❌ Nessuna stagione trovata su TMDB.")
        return

    if mode_dl == "Serie completa":
        seasons_to_process = [s.get("season_number") for s in seasons_info]
    else:
        season_num = choose_season_from_info(seasons_info)
        if season_num is None:
            print("Nessuna stagione selezionata, esco.")
            return
        seasons_to_process = [season_num]

    for season_number in seasons_to_process:
        if mode_dl == "Intervallo episodi":
            available = get_episodi_disponibili(tmdb_id, season_number)
            if not available:
                print(f"⚠️ Nessun episodio disponibile per S{season_number}")
                continue
            print(f"\n🎞️ Episodi disponibili stagione {season_number}:")
            for ep in available:
                print(f"- S{season_number}E{ep['episode_number']} - {ep.get('name')} ({ep.get('air_date')})")
            try:
                start = int(safe_input("🔢 Episodio iniziale: ").strip())
                end = int(safe_input("🔢 Episodio finale: ").strip())
            except Exception:
                print("Input numerico non valido, salto stagione.")
                continue
            episodes_filtered = [ep for ep in available if start <= ep.get("episode_number", 0) <= end]
        elif mode_dl == "Singolo episodio":
            available = get_episodi_disponibili(tmdb_id, season_number)
            if not available:
                print(f"⚠️ Nessun episodio disponibile per S{season_number}")
                continue
            ep_choice = choose_episode_from_available(available, season_number)
            if ep_choice is None:
                print("Nessun episodio selezionato, salto stagione.")
                continue
            episodes_filtered = [ep for ep in available if ep.get("episode_number") == ep_choice]
        else:
            episodes_filtered = get_episodi_disponibili(tmdb_id, season_number)

        for ep in episodes_filtered:
            ep_num = ep.get("episode_number")
            title_display = get_tmdb_title(tmdb_id, "tv", season_number, ep_num)
            url = estrai_url(tmdb_id, "tv", season_number, ep_num)
            if not url:
                print(f"❌ URL non trovato per S{season_number}E{ep_num}, salto.")
                continue
            print(f"\n📥 Scarico: {title_display}")
            variants, audios, subs = parse_m3u8_manifest(url)
            chosen_audio = choose_from_list(audios, "lingua audio") if audios else None
            chosen_sub = None
            if subs:
                if yes_no("Vuoi scaricare i sottotitoli per questo episodio?", default=True):
                    chosen_sub_lang = choose_from_list(subs, "lingua sottotitoli")
                    chosen_sub = {"lang": chosen_sub_lang, "download": True}
            series_title = get_tmdb_title(tmdb_id, "tv", season_number, ep_num).split(" - ")[0]
            download_best_then_mux(url, title_display, chosen_audio, chosen_sub, kind="tv", series_title=series_title, season=season_number, episode=ep_num)

    print("\n✔️ Operazione completata.")

if __name__ == "__main__":
    main(),
    
    # Mantieni il processo attivo se il proxy è in esecuzione locale
# Posiziona questo blocco alla fine del file, dopo if __name__ == "__main__": main()
import signal

def _wait_forever_while_proxy(port=PROXY_PORT, check_interval=1.0):
    try:
        print(f"🟢 Run.py rimane attivo finché il proxy risponde su http://127.0.0.1:{port}/proxy")
        print("Premi Ctrl+C per uscire e lasciare il proxy in background, oppure digita 'q' + INVIO per terminare e chiudere il proxy.")
        # non bloccare immediatamente: se il proxy non è attivo, esci subito
        if not is_proxy_running(port):
            print("⚪ Proxy non rilevato; esco immediatamente.")
            return

        # Gestione input in modo non bloccante: Ctrl+C per uscire, 'q' per terminare
        while True:
            time.sleep(check_interval)
            if not is_proxy_running(port):
                print("⚪ Proxy non risponde più; esco.")
                break
    except KeyboardInterrupt:
        print("\n⛔ Interruzione da tastiera ricevuta, esco mantenendo il proxy in background.")
    except Exception as e:
        print("⚠️ Errore nel loop di attesa:", e)

if __name__ == "__main__":
    try:
        main()
    finally:
        # Se il proxy è attivo, rimani in attesa invece di chiudere immediatamente il processo principale
        if is_proxy_running():
            _wait_forever_while_proxy()
            
def run_gui(title_query, kind, mode, use_proxy):
    if mode == "Visualizza":
        if use_proxy:
            start_embedded_proxy()
        # continua con la logica di streaming
        # usa le funzioni già presenti: estrai_url, webbrowser.open, ecc.
    else:
        # modalità download
        tmdb_id = tmdb_search_id(title_query, kind)
        if not tmdb_id:
            print("TMDB id non trovato.")
            return
        if kind == "movie":
            url = estrai_url(tmdb_id, "movie")
            title = get_tmdb_title(tmdb_id, "movie")
            download_best_then_mux(url, title, kind="movie", series_title=title)
        else:
            # puoi aggiungere logica per serie TV se vuoi
            pass            