import os
import shutil
import calendar
import io
import html
import re
import json
import uuid
import zipfile
import urllib.parse
import urllib.request
import urllib.error

from datetime import date

import streamlit as st
import pandas as pd
import plotly.express as px
import database


# ==========================================
# CONFIG
# ==========================================

st.set_page_config(
    page_title="Watchlog | Cinema Library",
    page_icon="🎬",
    layout="wide"
)


def get_secret_or_env(name: str, default: str = "") -> str:
    env_val = (os.getenv(name) or "").strip()
    if env_val:
        return env_val
    try:
        if name in st.secrets:
            return str(st.secrets[name]).strip()
    except Exception:
        pass
    return default


# Inject DATABASE_URL from Streamlit Secrets before initializing database
_secret_db_url = get_secret_or_env("DATABASE_URL")
if _secret_db_url and not os.getenv("DATABASE_URL"):
    os.environ["DATABASE_URL"] = _secret_db_url

database.initialize_database()
os.makedirs("posters", exist_ok=True)

SETTINGS_FILE = os.environ.get("WATCHLOG_SETTINGS_FILE", "settings.json")

# ==========================================
# RENDER / CLOUD PERSISTENT STORAGE HELPER
# ==========================================

DATA_DIR = os.environ.get("WATCHLOG_DATA_DIR", "").strip()
if DATA_DIR:
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(os.path.join(DATA_DIR, "posters"), exist_ok=True)

    _db_target = os.path.join(DATA_DIR, "watchlog.db")
    if os.path.exists("watchlog.db") and not os.path.exists(_db_target):
        shutil.copy2("watchlog.db", _db_target)

    if hasattr(database, "DB_NAME"):
        database.DB_NAME = _db_target

    for _fname in ("watch_dates.json", "ai_scores.json", "ai_chat_history.json"):
        _src = _fname
        _dst = os.path.join(DATA_DIR, _fname)
        if os.path.exists(_src) and not os.path.exists(_dst):
                shutil.copy2(_src, _dst)

    if os.path.isdir("posters"):
        for _p in os.listdir("posters"):
            _sp = os.path.join("posters", _p)
            _dp = os.path.join(DATA_DIR, "posters", _p)
            if os.path.isfile(_sp) and not os.path.exists(_dp):
                shutil.copy2(_sp, _dp)

def _data_path(filename):
    if DATA_DIR:
        return os.path.join(DATA_DIR, filename)
    return filename

WATCH_META_FILE = _data_path("watch_dates.json")
AI_SCORES_FILE = _data_path("ai_scores.json")
AI_CHAT_FILE = _data_path("ai_chat_history.json")
POSTERS_DIR = _data_path("posters")
os.makedirs(POSTERS_DIR, exist_ok=True)


STATUSES = [
    "Plan to Watch",
    "Currently Watching",
    "Completed",
    "Dropped"
]

PRIORITIES = [
    "High",
    "Normal",
    "Low"
]




# ==========================================
# AI SCORING HELPERS
# ==========================================

def load_ai_scores():
    if os.path.exists(AI_SCORES_FILE):
        try:
            with open(AI_SCORES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_ai_scores(data):
    with open(AI_SCORES_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def heuristic_ai_score(item):
    title = str(item.get("title") or "Untitled")
    mtype = item.get("media_type") or "Movie"
    genre = str(item.get("genre") or "")
    synopsis = str(item.get("synopsis") or "")
    year = item.get("release_year") or "-"
    user_rating = float(item.get("rating") or 0.0)
    status = item.get("status") or "-"

    base = 6.8
    if user_rating > 0:
        base = (base * 0.45) + (user_rating * 0.55)
    if len(synopsis) > 120:
        base += 0.3
    if any(k in genre.lower() for k in ("drama", "thriller", "mystery", "sci-fi", "science fiction", "crime")):
        base += 0.25
    if status == "Completed":
        base += 0.15
    score = round(min(max(base, 1.0), 9.8), 1)

    breakdown = {
        "story": round(min(max(score + 0.2, 1.0), 10.0), 1),
        "pacing": round(min(max(score - 0.2, 1.0), 10.0), 1),
        "acting": round(min(max(score + 0.1, 1.0), 10.0), 1),
        "rewatch_value": round(min(max(score - 0.3, 1.0), 10.0), 1),
    }
    verdict = (
        f"Penilaian heuristik (mode offline) untuk {title} ({mtype}, {year}). "
        f"Genre {genre or 'umum'} dan kelengkapan metadata memberi skor {score}/10."
    )
    return {
        "score": score,
        "mode": "heuristic",
        "breakdown": breakdown,
        "verdict": verdict,
        "pros": [
            f"Status saat ini: {status}",
            f"Rating pribadimu: {user_rating}/10" if user_rating > 0 else "Belum ada rating pribadi",
        ],
        "cons": [
            "Belum memakai analisis LLM (tambahkan Gemini API Key di menu AI Penilaian untuk ulasan mendalam)."
        ],
        "updated_at": date.today().isoformat(),
    }


def call_gemini_ai_score(item, api_key, model_name="gemini-2.5-flash"):
    prompt = (
        "Nilai film/series berikut secara objektif dan ringkas dalam Bahasa Indonesia. "
        "Kembalikan HANYA JSON valid tanpa markdown fence dengan struktur: "
        '{"score": 0.0-10.0, "breakdown": {"story": 0.0-10.0, "pacing": 0.0-10.0, "acting": 0.0-10.0, "rewatch_value": 0.0-10.0}, '
        '"verdict": "ringkasan 1-2 kalimat", "pros": ["..."], "cons": ["..."]}. '
        f"Judul: {item.get('title')}\n"
        f"Tipe: {item.get('media_type')}\n"
        f"Tahun: {item.get('release_year')}\n"
        f"Genre: {item.get('genre')}\n"
        f"Negara: {item.get('country')}\n"
        f"Status: {item.get('status')}\n"
        f"Rating User: {item.get('rating')}\n"
        f"Sinopsis: {(item.get('synopsis') or '')[:600]}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
    }
    candidates = []
    for m in (model_name, "gemini-flash-lite-latest", "gemini-flash-latest", "gemma-4-26b-a4b-it"):
        if m and m not in candidates:
            candidates.append(m)

    raw = None
    used_model = model_name
    last_err = None
    for cand in candidates:
        for ver in ("v1beta", "v1"):
            try:
                raw = _gemini_post(cand, api_key, payload, api_version=ver)
                used_model = cand
                break
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="ignore")[:250]
                except Exception:
                    pass
                last_err = f"HTTP {exc.code} ({cand} @ {ver}): {detail or exc.reason}"
                if exc.code not in (404, 429, 500, 503):
                    raise RuntimeError(last_err) from exc
        if raw is not None:
            break

    if raw is None:
        raise RuntimeError(last_err or "Model Gemini tidak ditemukan (404).")

    text = (
        raw.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "")
    )
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    parsed = json.loads(cleaned)
    score = round(min(max(float(parsed.get("score", 7.0)), 0.0), 10.0), 1)
    bd = parsed.get("breakdown") or {}
    return {
        "score": score,
        "mode": f"gemini:{used_model}",
        "breakdown": {
            "story": round(min(max(float(bd.get("story", score)), 0.0), 10.0), 1),
            "pacing": round(min(max(float(bd.get("pacing", score)), 0.0), 10.0), 1),
            "acting": round(min(max(float(bd.get("acting", score)), 0.0), 10.0), 1),
            "rewatch_value": round(min(max(float(bd.get("rewatch_value", score)), 0.0), 10.0), 1),
        },
        "verdict": str(parsed.get("verdict") or "Penilaian AI selesai.").strip(),
        "pros": [str(x) for x in (parsed.get("pros") or [])][:4],
        "cons": [str(x) for x in (parsed.get("cons") or [])][:4],
        "updated_at": date.today().isoformat(),
    }




def load_ai_chat_history():
    if os.path.exists(AI_CHAT_FILE):
        try:
            with open(AI_CHAT_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
    return []


def save_ai_chat_history(messages):
    with open(AI_CHAT_FILE, "w", encoding="utf-8") as f:
        json.dump(messages, f, indent=2, ensure_ascii=False)


def build_library_context(all_media, ai_cache, max_items=35):
    lines = []
    for it in all_media[:max_items]:
        key = f"{it.get('media_type')}_{it.get('id')}"
        ai_score = (ai_cache.get(key) or {}).get("score")
        score_part = f", AI={ai_score}/10" if ai_score is not None else ""
        lines.append(
            f"- [{it.get('media_type')}] {it.get('title')} ({it.get('release_year') or '-'}) "
            f"| Genre: {it.get('genre') or '-'} | Status: {it.get('status') or '-'} "
            f"| Rating: {it.get('rating') or 0}/10{score_part}"
        )
    return "\n".join(lines) if lines else "(Library kosong)"


def list_gemini_models(api_key):
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(api_key)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Watchlog/1.9"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    models = []
    for m in raw.get("models", []):
        methods = m.get("supportedGenerationMethods") or []
        if "generateContent" in methods:
            name = str(m.get("name") or "")
            if name.startswith("models/"):
                name = name[len("models/"):]
            if name:
                models.append(name)
    return models


def _gemini_post(model_name, api_key, payload, api_version="v1beta"):
    clean_model = str(model_name or "").strip()
    if clean_model.startswith("models/"):
        clean_model = clean_model[len("models/"):]
    url = (
        f"https://generativelanguage.googleapis.com/{api_version}/models/"
        f"{urllib.parse.quote(clean_model)}:generateContent?key={urllib.parse.quote(api_key)}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Watchlog/1.9"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_gemini_chat(messages, api_key, model_name="gemini-2.5-flash", library_context=""):
    contents = []
    for m in messages[-16:]:
        role = "user" if m.get("role") == "user" else "model"
        txt = str(m.get("content") or "").strip()
        if txt:
            contents.append({"role": role, "parts": [{"text": txt}]})

    system_instruction = (
        "Kamu adalah asisten film & series pribadi di aplikasi Watchlog. "
        "Jawab dalam Bahasa Indonesia yang santai, ringkas, dan membantu. "
        "Gunakan konteks library pengguna di bawah ini bila relevan untuk rekomendasi, perbandingan, atau recap:\n"
        f"{library_context}"
    )

    payload = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.65},
    }

    candidates = []
    for m in (model_name, "gemini-flash-lite-latest", "gemini-flash-latest", "gemma-4-26b-a4b-it"):
        if m and m not in candidates:
            candidates.append(m)

    last_err = None
    for cand in candidates:
        for ver in ("v1beta", "v1"):
            try:
                raw = _gemini_post(cand, api_key, payload, api_version=ver)
                return (
                    raw.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                    .strip()
                )
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="ignore")[:300]
                except Exception:
                    pass
                last_err = f"HTTP {exc.code} ({cand} @ {ver}): {detail or exc.reason}"
                if exc.code not in (404, 429, 500, 503):
                    raise RuntimeError(last_err) from exc
            except Exception as exc:
                last_err = str(exc)
                raise

    raise RuntimeError(last_err or "Model Gemini tidak ditemukan (404).")


def offline_chat_reply(prompt, all_media, ai_cache):
    q = prompt.lower().strip()
    completed = [x for x in all_media if x.get("status") == "Completed"]
    watching = [x for x in all_media if x.get("status") == "Currently Watching"]
    planned = [x for x in all_media if x.get("status") == "Plan to Watch"]

    if any(k in q for k in ("rekomendasi", "rekomendasikan", "nonton apa", "saran")):
        pool = planned or completed or all_media
        if not pool:
            return "Library kamu masih kosong. Tambahkan beberapa film atau series dulu ya."
        top = sorted(pool, key=lambda x: float(x.get("rating") or 0), reverse=True)[:3]
        bullets = "\n".join(
            f"- **{x.get('title')}** ({x.get('media_type')}, {x.get('status')}, rating {x.get('rating') or 0}/10)"
            for x in top
        )
        return f"Mode offline (belum ada Gemini API Key). Ini beberapa judul yang bisa kamu pertimbangkan:\n{bullets}"

    if any(k in q for k in ("ringkas", "statistik", "berapa", "total", "recap")):
        return (
            f"Mode offline — Ringkasan library: **{len(all_media)}** judul total "
            f"(Completed: {len(completed)}, Watching: {len(watching)}, Plan to Watch: {len(planned)}, "
            f"Skor AI tersimpan: {len(ai_cache)})."
        )

    return (
        "Mode offline aktif (Gemini API Key belum diisi di menu **AI Penilaian** / **Chat AI**). "
        "Kamu tetap bisa tanya soal *rekomendasi* atau *ringkasan/statistik* library, "
        "atau masukkan Gemini API Key untuk ngobrol bebas."
    )


# ==========================================
# SETTINGS
# ==========================================

def load_settings():
    default = {
        "name": "User",
        "theme": "Dark",
        "language": "Bahasa Indonesia",
        "yearly_goal": 50,
        "tmdb_api_key": get_secret_or_env("TMDB_API_KEY", ""),
        "profile_photo": None,
        "accent_color": "#e50914",
        "layout_density": "Comfortable",
        "corner_style": "Rounded",
        "gemini_api_key": get_secret_or_env("GEMINI_API_KEY", ""),
        "ai_model": "gemini-2.5-flash"
    }

    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as file:
                saved = json.load(file)
                if isinstance(saved, dict):
                    default.update(saved)
        except Exception:
            pass

    if not (default.get("tmdb_api_key") or "").strip():
        default["tmdb_api_key"] = get_secret_or_env("TMDB_API_KEY", "")
    if not (default.get("gemini_api_key") or "").strip():
        default["gemini_api_key"] = get_secret_or_env("GEMINI_API_KEY", "")

    return default


def save_settings(data):
    with open(SETTINGS_FILE, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4)


settings = load_settings()
theme = settings.get("theme", "Dark")


# ==========================================
# HELPERS
# ==========================================

def save_poster(uploaded_file, old_poster=None):
    if uploaded_file is None:
        return old_poster

    extension = os.path.splitext(uploaded_file.name)[1].lower()
    filename = f"{uuid.uuid4().hex}{extension}"
    path = os.path.join(POSTERS_DIR, filename)

    with open(path, "wb") as file:
        file.write(uploaded_file.getbuffer())

    return path


def show_poster(path, width=140):
    if path and os.path.exists(path):
        st.image(path, width=width)
    else:
        st.markdown("🎬")


def val(value, default="-"):
    return default if value is None or value == "" else value


def progress(watched, total):
    if not total:
        return 0
    return min(max(watched / total, 0), 1)


def load_watch_meta():
    if os.path.exists(WATCH_META_FILE):
        try:
            with open(WATCH_META_FILE, "r", encoding="utf-8") as file:
                data = json.load(file)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {"Movie": {}, "Series": {}}


def save_watch_meta(meta):
    with open(WATCH_META_FILE, "w", encoding="utf-8") as file:
        json.dump(meta, file, indent=4)


def get_watch_date_info(media_type, media_id):
    meta = load_watch_meta()
    bucket = meta.get(media_type, {})
    entry = bucket.get(str(media_id), {})
    start_date = entry.get("start_date") or entry.get("watched_date") or ""
    end_date = entry.get("end_date") or ""
    watched_year = entry.get("watched_year") or ""
    if not watched_year:
        for candidate in (end_date, start_date):
            if len(candidate) >= 4 and candidate[:4].isdigit():
                watched_year = candidate[:4]
                break
    return {
        "start_date": start_date,
        "end_date": end_date,
        "watched_date": start_date,
        "watched_year": watched_year
    }


def set_watch_date_info(media_type, media_id, start_date="", end_date="", watched_year=""):
    meta = load_watch_meta()
    bucket = meta.setdefault(media_type, {})
    clean_start = str(start_date or "").strip()
    clean_end = str(end_date or "").strip()
    clean_year = str(watched_year or "").strip()
    if not clean_year:
        for candidate in (clean_end, clean_start):
            if len(candidate) >= 4 and candidate[:4].isdigit():
                clean_year = candidate[:4]
                break
    if clean_start or clean_end or clean_year:
        bucket[str(media_id)] = {
            "start_date": clean_start,
            "end_date": clean_end,
            "watched_date": clean_start,
            "watched_year": clean_year
        }
    else:
        bucket.pop(str(media_id), None)
    save_watch_meta(meta)


def get_all_media():
    movies = [dict(item, media_type="Movie") for item in database.get_movies()]
    series = [dict(item, media_type="Series") for item in database.get_series()]
    return movies + series


def update_media_status(item, status):
    item = dict(item)
    media_type = item.get("media_type")
    media_id = item.get("id")

    if media_type == "Movie":
        full_item = next(
            (dict(row) for row in database.get_movies() if row["id"] == media_id),
            item
        )
        database.update_movie(
            media_id,
            full_item.get("title", ""),
            full_item.get("release_year"),
            full_item.get("genre", ""),
            full_item.get("country", ""),
            full_item.get("runtime") or 0,
            full_item.get("synopsis", ""),
            full_item.get("poster"),
            status,
            full_item.get("rating") or 0
        )
    elif media_type == "Series":
        full_item = next(
            (dict(row) for row in database.get_series() if row["id"] == media_id),
            item
        )
        database.update_series(
            media_id,
            full_item.get("title", ""),
            full_item.get("release_year"),
            full_item.get("genre", ""),
            full_item.get("country", ""),
            full_item.get("synopsis", ""),
            full_item.get("poster"),
            full_item.get("total_seasons") or 1,
            full_item.get("total_episodes") or 0,
            full_item.get("watched_episodes") or 0,
            status,
            full_item.get("rating") or 0
        )
    else:
        raise ValueError(f"Unknown media type: {media_type}")


def favorite_control(media_type, media_id, key):
    is_fav_fn = getattr(database, "is_favorite", None)
    set_fav_fn = getattr(database, "set_favorite", None)
    if not callable(is_fav_fn):
        st.caption("☆ Favorites belum didukung di database ini.")
        return
    current = bool(is_fav_fn(media_type, media_id))
    label = "⭐ Remove Favorite" if current else "☆ Add Favorite"
    if st.button(label, key=key):
        if callable(set_fav_fn):
            set_fav_fn(media_type, media_id, not current)
        else:
            toggle_fn = getattr(database, "toggle_favorite", None)
            if callable(toggle_fn):
                toggle_fn(media_type, media_id)
            else:
                st.warning("Fungsi simpan favorit tidak tersedia di database.py.")
                return
        st.rerun()


def render_media_card(item, prefix="media"):
    media_type = item.get("media_type", "Movie")
    media_id = item.get("id")

    with st.container(border=True):
        left, right = st.columns([1, 4])

        with left:
            show_poster(item["poster"], 135)

        with right:
            st.subheader(item.get("title") or "Untitled")
            st.caption(
                f"{media_type} • {val(item.get('release_year'))} • "
                f"{val(item.get('genre'), 'Unknown genre')}"
            )
            status_val = item.get("status") or "Unknown"
            rating_val = item.get("rating") or 0
            st.write(f"Status: **{status_val}**")
            st.write(
                f"Rating: ⭐ {rating_val}/10"
                if rating_val
                else "Rating: Not rated"
            )

            if media_type == "Movie":
                runtime_val = item.get("runtime") or 0
                st.caption(
                    f"Runtime: {runtime_val} minutes"
                    if runtime_val
                    else "Runtime not available"
                )
            else:
                total = item.get("total_episodes") or 0
                watched = item.get("watched_episodes") or 0
                st.progress(progress(watched, total))
                st.caption(f"{watched}/{total} episodes watched")

            watch_info = get_watch_date_info(media_type, media_id)
            s_date = watch_info["start_date"]
            e_date = watch_info["end_date"]
            if s_date or e_date or watch_info["watched_year"]:
                if s_date and e_date:
                    label_watch = f"{s_date} → {e_date}"
                elif s_date:
                    label_watch = f"Mulai {s_date}"
                elif e_date:
                    label_watch = f"Selesai {e_date}"
                else:
                    label_watch = f"Tahun {watch_info['watched_year']}"
                st.caption(f"🗓️ Nonton: {label_watch}")
            synopsis_text = item.get("synopsis") or item.get("description") or ""
            if synopsis_text:
                with st.expander("Synopsis / Description"):
                    st.write(synopsis_text)

            favorite_control(
                media_type,
                media_id,
                f"{prefix}_favorite_{media_type}_{media_id}"
            )


def make_chart_layout(fig):
    fig.update_layout(
        template="plotly_dark" if theme == "Dark" else "plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)"
    )
    return fig


def get_lan_ip():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def render_qr_img(data_text):
    try:
        import qrcode, base64
        qr = qrcode.QRCode(box_size=4, border=2)
        qr.add_data(data_text)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#111216", back_color="#f5f1e8")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f'<img src="data:image/png;base64,{b64}" alt="QR Code" style="width:148px;height:148px;border-radius:10px;border:1px solid var(--wl-border);" />'
    except Exception:
        api_url = "https://api.qrserver.com/v1/create-qr-code/?size=150x150&data=" + urllib.parse.quote(data_text)
        return f'<img src="{api_url}" alt="QR Code" style="width:148px;height:148px;border-radius:10px;border:1px solid var(--wl-border);" />'


def page_title(title, subtitle=""):
    st.title(title)
    if subtitle:
        st.caption(subtitle)


# ==========================================
# TMDB API
# ==========================================

TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"


@st.cache_data(ttl=600, show_spinner=False)
def fetch_tmdb_data(api_key, endpoint, page=1, query="", extra_params=None):
    params = {
        "api_key": api_key,
        "language": "id-ID",
        "page": page
    }
    if query:
        params["query"] = query
    if extra_params:
        params.update(extra_params)

    url = f"{TMDB_BASE_URL}/{endpoint}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": "Watchlog/1.9"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def get_tmdb_trailer(title, year, media_type, api_key, tmdb_id=None):
    if not api_key:
        return None, "no_key"

    candidate_ids = []
    if tmdb_id:
        candidate_ids.append(int(tmdb_id))

    try:
        search_endpoint = "search/tv" if media_type == "tv" else "search/movie"
        params = {"first_air_date_year" if media_type == "tv" else "year": int(year)} if year else None
        search_data = fetch_tmdb_data(api_key, search_endpoint, query=title, extra_params=params)
        results = search_data.get("results", [])
        if not results:
            search_data = fetch_tmdb_data(api_key, search_endpoint, query=title)
            results = search_data.get("results", [])

        for item in results[:3]:
            iid = item.get("id")
            if iid and int(iid) not in candidate_ids:
                candidate_ids.append(int(iid))
    except Exception:
        pass

    if not candidate_ids:
        return None, "not_found"

    youtube_types_priority = ["Trailer", "Teaser", "Clip", "Featurette"]
    lang_attempts = [
        {"language": "en-US"},
        {"language": "id-ID"},
        None,
    ]

    last_error = None
    for cid in candidate_ids:
        collected = []
        for params in lang_attempts:
            try:
                videos_data = fetch_tmdb_data(
                    api_key,
                    f"{media_type}/{cid}/videos",
                    extra_params=params
                )
                for v in videos_data.get("results", []):
                    if v.get("site") == "YouTube" and v.get("key"):
                        collected.append(v)
            except Exception as exc:
                last_error = exc

        if collected:
            for vtype in youtube_types_priority:
                official = next(
                    (v for v in collected if v.get("type") == vtype and v.get("official")),
                    None
                )
                if official:
                    return official, "ok"
                any_match = next((v for v in collected if v.get("type") == vtype), None)
                if any_match:
                    return any_match, "ok"
            return collected[0], "ok"

    if last_error is not None:
        return None, "error"
    return None, "no_trailer"


def render_trailer_player(trailer, status="ok", title=""):
    if status == "no_key":
        st.caption("Tambahkan TMDB API Key di Settings untuk memuat trailer.")
        return
    if status == "not_found":
        st.info("Judul tidak ditemukan di TMDB.")
        return
    if status == "error":
        st.warning("Trailer belum dapat dimuat. Periksa koneksi internet dan TMDB API Key.")
        return
    if not trailer:
        q = urllib.parse.quote_plus(f"{title} official trailer")
        st.info("Trailer resmi belum tersedia di TMDB.")
        st.markdown(f"[Cari trailer di YouTube](https://www.youtube.com/results?search_query={q})")
        return

    key = trailer["key"]
    watch_url = f"https://www.youtube.com/watch?v={key}"
    embed_url = f"https://www.youtube-nocookie.com/embed/{key}?rel=0"
    st.markdown(
        f"""
        <div style="position:relative;width:100%;padding-top:56.25%;border-radius:14px;overflow:hidden;border:1px solid rgba(212,175,106,0.35);background:#090a0e;">
          <iframe src="{embed_url}" title="{html.escape(str(trailer.get('name') or 'Trailer'))}"
            style="position:absolute;inset:0;width:100%;height:100%;border:0;"
            allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
            allowfullscreen></iframe>
        </div>
        """,
        unsafe_allow_html=True
    )
    st.caption(f"Trailer ({trailer.get('type', 'Video')}): {trailer.get('name', 'Official Trailer')} · [Buka di YouTube]({watch_url})")


def render_title_trailer(title, year, media_type, api_key, widget_key, tmdb_id=None, auto_load=False):
    if not api_key:
        st.caption("Tambahkan TMDB API Key di Settings untuk memuat trailer.")
        return

    state_key = f"trailer_loaded_{widget_key}"
    if auto_load:
        st.session_state[state_key] = True

    if not auto_load:
        if st.button("▶ Load Trailer", key=f"load_trailer_{widget_key}"):
            st.session_state[state_key] = True

    if not st.session_state.get(state_key):
        st.caption("Klik Load Trailer untuk mencari trailer resmi.")
        return

    trailer, status = get_tmdb_trailer(title, year, media_type, api_key, tmdb_id=tmdb_id)
    render_trailer_player(trailer, status=status, title=title)


def download_tmdb_poster(poster_path):
    if not poster_path:
        return None
    url = f"{TMDB_IMAGE_BASE}{poster_path}"
    request = urllib.request.Request(url, headers={"User-Agent": "Watchlog/1.9"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            content = response.read()
        extension = os.path.splitext(poster_path)[1].lower() or ".jpg"
        filename = f"tmdb_{uuid.uuid4().hex}{extension}"
        local_path = os.path.join(POSTERS_DIR, filename)
        with open(local_path, "wb") as file:
            file.write(content)
        return local_path
    except Exception:
        return None


TMDB_GENRES = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime",
    99: "Documentary", 18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History",
    27: "Horror", 10402: "Music", 9648: "Mystery", 10749: "Romance",
    878: "Science Fiction", 10770: "TV Movie", 53: "Thriller", 10752: "War", 37: "Western"
}

TMDB_TV_GENRES = {
    10759: "Action & Adventure", 10762: "Kids", 10763: "News", 10764: "Reality",
    10765: "Sci-Fi & Fantasy", 10766: "Soap", 10767: "Talk", 10768: "War & Politics",
    10770: "TV Movie", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
    18: "Drama", 10751: "Family", 9648: "Mystery"
}


# ==========================================
# THEME & VISUAL SYSTEM
# ==========================================

if theme == "Dark":
    bg, panel, text_color, muted, border = "#141414", "#181818", "#ffffff", "#b3b3b3", "#2a2a2a"
else:
    bg, panel, text_color, muted, border = "#f5f5f5", "#ffffff", "#141414", "#595959", "#e0e0e0"

accent_color = settings.get("accent_color", "#e50914")
if accent_color not in ["#e50914", "#e5a93c", "#38bdf8", "#a78bfa", "#34d399", "#c9a86a"]:
    accent_color = "#e50914"
layout_density = settings.get("layout_density", "Comfortable")
corner_style = settings.get("corner_style", "Rounded")
density_css = "1.15rem" if layout_density == "Compact" else "1.7rem"
radius_css = "10px" if corner_style == "Soft" else "18px"

if theme == "Dark":
    orb_1 = "rgba(212, 175, 106, 0.24)"
    orb_2 = "rgba(124, 92, 255, 0.16)"
    orb_3 = "rgba(56, 189, 248, 0.09)"
    grid_line = "rgba(212, 175, 106, 0.045)"
    header_bg = "rgba(7, 8, 12, 0.72)"
    sidebar_bg = "linear-gradient(180deg, rgba(20, 21, 29, 0.96) 0%, rgba(10, 11, 16, 0.98) 100%)"
    card_bg = "linear-gradient(155deg, rgba(255, 255, 255, 0.055) 0%, rgba(19, 20, 28, 0.88) 48%, rgba(10, 11, 16, 0.96) 100%)"
    gold_foil = "linear-gradient(125deg, #f3dfb0 0%, #d4af6a 42%, #9a7438 78%, #ebd096 100%)"
    input_bg = "rgba(16, 17, 24, 0.85)"
    shadow_card = "0 18px 44px rgba(0, 0, 0, 0.52), inset 0 1px 0 rgba(255, 255, 255, 0.08)"
else:
    orb_1 = "rgba(182, 140, 68, 0.18)"
    orb_2 = "rgba(124, 92, 255, 0.08)"
    orb_3 = "rgba(56, 189, 248, 0.06)"
    grid_line = "rgba(140, 108, 52, 0.06)"
    header_bg = "rgba(245, 240, 230, 0.78)"
    sidebar_bg = "linear-gradient(180deg, rgba(255, 253, 249, 0.98) 0%, rgba(244, 238, 226, 0.98) 100%)"
    card_bg = "linear-gradient(155deg, rgba(255, 255, 255, 0.96) 0%, rgba(250, 246, 238, 0.92) 100%)"
    gold_foil = "linear-gradient(125deg, #b88b3a 0%, #8f6724 55%, #c9a45c 100%)"
    input_bg = "rgba(255, 255, 255, 0.9)"
    shadow_card = "0 14px 34px rgba(28, 25, 21, 0.09), inset 0 1px 0 rgba(255, 255, 255, 0.9)"

st.markdown(f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Playfair+Display:wght@600;700&display=swap');

:root {{
  --wl-accent: {accent_color};
  --wl-bg: {bg};
  --wl-panel: {panel};
  --wl-text: {text_color};
  --wl-muted: {muted};
  --wl-border: {border};
  --wl-radius: {"8px" if corner_style == "Soft" else "14px"};
}}

/* Editorial Cinema Studio — crisp, balanced, production-grade */
.stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"], section.main {{
  background: var(--wl-bg) !important;
  color: var(--wl-text) !important;
  font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif !important;
  -webkit-font-smoothing: antialiased;
}}

[data-testid="stHeader"] {{
  background: color-mix(in srgb, var(--wl-bg) 92%, transparent) !important;
  backdrop-filter: blur(8px) !important;
  border-bottom: 1px solid var(--wl-border) !important;
}}

[data-testid="stMain"] .block-container {{
  max-width: 1340px !important;
  padding-top: {"1.15rem" if layout_density == "Compact" else "1.9rem"} !important;
  padding-bottom: 4.5rem !important;
}}

h1, h2, h3, .wl-home-title, .wl-banner-title, .wl-hero-title {{
  font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif !important;
  letter-spacing: -0.025em !important;
  font-weight: 800 !important;
}}

/* Sidebar navigation rail */
[data-testid="stSidebar"] {{
  background: #0b0b0b !important;
  border-right: 1px solid #222222 !important;
}}
[data-testid="stSidebar"] .stButton > button[kind="secondary"] {{
  background: transparent !important;
  border: none !important;
  border-left: 3px solid transparent !important;
  border-radius: 0 6px 6px 0 !important;
  color: #b3b3b3 !important;
  text-align: left !important;
  justify-content: flex-start !important;
  font-weight: 500 !important;
  font-size: 0.9rem !important;
  padding: 0.45rem 0.78rem !important;
}}
[data-testid="stSidebar"] .stButton > button[kind="secondary"]:hover {{
  color: #ffffff !important;
  background: rgba(255, 255, 255, 0.06) !important;
}}
[data-testid="stSidebar"] .stButton > button[kind="primary"] {{
  background: rgba(229, 9, 20, 0.14) !important;
  border: none !important;
  border-left: 3px solid var(--wl-accent) !important;
  border-radius: 0 6px 6px 0 !important;
  color: #ffffff !important;
  font-weight: 700 !important;
}}

/* Surfaces */
[data-testid="stMetric"], [data-testid="stExpander"], [data-testid="stForm"],
[data-testid="stVerticalBlockBorderWrapper"] > div, [data-testid="stPlotlyChart"],
[data-testid="stDataFrame"] {{
  background: var(--wl-panel) !important;
  border: 1px solid var(--wl-border) !important;
  border-radius: 6px !important;
  box-shadow: none !important;
}}
[data-testid="stMetricValue"] {{
  font-family: 'Inter', sans-serif !important;
  font-weight: 800 !important;
  font-variant-numeric: tabular-nums !important;
}}

/* Controls */
.stButton > button, [data-testid="stFormSubmitButton"] button, [data-testid="stDownloadButton"] button {{
  border-radius: 4px !important;
  border: 1px solid rgba(255,255,255,0.22) !important;
  background: rgba(109,109,110,0.45) !important;
  color: #ffffff !important;
  font-weight: 600 !important;
  font-size: 0.88rem !important;
  transition: background-color 0.15s ease, transform 0.15s ease !important;
}}
.stButton > button:hover, [data-testid="stFormSubmitButton"] button:hover, [data-testid="stDownloadButton"] button:hover {{
  background: rgba(109,109,110,0.75) !important;
  border-color: #ffffff !important;
}}
[data-testid="stMain"] .stButton > button[kind="primary"],
[data-testid="stMain"] [data-testid="stFormSubmitButton"] button[kind="primary"] {{
  background: var(--wl-accent) !important;
  border: 1px solid var(--wl-accent) !important;
  color: #ffffff !important;
  font-weight: 700 !important;
}}
[data-testid="stMain"] .stButton > button[kind="primary"]:hover {{
  background: #f40612 !important;
}}

/* Inputs */
.stTextInput input, .stTextArea textarea, .stNumberInput input,
.stSelectbox [data-baseweb="select"] > div {{
  background: #1f1f1f !important;
  border: 1px solid #333333 !important;
  border-radius: 4px !important;
  color: #ffffff !important;
}}

/* Netflix full-bleed cinema hero */
.wl-hero {{
  position: relative;
  min-height: 410px;
  border-radius: 8px;
  overflow: hidden;
  border: 1px solid #262626;
  background-size: cover;
  background-position: center 20%;
  margin-bottom: 14px;
  display: flex;
  align-items: flex-end;
}}
.wl-hero-vignette {{
  position: relative;
  z-index: 2;
  width: 100%;
  padding: 44px 42px 38px;
  background: linear-gradient(90deg, rgba(20,20,20,0.96) 0%, rgba(20,20,20,0.72) 55%, rgba(20,20,20,0.12) 100%),
              linear-gradient(0deg, rgba(20,20,20,0.98) 0%, rgba(20,20,20,0.0) 45%);
}}
.wl-hero-content {{
  max-width: 620px;
}}
.wl-hero-title {{
  font-size: clamp(2.1rem, 3.6vw, 3.1rem);
  line-height: 1.05;
  font-weight: 900;
  color: #ffffff;
  margin: 10px 0 12px;
}}
.wl-hero-copy {{
  color: #e5e5e5;
  font-size: 0.98rem;
  line-height: 1.55;
}}
.wl-pill {{
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--wl-accent);
  color: #ffffff;
  padding: 3px 9px;
  border-radius: 3px;
  font-size: 0.68rem;
  font-weight: 800;
  letter-spacing: 0.14em;
}}

.wl-row-heading {{
  font-family: 'Inter', sans-serif;
  font-size: 1.18rem;
  font-weight: 700;
  color: #f5f5f5;
  margin: 28px 0 12px;
  padding-bottom: 0;
  border-bottom: none;
  display: flex;
  align-items: center;
  gap: 8px;
}}
.wl-row-heading::before {{
  content: "";
  width: 4px;
  height: 18px;
  background: var(--wl-accent);
  border-radius: 2px;
  display: inline-block;
}}

[data-testid="stImage"] img {{
  border-radius: 6px !important;
  border: 1px solid #262626 !important;
  transition: transform 0.22s ease, border-color 0.22s ease !important;
}}
[data-testid="stImage"] img:hover {{
  transform: scale(1.03) !important;
  border-color: #ffffff !important;
}}

/* Section headers */
.wl-banner {{
  padding: 4px 0 14px 0;
  margin-bottom: 20px;
  border-bottom: 1px solid #262626;
}}
.wl-banner-title {{
  font-size: 1.85rem;
  font-weight: 800;
  line-height: 1.15;
  margin: 0 0 4px 0;
}}

.wl-insight-card {{
  padding: 16px 20px;
  border-radius: 6px;
  background: #181818;
  border: 1px solid #2a2a2a;
  border-left: 4px solid var(--wl-accent);
  margin: 14px 0 20px 0;
}}
.wl-insight-card h4 {{ margin: 0 0 6px 0; font-size: 0.9rem; color: var(--wl-accent); }}
.wl-insight-card p {{ margin: 0; line-height: 1.62; font-size: 0.92rem; }}

/* Ledger KPI strip */
.wl-kpi-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(136px, 1fr));
  background: #181818;
  border: 1px solid #2a2a2a;
  border-radius: 6px;
  overflow: hidden;
  margin: 16px 0 22px 0;
}}
.wl-kpi-tile {{
  padding: 14px 18px;
  border-right: 1px solid #2a2a2a;
}}
.wl-kpi-tile:last-child {{ border-right: none; }}
.wl-kpi-label {{ font-size: 0.69rem; text-transform: uppercase; letter-spacing: 0.12em; color: #b3b3b3; font-weight: 700; }}
.wl-kpi-val {{
  font-family: 'Inter', sans-serif;
  font-size: 1.68rem;
  font-weight: 800;
  line-height: 1.2;
  margin-top: 3px;
  color: #ffffff;
  font-variant-numeric: tabular-nums;
}}

@media (max-width: 768px) {{
  [data-testid="stMain"] .block-container {{
    padding-left: 0.95rem !important;
    padding-right: 0.95rem !important;
    padding-top: 1.05rem !important;
  }}
  .wl-hero {{ grid-template-columns: 1fr; }}
  .wl-hero-media {{ min-height: 200px; border-left: none; border-top: 1px solid var(--wl-border); }}
  .wl-hero-content {{ padding: 22px; }}
  .wl-kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .wl-kpi-tile {{ border-bottom: 1px solid var(--wl-border); }}
  .stButton > button, [data-testid="stFormSubmitButton"] button {{ min-height: 44px !important; }}
}}
</style>
""", unsafe_allow_html=True)


# ==========================================
# COMMUNITY ACCOUNT ACCESS
# ==========================================

if "social_user" not in st.session_state:
    st.session_state.social_user = None

if st.session_state.social_user is None:
    st.markdown("## 🎬 Watchlog Community")
    st.caption("Masuk atau buat akun untuk menggunakan fitur komunitas.")
    tab_login, tab_register = st.tabs(["Masuk", "Daftar"])
    with tab_login:
        with st.form("social_login_form"):
            lu = st.text_input("Username")
            lp = st.text_input("Password", type="password")
            login = st.form_submit_button("Masuk", use_container_width=True)
        if login:
            account = database.social_login(lu, lp)
            if account:
                st.session_state.social_user = account
                st.rerun()
            else:
                st.error("Username atau password salah.")
    with tab_register:
        with st.form("social_register_form"):
            ru = st.text_input("Username (3–24 karakter)")
            rd = st.text_input("Nama tampilan")
            rp = st.text_input("Password (minimal 8 karakter)", type="password")
            rc = st.text_input("Ulangi password", type="password")
            register = st.form_submit_button("Buat Akun", use_container_width=True)
        if register:
            if rp != rc:
                st.error("Konfirmasi password tidak sama.")
            else:
                ok, result = database.social_register(ru, rd, rp)
                if ok:
                    st.session_state.social_user = result
                    st.rerun()
                else:
                    st.error(result)
    st.info("Akun komunitas terpisah dari library pribadi lama. Database tontonan yang sudah ada tidak dihapus.")
    st.stop()

current_social_user = database.social_get_user(st.session_state.social_user["id"])
if not current_social_user:
    st.session_state.social_user = None
    st.rerun()
st.session_state.social_user = current_social_user


# ==========================================
# NAVIGATION
# ==========================================

PAGE_GROUPS = {
    "Beranda": ["Dashboard", "Upcoming"],
    "Koleksi Saya": ["Movies", "Series & Dramas", "Dropped", "Collections", "Favorites"],
    "Aktivitas": ["Watchlist", "Watch History", "Seasons & Episodes", "Watch Calendar", "Watch Diary", "Reviews"],
    "Statistik": ["Recap", "Statistics", "Yearly Wrapped", "Profile & Achievements", "Watchlog Lab", "AI Penilaian", "Chat AI"],
    "Jelajahi": [
        "Discover", "Mood Matchmaker", "Global Search", "Compare Movies",
        "Personal Recommendations", "Actors & Directors", "Movie Quiz"
    ],
    "Komunitas": ["Social Hub"],
    "Lainnya": ["Settings"],
}

PAGE_ICONS = {
    "Dashboard": "🏠", "Upcoming": "🗓️",
    "Movies": "🎬", "Series & Dramas": "📺", "Dropped": "⏸️",
    "Collections": "📚", "Favorites": "⭐", "Watchlist": "🔖",
    "Watch History": "🕘", "Seasons & Episodes": "🍿",
    "Watch Calendar": "📅", "Watch Diary": "📔", "Reviews": "✍️",
    "Recap": "🧾", "Statistics": "📊", "Yearly Wrapped": "🏆",
    "Profile & Achievements": "👤", "Watchlog Lab": "🧪", "AI Penilaian": "🤖", "Chat AI": "💬", "Discover": "🧭",
    "Mood Matchmaker": "🎛️", "Global Search": "🔎", "Compare Movies": "⚖️",
    "Personal Recommendations": "💡", "Actors & Directors": "🎭",
    "Movie Quiz": "❓", "Social Hub": "👥", "Settings": "⚙️",
}

ALL_PAGES = [page_name for page_names in PAGE_GROUPS.values() for page_name in page_names]
if "nav_page" not in st.session_state or st.session_state.nav_page not in ALL_PAGES:
    st.session_state.nav_page = "Dashboard"

with st.sidebar:
    st.markdown(
        """
        <div style="display:flex;align-items:center;gap:10px;margin:2px 0 14px;">
          <div style="width:40px;height:40px;border-radius:12px;background:#e50914;display:flex;align-items:center;justify-content:center;font-size:22px;font-weight:900;color:#fff;box-shadow:0 4px 14px rgba(229,9,20,0.45);">N</div>
          <div><div style="font-size:1.25rem;font-weight:900;letter-spacing:-1px;line-height:1.1;">WATCHLOG</div>
          <div style="font-size:.62rem;letter-spacing:1.7px;color:#8b98aa;font-weight:750;">CINEMA LIBRARY</div></div>
        </div>
        """,
        unsafe_allow_html=True
    )
    st.caption(f"Hai, {html.escape(str(settings.get('name', 'User')))}")
    st.divider()

    for group_name, page_names in PAGE_GROUPS.items():
        st.markdown(
            f"<div style='font-size:.68rem;font-weight:850;letter-spacing:1.3px;color:#8b98aa;margin:12px 0 5px 3px;'>{html.escape(group_name.upper())}</div>",
            unsafe_allow_html=True
        )
        for page_name in page_names:
            icon = PAGE_ICONS.get(page_name, "📄")
            is_active = st.session_state.nav_page == page_name
            if st.button(
                f"{icon}  {page_name}",
                key=f"nav_{page_name}",
                use_container_width=True,
                type="primary" if is_active else "secondary"
            ):
                st.session_state.nav_page = page_name
                st.rerun()

    st.divider()
    profile_photo = settings.get("profile_photo")
    if profile_photo and os.path.exists(profile_photo):
        st.image(profile_photo, width=64)
    st.caption(f"Community: @{current_social_user['username']}")
    lan_url = f"http://{get_lan_ip()}:8501"
    with st.expander("📱 Akses dari HP"):
        st.caption("1 Wi-Fi / hotspot yang sama:")
        st.code(lan_url, language="text")
        st.markdown(f'<div style="display:flex;justify-content:center;padding:4px 0;">{render_qr_img(lan_url)}</div>', unsafe_allow_html=True)
        st.caption("Jalankan: `streamlit run app.py --server.address 0.0.0.0`")
    if st.button("↪ Keluar", key="social_logout", use_container_width=True):
        st.session_state.social_user = None
        st.rerun()

page = st.session_state.nav_page


# ==========================================
# DASHBOARD
# ==========================================

if page == "Dashboard":

    all_media = get_all_media()
    watching = [x for x in all_media if x.get("status") == "Currently Watching"]
    planned = [x for x in all_media if x.get("status") == "Plan to Watch"]
    completed = [x for x in all_media if x.get("status") == "Completed"]
    dropped = [x for x in all_media if x.get("status") == "Dropped"]
    key = str(settings.get("tmdb_api_key", "")).strip()

    st.markdown('<div class="wl-home-kicker">YOUR PERSONAL STREAMING UNIVERSE</div>', unsafe_allow_html=True)
    st.markdown('<div class="wl-home-title">Discover your next favorite.</div>', unsafe_allow_html=True)
    st.markdown('<div class="wl-home-sub">Explore movies and series, keep your watchlist close, and continue where you left off.</div>', unsafe_allow_html=True)

    search_col, _ = st.columns([2, 3])
    with search_col:
        home_query = st.text_input("", placeholder="Search movies, series, people...", label_visibility="collapsed", key="home_global_search")

    def home_title(item):
        return item.get("title") or item.get("name") or "Untitled"

    def home_year(item):
        raw_date = item.get("release_date") or item.get("first_air_date") or ""
        return raw_date[:4] if raw_date else "Tahun tidak diketahui"

    def select_home_title(item):
        st.session_state["home_selected_tmdb"] = dict(item)

    def render_home_row(title, items, row_key):
        if not items:
            return
        st.markdown(f'<div class="wl-row-heading">{html.escape(title)}</div>', unsafe_allow_html=True)
        cols = st.columns(5)
        for idx, item in enumerate(items[:10]):
            with cols[idx % 5]:
                poster = item.get("poster_path")
                if poster:
                    st.image(f"{TMDB_IMAGE_BASE}{poster}", use_container_width=True)
                else:
                    st.markdown("🎬")
                name = home_title(item)
                media_label = "Series" if item.get("media_type") == "tv" else "Movie"
                rating = item.get("vote_average")
                st.markdown(f"**{html.escape(str(name))[:42]}**")
                st.caption(f"{home_year(item)} · {media_label}" + (f" · ⭐ {float(rating):.1f}" if rating else ""))
                st.button(
                    "More info",
                    key=f"{row_key}_{item.get('id', idx)}",
                    use_container_width=True,
                    on_click=select_home_title,
                    args=(dict(item),)
                )

    if key:
        try:
            trending_data = fetch_tmdb_data(key, "trending/all/week", extra_params={"time_window": "week"})
            trending = [x for x in trending_data.get("results", []) if x.get("media_type") in ("movie", "tv")]
            popular_movies = fetch_tmdb_data(key, "movie/popular").get("results", [])
            popular_tv = [{**x, "media_type": "tv"} for x in fetch_tmdb_data(key, "tv/popular").get("results", [])]

            hero = next((x for x in trending if x.get("backdrop_path")), None)
            if hero:
                hero_backdrop = f"https://image.tmdb.org/t/p/original{hero['backdrop_path']}"
                st.markdown(f"""
                <section class="wl-hero" style="background-image:url('{hero_backdrop}')">
                  <div class="wl-hero-vignette">
                    <div class="wl-hero-content">
                      <span class="wl-pill">N · TOP TRENDING</span>
                      <div class="wl-hero-title">{html.escape(str(home_title(hero)))}</div>
                      <div class="wl-hero-copy">{html.escape(str(hero.get("overview") or ""))[:260]}</div>
                    </div>
                  </div>
                </section>
                """, unsafe_allow_html=True)
                st.button("Explore featured title", key="home_featured_more", on_click=select_home_title, args=(dict(hero),))

            if home_query.strip():
                search_data = fetch_tmdb_data(key, "search/multi", query=home_query.strip(), extra_params={"include_adult": "false"})
                search_results = [x for x in search_data.get("results", []) if x.get("media_type") in ("movie", "tv") and x.get("poster_path")][:10]
                render_home_row(f'Search results for “{home_query.strip()}”', search_results, "home_search")

            render_home_row("Trending Now", trending, "home_trending")
            render_home_row("Popular Movies", popular_movies, "home_pop_movies")
            render_home_row("Popular Series", popular_tv, "home_pop_tv")
        except Exception as exc:
            with st.container(border=True):
                st.caption("Katalog TMDB sedang tidak dapat dijangkau (DNS/koneksi offline). Library lokal tetap aktif.")
                st.caption(f"Detail: {exc}")
                if st.button("Coba muat ulang TMDB", key="retry_tmdb_dash"):
                    fetch_tmdb_data.clear()
                    st.rerun()
    else:
        st.info("Tambahkan TMDB API Key di Settings untuk mengaktifkan katalog trending & pencarian global.")

    if watching:
        st.markdown('<div class="wl-row-heading">Continue Watching</div>', unsafe_allow_html=True)
        for item in watching:
            media_type = item.get("media_type", "Movie")
            media_id = int(item.get("id"))
            saved_progress = database.get_viewing_progress(media_type, media_id)
            with st.container(border=True):
                left, mid, right = st.columns([1, 3, 2])
                with left:
                    show_poster(item.get("poster"), 105)
                with mid:
                    st.markdown(f"**{html.escape(str(item.get('title', 'Untitled')))}**")
                    st.caption(f"{media_type} · {val(item.get('release_year'))}")
                    if media_type == "Series":
                        total_eps = int(item.get("total_episodes") or 0)
                        watched_eps = int(item.get("watched_episodes") or 0)
                        st.progress(progress(watched_eps, total_eps))
                        st.caption(f"{watched_eps}/{total_eps} episode")
                    else:
                        total_m = int((saved_progress or {}).get("total_minutes") or item.get("runtime") or 0)
                        curr_m = int((saved_progress or {}).get("current_minute") or 0)
                        if total_m:
                            st.progress(progress(curr_m, total_m))
                            st.caption(f"{curr_m}/{total_m} menit")
                with right:
                    if media_type == "Series":
                        if st.button("Buka tracker episode", key=f"dash_ep_{media_id}", use_container_width=True):
                            st.session_state.nav_page = "Seasons & Episodes"
                            st.rerun()

    favorite_total = len(database.get_favorites())
    total_minutes = sum(
        int(x.get("runtime") or 0) if x.get("media_type") == "Movie" and x.get("status") == "Completed"
        else int(x.get("total_minutes") or 0)
        for x in all_media
    )

    st.markdown('<div class="wl-row-heading">Your Watchlog · At a glance</div>', unsafe_allow_html=True)
    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("All Titles", len(all_media))
    c2.metric("Completed", len(completed))
    c3.metric("Watching Now", len(watching))
    c4.metric("Watchlist", len(planned))
    c5.metric("Favorites", favorite_total)
    c6.metric("Watch Time", f"{round(total_minutes / 60, 1)} h")
    if dropped:
        st.caption(f"Kamu juga punya {len(dropped)} judul berstatus Dropped.")

    selected_tmdb = st.session_state.get("home_selected_tmdb")
    if selected_tmdb:
        tmdb_id = selected_tmdb.get("id")
        is_tv = selected_tmdb.get("media_type") == "tv" or (
            "media_type" not in selected_tmdb and bool(selected_tmdb.get("name")) and not selected_tmdb.get("title")
        )
        media_kind = "tv" if is_tv else "movie"
        title_text = selected_tmdb.get("title") or selected_tmdb.get("name") or "Untitled"
        raw_date = selected_tmdb.get("release_date") or selected_tmdb.get("first_air_date") or ""
        year_text = raw_date[:4] if raw_date else "N/A"
        rating_val = float(selected_tmdb.get("vote_average") or 0.0)
        overview_text = selected_tmdb.get("overview") or "Sinopsis belum tersedia."
        poster_path = selected_tmdb.get("poster_path")
        backdrop_path = selected_tmdb.get("backdrop_path")

        details = {}
        if key and tmdb_id:
            try:
                details = fetch_tmdb_data(key, f"{media_kind}/{int(tmdb_id)}", extra_params={"language": "en-US"})
            except Exception:
                details = {}

        genres_list = [g.get("name") for g in details.get("genres", []) if g.get("name")]
        if not genres_list:
            genre_map = TMDB_TV_GENRES if is_tv else TMDB_GENRES
            genres_list = [genre_map.get(g) for g in selected_tmdb.get("genre_ids", []) if genre_map.get(g)]
        genre_str = ", ".join(genres_list) if genres_list else "General"

        runtime_val = 0
        if not is_tv:
            runtime_val = int(details.get("runtime") or 0)
        else:
            ep_rts = details.get("episode_run_time") or []
            runtime_val = int(ep_rts[0]) if ep_rts else 45

        countries_list = [c.get("name") for c in details.get("production_countries", []) if c.get("name")]
        country_str = ", ".join(countries_list[:2])

        def _render_tmdb_detail_body():
            if backdrop_path:
                st.image(f"https://image.tmdb.org/t/p/w780{backdrop_path}", use_container_width=True)
            c_left, c_right = st.columns([1, 2.2])
            with c_left:
                if poster_path:
                    st.image(f"{TMDB_IMAGE_BASE}{poster_path}", use_container_width=True)
                else:
                    st.markdown("🎬")
            with c_right:
                st.markdown(f"### {html.escape(str(title_text))}")
                st.caption(
                    f"{'Series / TV' if is_tv else 'Movie'} · {year_text} · "
                    f"⭐ {rating_val:.1f}/10 · {html.escape(genre_str)}"
                )
                if not is_tv and runtime_val:
                    st.caption(f"Durasi: {runtime_val} menit")
                if is_tv:
                    seasons_cnt = details.get("number_of_seasons")
                    eps_cnt = details.get("number_of_episodes")
                    if seasons_cnt or eps_cnt:
                        st.caption(f"Seasons: {seasons_cnt or '?'} · Episodes: {eps_cnt or '?'}")
                st.write(overview_text)

                act1, act2, act3 = st.columns(3)
                year_int = int(year_text) if year_text.isdigit() else None
                if not is_tv:
                    existing_movies = {str(x["title"]).strip().lower() for x in database.get_movies()}
                    already_in = title_text.strip().lower() in existing_movies
                    if act1.button(
                        "✓ Di Watchlist" if already_in else "＋ Watchlist",
                        key=f"modal_add_m_{tmdb_id}",
                        disabled=already_in,
                        use_container_width=True,
                        type="primary"
                    ):
                        local_poster = download_tmdb_poster(poster_path)
                        database.add_movie(
                            title_text, year_int, genre_str, country_str,
                            runtime_val, overview_text, local_poster, "Plan to Watch", 0
                        )
                        st.success("Ditambahkan ke Watchlist Movies!")
                        st.rerun()
                else:
                    existing_series = {str(x["title"]).strip().lower() for x in database.get_series()}
                    already_in = title_text.strip().lower() in existing_series
                    if act1.button(
                        "✓ Di Watchlist" if already_in else "＋ Watchlist",
                        key=f"modal_add_s_{tmdb_id}",
                        disabled=already_in,
                        use_container_width=True,
                        type="primary"
                    ):
                        local_poster = download_tmdb_poster(poster_path)
                        database.add_series(
                            title_text, year_int, genre_str, country_str, overview_text,
                            local_poster, int(details.get("number_of_seasons") or 1),
                            int(details.get("number_of_episodes") or 0), 0, "Plan to Watch", 0
                        )
                        st.success("Ditambahkan ke Watchlist Series!")
                        st.rerun()

                if act2.button("▶ Trailer", key=f"modal_tr_btn_{tmdb_id}", use_container_width=True):
                    st.session_state[f"trailer_loaded_home_{tmdb_id}"] = True
                    st.rerun()

                if act3.button("✕ Tutup", key=f"modal_close_{tmdb_id}", use_container_width=True):
                    st.session_state.pop("home_selected_tmdb", None)
                    st.rerun()

            if st.session_state.get(f"trailer_loaded_home_{tmdb_id}"):
                render_title_trailer(title_text, year_int, media_kind, key, f"home_{tmdb_id}", tmdb_id=tmdb_id, auto_load=True)

        if hasattr(st, "dialog"):
            @st.dialog(f"Detail · {title_text[:45]}")
            def _tmdb_detail_dialog():
                _render_tmdb_detail_body()
            _tmdb_detail_dialog()
        else:
            with st.container(border=True):
                _render_tmdb_detail_body()


# ==========================================
# UPCOMING
# ==========================================

elif page == "Upcoming":
    page_title("Upcoming", "Discover upcoming movies and TV series from around the world.")
    st.session_state.setdefault("upcoming_movie_page", 1)
    st.session_state.setdefault("upcoming_tv_page", 1)

    saved_key = settings.get("tmdb_api_key", "")
    api_key = st.text_input("TMDB API Key", value=saved_key, type="password")
    col1, col2 = st.columns(2)
    if col1.button("Save API Key", use_container_width=True):
        settings["tmdb_api_key"] = api_key.strip()
        save_settings(settings)
        st.success("API Key saved.")
        st.rerun()
    if col2.button("Refresh Data", use_container_width=True):
        fetch_tmdb_data.clear()
        st.rerun()

    if not api_key.strip():
        st.info("Enter your TMDB API Key to see upcoming movies and series.")
    else:
        media_choice = st.radio("Choose category", ["Movies", "TV Series"], horizontal=True)
        if media_choice == "Movies":
            q = st.text_input("Search Movie", key="upcoming_movie_search")
            p = st.session_state.upcoming_movie_page
            data = fetch_tmdb_data(api_key.strip(), "search/movie" if q.strip() else "movie/upcoming", page=p, query=q.strip())
            existing = {str(x["title"]).strip().lower() for x in database.get_movies()}
            for m in data.get("results", []):
                with st.container(border=True):
                    l, r = st.columns([1, 4])
                    with l:
                        if m.get("poster_path"):
                            st.image(f"{TMDB_IMAGE_BASE}{m['poster_path']}", width=130)
                    with r:
                        st.subheader(m.get("title", "Untitled"))
                        st.caption(f"Release: {m.get('release_date') or 'N/A'} · ⭐ {m.get('vote_average', 0):.1f}/10")
                        st.write(m.get("overview") or "Synopsis not available.")
                        if m.get("title", "").strip().lower() in existing:
                            st.success("Already in your Movies collection.")
                        elif st.button("＋ Add to Watchlist", key=f"up_m_{m['id']}"):
                            poster = download_tmdb_poster(m.get("poster_path"))
                            yr = int(m["release_date"][:4]) if (m.get("release_date") or "")[:4].isdigit() else None
                            genres = ", ".join(TMDB_GENRES.get(g, "Other") for g in m.get("genre_ids", []))
                            database.add_movie(m.get("title", "Untitled"), yr, genres, "", 0, m.get("overview", ""), poster, "Plan to Watch", 0)
                            st.rerun()
        else:
            q = st.text_input("Search TV Series", key="upcoming_tv_search")
            p = st.session_state.upcoming_tv_page
            data = fetch_tmdb_data(
                api_key.strip(),
                "search/tv" if q.strip() else "discover/tv",
                page=p,
                query=q.strip(),
                extra_params=None if q.strip() else {"first_air_date.gte": date.today().isoformat(), "sort_by": "first_air_date.asc"}
            )
            existing = {str(x["title"]).strip().lower() for x in database.get_series()}
            for s in data.get("results", []):
                with st.container(border=True):
                    l, r = st.columns([1, 4])
                    with l:
                        if s.get("poster_path"):
                            st.image(f"{TMDB_IMAGE_BASE}{s['poster_path']}", width=130)
                    with r:
                        st.subheader(s.get("name", "Untitled"))
                        st.caption(f"First Air: {s.get('first_air_date') or 'N/A'} · ⭐ {s.get('vote_average', 0):.1f}/10")
                        st.write(s.get("overview") or "Synopsis not available.")
                        if s.get("name", "").strip().lower() in existing:
                            st.success("Already in your Series collection.")
                        elif st.button("＋ Add to Watchlist", key=f"up_s_{s['id']}"):
                            poster = download_tmdb_poster(s.get("poster_path"))
                            yr = int(s["first_air_date"][:4]) if (s.get("first_air_date") or "")[:4].isdigit() else None
                            genres = ", ".join(TMDB_TV_GENRES.get(g, "Other") for g in s.get("genre_ids", []))
                            database.add_series(s.get("name", "Untitled"), yr, genres, "", s.get("overview", ""), poster, 1, 0, 0, "Plan to Watch", 0)
                            st.rerun()


# ==========================================
# MOVIES
# ==========================================

elif page == "Movies":
    page_title("Movies", "Manage your movie collection.")
    with st.expander("＋ Add New Movie"):
        with st.form("add_movie_form", clear_on_submit=True):
            title = st.text_input("Movie Title")
            c1, c2 = st.columns(2)
            year = c1.number_input("Release Year", 1900, 2100, 2024)
            genre = c2.text_input("Genre")
            c3, c4 = st.columns(2)
            country = c3.text_input("Country")
            runtime = c4.number_input("Runtime (minutes)", 0, 1000, 0)
            synopsis = st.text_area("Synopsis")
            poster_file = st.file_uploader("Movie Poster", type=["png", "jpg", "jpeg", "webp"])
            c5, c6 = st.columns(2)
            status = c5.selectbox("Status", STATUSES)
            rating = c6.number_input("Rating", 0.0, 10.0, 0.0, step=0.5)
            if st.form_submit_button("Save Movie", use_container_width=True):
                if not title.strip():
                    st.error("Movie title is required.")
                else:
                    database.add_movie(title.strip(), int(year), genre, country, int(runtime), synopsis, save_poster(poster_file), status, rating)
                    st.success("Movie added.")
                    st.rerun()

    movies = [dict(m) for m in database.get_movies()]
    f_col1, f_col2, f_col3 = st.columns([2.5, 1.2, 1.3])
    search = f_col1.text_input(
        "🔍 Cari film",
        placeholder="Judul, genre, negara, atau tahun...",
        key="movies_search"
    )
    status_filter = f_col2.selectbox("Status", ["All"] + STATUSES, key="movies_status_filter")
    sort_by = f_col3.selectbox(
        "Urutkan",
        ["Terbaru (ID)", "Judul (A-Z)", "Rating Tertinggi", "Tahun Terbaru"],
        key="movies_sort_by"
    )

    q_movie = search.strip().lower()
    filtered_movies = [
        m for m in movies
        if (status_filter == "All" or m.get("status") == status_filter)
        and (
            not q_movie
            or q_movie in str(m.get("title") or "").lower()
            or q_movie in str(m.get("genre") or "").lower()
            or q_movie in str(m.get("country") or "").lower()
            or q_movie in str(m.get("release_year") or "").lower()
        )
    ]
    if sort_by == "Judul (A-Z)":
        filtered_movies.sort(key=lambda m: str(m.get("title") or "").lower())
    elif sort_by == "Rating Tertinggi":
        filtered_movies.sort(key=lambda m: float(m.get("rating") or 0), reverse=True)
    elif sort_by == "Tahun Terbaru":
        filtered_movies.sort(key=lambda m: int(m.get("release_year") or 0), reverse=True)
    else:
        filtered_movies.sort(key=lambda m: int(m.get("id") or 0), reverse=True)

    st.caption(f"Menampilkan {len(filtered_movies)} dari {len(movies)} film.")
    for movie in filtered_movies:
        item = dict(movie, media_type="Movie")
        render_media_card(item, "movie")
        col_edit, col_trailer = st.columns([1, 1])
        with col_edit:
            with st.expander(f"✏️ Edit / Hapus: {movie['title']}"):
                with st.form(f"edit_movie_form_{movie['id']}"):
                    e_title = st.text_input("Movie Title", value=movie["title"], key=f"em_t_{movie['id']}")
                    c1, c2 = st.columns(2)
                    e_year = c1.number_input("Release Year", 1900, 2100, int(movie["release_year"] or 2024), key=f"em_y_{movie['id']}")
                    e_genre = c2.text_input("Genre", value=movie["genre"] or "", key=f"em_g_{movie['id']}")
                    c3, c4 = st.columns(2)
                    e_country = c3.text_input("Country", value=movie["country"] or "", key=f"em_c_{movie['id']}")
                    e_runtime = c4.number_input("Runtime (minutes)", 0, 1000, int(movie["runtime"] or 0), key=f"em_r_{movie['id']}")
                    e_synopsis = st.text_area("Synopsis", value=movie["synopsis"] or "", key=f"em_s_{movie['id']}")
                    e_poster = st.file_uploader("Ganti Poster (opsional)", type=["png", "jpg", "jpeg", "webp"], key=f"em_p_{movie['id']}")
                    c5, c6 = st.columns(2)
                    cur_status_idx = STATUSES.index(movie["status"]) if movie["status"] in STATUSES else 0
                    e_status = c5.selectbox("Status", STATUSES, index=cur_status_idx, key=f"em_st_{movie['id']}")
                    e_rating = c6.number_input("Rating", 0.0, 10.0, float(movie["rating"] or 0.0), step=0.5, key=f"em_rt_{movie['id']}")
                    cur_watch = get_watch_date_info("Movie", movie["id"])
                    dw1, dw2, dw3 = st.columns(3)
                    e_start_date = dw1.text_input(
                        "Tanggal Mulai (YYYY-MM-DD)",
                        value=cur_watch["start_date"],
                        placeholder="contoh: 2026-12-18",
                        key=f"em_sd_{movie['id']}"
                    )
                    e_end_date = dw2.text_input(
                        "Tanggal Selesai (YYYY-MM-DD)",
                        value=cur_watch["end_date"],
                        placeholder="contoh: 2026-12-19",
                        key=f"em_ed_{movie['id']}"
                    )
                    e_watched_year = dw3.text_input(
                        "Tahun Nonton",
                        value=cur_watch["watched_year"],
                        placeholder="contoh: 2026",
                        key=f"em_wy_{movie['id']}"
                    )

                    if st.form_submit_button("💾 Simpan Perubahan", use_container_width=True, type="primary"):
                        if not e_title.strip():
                            st.error("Judul film tidak boleh kosong.")
                        else:
                            new_poster = save_poster(e_poster, movie["poster"])
                            database.update_movie(
                                movie["id"], e_title.strip(), int(e_year), e_genre, e_country,
                                int(e_runtime), e_synopsis, new_poster, e_status, e_rating
                            )
                            set_watch_date_info("Movie", movie["id"], e_start_date, e_end_date, e_watched_year)
                            st.success("Film berhasil diperbarui!")
                            st.rerun()
                if st.button("🗑️ Hapus Film", key=f"del_movie_{movie['id']}", use_container_width=True):
                    database.delete_movie(movie["id"])
                    st.rerun()
        with col_trailer:
            with st.expander(f"▶ Trailer: {movie['title']}"):
                render_title_trailer(movie["title"], movie["release_year"], "movie", str(settings.get("tmdb_api_key", "")).strip(), f"movie_{movie['id']}")


# ==========================================
# SERIES & DRAMAS
# ==========================================

elif page == "Series & Dramas":
    page_title("Series & Dramas", "Manage your TV series and dramas.")
    with st.expander("＋ Add New Series"):
        with st.form("add_series_form", clear_on_submit=True):
            title = st.text_input("Series Title")
            c1, c2 = st.columns(2)
            year = c1.number_input("Release Year", 1900, 2100, 2024)
            genre = c2.text_input("Genre")
            c3, c4 = st.columns(2)
            country = c3.text_input("Country")
            total_seasons = c4.number_input("Total Seasons", 1, 100, 1)
            total_episodes = st.number_input("Total Episodes", 0, 10000, 0)
            watched_episodes = st.number_input("Watched Episodes", 0, 10000, 0)
            total_minutes = st.number_input("Total Minutes Watched", 0, 100000, 0)
            synopsis = st.text_area("Synopsis")
            poster_file = st.file_uploader("Series Poster", type=["png", "jpg", "jpeg", "webp"])
            c5, c6 = st.columns(2)
            status = c5.selectbox("Status", STATUSES)
            rating = c6.number_input("Rating", 0.0, 10.0, 0.0, step=0.5)
            if st.form_submit_button("Save Series", use_container_width=True):
                if not title.strip():
                    st.error("Series title is required.")
                else:
                    database.add_series(title.strip(), int(year), genre, country, synopsis, save_poster(poster_file), int(total_seasons), int(total_episodes), int(watched_episodes), status, rating, int(total_minutes))
                    st.success("Series added.")
                    st.rerun()

    series_list = [dict(s) for s in database.get_series()]
    sf_col1, sf_col2, sf_col3 = st.columns([2.5, 1.2, 1.3])
    s_search = sf_col1.text_input(
        "🔍 Cari series / drama",
        placeholder="Judul, genre, negara, atau tahun...",
        key="series_search"
    )
    s_status_filter = sf_col2.selectbox("Status", ["All"] + STATUSES, key="series_status_filter")
    s_sort_by = sf_col3.selectbox(
        "Urutkan",
        ["Terbaru (ID)", "Judul (A-Z)", "Rating Tertinggi", "Tahun Terbaru"],
        key="series_sort_by"
    )

    q_series = s_search.strip().lower()
    filtered_series = [
        s for s in series_list
        if (s_status_filter == "All" or s.get("status") == s_status_filter)
        and (
            not q_series
            or q_series in str(s.get("title") or "").lower()
            or q_series in str(s.get("genre") or "").lower()
            or q_series in str(s.get("country") or "").lower()
            or q_series in str(s.get("release_year") or "").lower()
        )
    ]
    if s_sort_by == "Judul (A-Z)":
        filtered_series.sort(key=lambda s: str(s.get("title") or "").lower())
    elif s_sort_by == "Rating Tertinggi":
        filtered_series.sort(key=lambda s: float(s.get("rating") or 0), reverse=True)
    elif s_sort_by == "Tahun Terbaru":
        filtered_series.sort(key=lambda s: int(s.get("release_year") or 0), reverse=True)
    else:
        filtered_series.sort(key=lambda s: int(s.get("id") or 0), reverse=True)

    st.caption(f"Menampilkan {len(filtered_series)} dari {len(series_list)} series.")
    for s in filtered_series:
        render_media_card(dict(s, media_type="Series"), "series")
        with st.expander(f"✏️ Edit / Hapus: {s['title']}"):
            with st.form(f"edit_series_form_{s['id']}"):
                e_title = st.text_input("Series Title", value=s["title"], key=f"es_t_{s['id']}")
                c1, c2 = st.columns(2)
                e_year = c1.number_input("Release Year", 1900, 2100, int(s["release_year"] or 2024), key=f"es_y_{s['id']}")
                e_genre = c2.text_input("Genre", value=s["genre"] or "", key=f"es_g_{s['id']}")
                c3, c4 = st.columns(2)
                e_country = c3.text_input("Country", value=s["country"] or "", key=f"es_c_{s['id']}")
                e_seasons = c4.number_input("Total Seasons", 1, 100, int(s["total_seasons"] or 1), key=f"es_se_{s['id']}")
                c5, c6, c7 = st.columns(3)
                e_total_ep = c5.number_input("Total Episodes", 0, 10000, int(s["total_episodes"] or 0), key=f"es_te_{s['id']}")
                e_watched_ep = c6.number_input("Watched Episodes", 0, 10000, int(s["watched_episodes"] or 0), key=f"es_we_{s['id']}")
                e_mins = c7.number_input("Total Minutes Watched", 0, 100000, int(s.get("total_minutes") or 0) if isinstance(s, dict) else int(s["total_minutes"] or 0), key=f"es_m_{s['id']}")
                e_synopsis = st.text_area("Synopsis", value=s["synopsis"] or "", key=f"es_s_{s['id']}")
                e_poster = st.file_uploader("Ganti Poster (opsional)", type=["png", "jpg", "jpeg", "webp"], key=f"es_p_{s['id']}")
                c8, c9 = st.columns(2)
                cur_status_idx = STATUSES.index(s["status"]) if s["status"] in STATUSES else 0
                e_status = c8.selectbox("Status", STATUSES, index=cur_status_idx, key=f"es_st_{s['id']}")
                e_rating = c9.number_input("Rating", 0.0, 10.0, float(s["rating"] or 0.0), step=0.5, key=f"es_rt_{s['id']}")
                cur_watch_s = get_watch_date_info("Series", s["id"])
                sw1, sw2, sw3 = st.columns(3)
                e_start_date_s = sw1.text_input(
                    "Tanggal Mulai (YYYY-MM-DD)",
                    value=cur_watch_s["start_date"],
                    placeholder="contoh: 2026-12-01",
                    key=f"es_sd_{s['id']}"
                )
                e_end_date_s = sw2.text_input(
                    "Tanggal Selesai (YYYY-MM-DD)",
                    value=cur_watch_s["end_date"],
                    placeholder="contoh: 2026-12-19",
                    key=f"es_ed_{s['id']}"
                )
                e_watched_year_s = sw3.text_input(
                    "Tahun Nonton",
                    value=cur_watch_s["watched_year"],
                    placeholder="contoh: 2026",
                    key=f"es_wy_{s['id']}"
                )

                if st.form_submit_button("💾 Simpan Perubahan", use_container_width=True, type="primary"):
                    if not e_title.strip():
                        st.error("Judul series tidak boleh kosong.")
                    else:
                        new_poster = save_poster(e_poster, s["poster"])
                        database.update_series(
                            s["id"], e_title.strip(), int(e_year), e_genre, e_country,
                            e_synopsis, new_poster, int(e_seasons), int(e_total_ep),
                            int(e_watched_ep), e_status, e_rating
                        )
                        set_watch_date_info("Series", s["id"], e_start_date_s, e_end_date_s, e_watched_year_s)
                        st.success("Series berhasil diperbarui!")
                        st.rerun()
            if st.button("🗑️ Hapus Series", key=f"del_series_{s['id']}", use_container_width=True):
                database.delete_series(s["id"])
                st.rerun()


# ==========================================
# DROPPED
# ==========================================

elif page == "Dropped":
    page_title("Dropped", "Movies and series you decided not to continue.")
    dropped_items = [x for x in get_all_media() if x["status"] == "Dropped"]
    for item in dropped_items:
        render_media_card(item, "dropped")
        if st.button("Restore to Plan to Watch", key=f"restore_{item['media_type']}_{item['id']}"):
            update_media_status(item, "Plan to Watch")
            st.rerun()


# ==========================================
# COLLECTIONS
# ==========================================

elif page == "Collections":
    page_title("Collections", "Organize your titles into custom groups.")
    with st.expander("＋ Create Collection"):
        with st.form("create_collection", clear_on_submit=True):
            name = st.text_input("Collection Name")
            desc = st.text_area("Description")
            if st.form_submit_button("Create") and name.strip():
                database.add_collection(name, desc)
                st.rerun()
    for col in database.get_collections():
        with st.container(border=True):
            st.subheader(col["name"])
            st.caption(f"{col['total_items']} item(s)")
            for item in database.get_collection_items(col["id"]):
                st.write(f"• {item['title']} ({item['media_type']})")


# ==========================================
# FAVORITES
# ==========================================

elif page == "Favorites":
    page_title("⭐ Favorites", "Your favorite movies and series.")
    for item in database.get_favorites():
        render_media_card(dict(item), "fav")


# ==========================================
# WATCHLIST
# ==========================================

elif page == "Watchlist":
    page_title("Smart Watchlist", "Plan, prioritize, and organize your next titles.")
    get_wl = getattr(database, "get_watchlist_details", None)
    if callable(get_wl):
        watchlist_items = get_wl()
    else:
        watchlist_items = [
            dict(x, priority=x.get("priority") or "Normal")
            for x in get_all_media()
            if x.get("status") == "Plan to Watch"
        ]

    for item in watchlist_items:
        with st.container(border=True):
            l, r = st.columns([1, 4])
            with l:
                show_poster(item.get("poster"), 100)
            with r:
                st.subheader(item["title"])
                st.caption(f"{item['media_type']} • Priority: {item.get('priority', 'Normal')}")
                if st.button("▶ Start Watching", key=f"start_{item['media_type']}_{item['id']}"):
                    update_media_status(dict(item), "Currently Watching")
                    database.add_watch_event(item["media_type"], item["id"], "Started Watching")
                    st.rerun()


# ==========================================
# WATCH HISTORY
# ==========================================

elif page == "Watch History":
    page_title("Watch History", "Your completed movies and series.")
    for item in [x for x in get_all_media() if x["status"] == "Completed"]:
        render_media_card(item, "history")


# ==========================================
# SEASONS & EPISODES
# ==========================================

elif page == "Seasons & Episodes":
    page_title("Seasons & Episodes", "Manage individual seasons and episodes.")
    series_list = database.get_series()
    if series_list:
        options = {f"{s['title']}": s["id"] for s in series_list}
        series_id = options[st.selectbox("Choose Series", list(options.keys()))]
        for season in database.get_seasons(series_id):
            with st.expander(f"Season {season['season_number']} ({season['watched_episodes']}/{season['total_episodes']})"):
                for ep in database.get_episodes(season["id"]):
                    checked = st.checkbox(f"E{ep['episode_number']:02d}. {val(ep['title'], 'Episode')}", value=bool(ep["watched"]), key=f"ep_{ep['id']}")
                    if checked != bool(ep["watched"]):
                        database.set_episode_watched(ep["id"], checked)
                        st.rerun()


# ==========================================
# WATCH CALENDAR
# ==========================================

elif page == "Watch Calendar":
    page_title("Watch Calendar", "Review your completed titles and watched episodes by date.")
    today = date.today()
    yr = st.selectbox("Tahun", list(range(today.year - 5, today.year + 2)), index=5)
    mo = st.selectbox("Bulan", list(range(1, 13)), index=today.month - 1)
    events = database.get_calendar_events(yr, mo)
    counts = {}
    for ev in events:
        d = str(ev["event_date"])[:10]
        counts[d] = counts.get(d, 0) + 1
    for week in calendar.monthcalendar(yr, mo):
        cols = st.columns(7)
        for col, day in zip(cols, week):
            if day:
                key = f"{yr}-{mo:02d}-{day:02d}"
                col.markdown(f"**{day}**" + (f" · 🎬{counts[key]}" if counts.get(key) else ""))


# ==========================================
# WATCH DIARY & REVIEWS
# ==========================================

elif page == "Watch Diary" or page == "Reviews":
    page_title(page, "Personal notes, ratings, and viewing impressions.")
    all_media = get_all_media()
    if all_media:
        lookup = {f"{x['media_type']}: {x['title']}": x for x in all_media}
        item = lookup[st.selectbox("Choose Title", list(lookup.keys()))]
        with st.form("review_form"):
            r_title = st.text_input("Title")
            r_text = st.text_area("Notes")
            r_rate = st.slider("Rating", 0.0, 10.0, 8.0, 0.5)
            if st.form_submit_button("Save"):
                database.save_review(item["media_type"], item["id"], r_title, r_text, r_rate, date.today().isoformat())
                st.success("Saved.")
                st.rerun()
    for rev in database.get_reviews():
        with st.container(border=True):
            st.markdown(f"**{rev['media_title']}** · ⭐ {rev['rating']}/10")
            st.write(rev["review_text"] or "")


# ==========================================
# STATISTICS, WRAPPED, PROFILE & LAB
# ==========================================

elif page == "Recap":
    st.markdown(
        """
        <div class="wl-banner">
          <div class="wl-banner-kicker">CINEMA RECAP & INSIGHTS</div>
          <div class="wl-banner-title">Recap Tontonan Kamu</div>
          <p class="wl-banner-sub">Ringkasan bulanan & tahunan lengkap dengan narasi otomatis, komposisi tipe, dan genre dominan.</p>
        </div>
        """,
        unsafe_allow_html=True
    )
    all_media = get_all_media()

    records = []
    available_years = set()
    for item in all_media:
        mtype = item.get("media_type", "Movie")
        mid = item.get("id")
        w = get_watch_date_info(mtype, mid)
        s_date = w["start_date"]
        e_date = w["end_date"]
        w_year = w["watched_year"]

        rel_year = str(item.get("release_year") or "").strip()
        ref_date = e_date or s_date
        ref_year = w_year or (ref_date[:4] if len(ref_date) >= 4 and ref_date[:4].isdigit() else "") or (rel_year if rel_year.isdigit() else "")
        ref_month = ref_date[5:7] if len(ref_date) >= 7 and ref_date[4] == "-" else ""
        if ref_year:
            available_years.add(ref_year)

        if mtype == "Movie":
            runtime_mins = int(item.get("runtime") or 0) if item.get("status") == "Completed" else 0
        else:
            runtime_mins = int(item.get("total_minutes") or 0)

        records.append({
            "Title": item.get("title") or "Untitled",
            "Type": mtype,
            "Genre": (item.get("genre") or "Unknown").strip(),
            "Country": (item.get("country") or "Unknown").strip(),
            "Status": item.get("status") or "-",
            "Rating": float(item.get("rating") or 0.0),
            "Start Date": s_date or "-",
            "End Date": e_date or "-",
            "Watch Year": ref_year or "-",
            "Watch Month": ref_month or "-",
            "Minutes": runtime_mins,
        })

    cur_y = date.today().year
    future_years = {str(y) for y in range(cur_y + 1, cur_y + 11)}
    available_years.update(future_years)
    years_sorted = sorted(available_years, reverse=True)
    if not years_sorted:
        years_sorted = [str(y) for y in range(cur_y + 10, cur_y - 11, -1)]

    f1, f2, f3 = st.columns(3)
    mode = f1.selectbox("Periode Rekap", ["Tahunan", "Bulanan", "Semua"])
    selected_year = f2.selectbox("Tahun", years_sorted, index=0)
    month_options = ["Semua"] + [f"{m:02d}" for m in range(1, 13)]
    selected_month = f3.selectbox("Bulan", month_options, index=0)

    filtered = records
    periode_label = "seluruh library"
    if mode == "Tahunan":
        filtered = [r for r in records if r["Watch Year"] == selected_year]
        periode_label = f"tahun {selected_year}"
    elif mode == "Bulanan":
        filtered = [
            r for r in records
            if r["Watch Year"] == selected_year
            and (selected_month == "Semua" or r["Watch Month"] == selected_month)
        ]
        periode_label = (
            f"bulan {selected_month}/{selected_year}"
            if selected_month != "Semua"
            else f"seluruh bulan di {selected_year}"
        )

    movies_cnt = sum(1 for r in filtered if r["Type"] == "Movie")
    series_cnt = sum(1 for r in filtered if r["Type"] == "Series")
    completed_cnt = sum(1 for r in filtered if r["Status"] == "Completed")
    total_mins = sum(r["Minutes"] for r in filtered)
    rated = [r["Rating"] for r in filtered if r["Rating"] > 0]
    avg_rating = (sum(rated) / len(rated)) if rated else 0.0
    rating_display = f"{avg_rating:.1f}/10" if rated else "—"

    st.markdown(
        f"""
        <div class="wl-kpi-grid">
          <div class="wl-kpi-tile"><div class="wl-kpi-label">Total Judul</div><div class="wl-kpi-val">{len(filtered)}</div></div>
          <div class="wl-kpi-tile"><div class="wl-kpi-label">Movies</div><div class="wl-kpi-val">{movies_cnt}</div></div>
          <div class="wl-kpi-tile"><div class="wl-kpi-label">Series</div><div class="wl-kpi-val">{series_cnt}</div></div>
          <div class="wl-kpi-tile"><div class="wl-kpi-label">Completed</div><div class="wl-kpi-val">{completed_cnt}</div></div>
          <div class="wl-kpi-tile"><div class="wl-kpi-label">Avg Rating</div><div class="wl-kpi-val">{rating_display}</div></div>
          <div class="wl-kpi-tile"><div class="wl-kpi-label">Watch Time</div><div class="wl-kpi-val">{round(total_mins / 60, 1)}h</div></div>
        </div>
        """,
        unsafe_allow_html=True
    )
    st.caption(
        "Catatan metodologi: urutan prioritas tanggal adalah **Tanggal Selesai → Tanggal Mulai → Tahun Nonton**. "
        "Durasi Movie dihitung saat status *Completed*, sedangkan Series memakai *Total Minutes Watched*."
    )

    if filtered:
        df_recap = pd.DataFrame(filtered)
        top_genre_series = df_recap["Genre"].str.split(",").explode().str.strip()
        top_genre_series = top_genre_series[top_genre_series.ne("") & top_genre_series.ne("Unknown")]
        top_genre = top_genre_series.value_counts().index[0] if not top_genre_series.empty else "belum teridentifikasi"
        completion_pct = (completed_cnt / len(filtered) * 100) if filtered else 0.0
        rating_note = (
            f"Rata-rata rating dari judul yang sudah dinilai berada di <b>{avg_rating:.1f}/10</b>."
            if rated else "Belum ada rating yang diisi pada periode ini."
        )

        st.markdown(
            f"""
            <div class="wl-insight-card">
              <h4>📝 Ringkasan & Penjelasan Rekap</h4>
              <p>
                Pada <b>{html.escape(periode_label)}</b>, kamu mencatat <b>{len(filtered)} judul</b>
                ({movies_cnt} Movie dan {series_cnt} Series) dengan tingkat penyelesaian <b>{completion_pct:.0f}%</b>
                ({completed_cnt} selesai). Total waktu tonton mencapai <b>{round(total_mins / 60, 1)} jam</b>
                ({total_mins} menit), dengan genre paling dominan <b>{html.escape(top_genre)}</b>. {rating_note}
              </p>
            </div>
            """,
            unsafe_allow_html=True
        )

        type_palette = {"Movie": "#f59e0b", "Series": "#38bdf8"}
        genre_palette = [
            "#e09f3e", "#4ea8de", "#9b5de5", "#00bbf9",
            "#f15bb5", "#2ec4b6", "#ff6b6b", "#a3b18a"
        ]
        g1, g2 = st.columns(2)
        with g1:
            by_type = df_recap.groupby("Type", as_index=False).size().rename(columns={"size": "Count"})
            fig_t = px.pie(
                by_type, names="Type", values="Count", hole=0.58,
                title="Komposisi Movie vs Series",
                color="Type",
                color_discrete_map=type_palette
            )
            fig_t.update_traces(textinfo="label+value+percent")
            st.plotly_chart(make_chart_layout(fig_t), use_container_width=True)
            st.caption("Movie (amber) dan Series (biru) dibedakan warnanya agar langsung terbaca.")

        with g2:
            if not top_genre_series.empty:
                df_g = top_genre_series.value_counts().head(8).reset_index()
                df_g.columns = ["Genre", "Count"]
                fig_g = px.bar(
                    df_g, x="Count", y="Genre", orientation="h",
                    title="Top Genre di Periode Ini",
                    color="Genre",
                    color_discrete_sequence=genre_palette
                )
                fig_g.update_layout(showlegend=False)
                st.plotly_chart(make_chart_layout(fig_g), use_container_width=True)
                st.caption("Setiap genre memakai warna berbeda supaya mudah dibedakan.")

        st.subheader("Daftar Rincian Periode")
        st.dataframe(
            df_recap[["Title", "Type", "Genre", "Status", "Rating", "Start Date", "End Date", "Watch Year", "Minutes"]],
            use_container_width=True,
            hide_index=True
        )

        csv_data = df_recap.to_csv(index=False).encode("utf-8")
        st.download_button(
            "⬇ Export CSV Rekap",
            data=csv_data,
            file_name=f"watchlog_recap_{selected_year}.csv",
            mime="text/csv"
        )
    else:
        st.info(
            "Belum ada judul yang cocok dengan filter ini. "
            "Pastikan **Tanggal Mulai**, **Tanggal Selesai**, atau **Tahun Nonton** sudah diisi di menu *Movies* atau *Series & Dramas*, "
            "atau ubah periode ke **Semua**."
        )

elif page == "Statistics":
    st.markdown(
        """
        <div class="wl-banner">
          <div class="wl-banner-kicker">LIBRARY ANALYTICS</div>
          <div class="wl-banner-title">Advanced Statistics</div>
          <p class="wl-banner-sub">Bedah kebiasaan menonton, distribusi rating, genre favorit, dan peta negara produksi.</p>
        </div>
        """,
        unsafe_allow_html=True
    )
    all_media = get_all_media()
    if not all_media:
        st.info("Library masih kosong. Tambahkan Movie atau Series terlebih dahulu.")
    else:
        df = pd.DataFrame([
            {
                "Title": x.get("title") or "Untitled",
                "Type": x.get("media_type") or "Movie",
                "Genre": (x.get("genre") or "Unknown").strip(),
                "Country": (x.get("country") or "Unknown").strip(),
                "Status": x.get("status") or "Unknown",
                "Rating": float(x.get("rating") or 0.0),
                "Minutes": (
                    int(x.get("runtime") or 0)
                    if x.get("media_type") == "Movie" and x.get("status") == "Completed"
                    else int(x.get("total_minutes") or 0)
                ),
            }
            for x in all_media
        ])

        rated_df = df[df["Rating"] > 0]
        completed_cnt = int((df["Status"] == "Completed").sum())
        total_hours = round(float(df["Minutes"].sum()) / 60, 1)
        avg_r = f"{rated_df['Rating'].mean():.2f}" if not rated_df.empty else "—"

        st.markdown(
            f"""
            <div class="wl-kpi-grid">
              <div class="wl-kpi-tile"><div class="wl-kpi-label">Total Library</div><div class="wl-kpi-val">{len(df)}</div></div>
              <div class="wl-kpi-tile"><div class="wl-kpi-label">Completion Rate</div><div class="wl-kpi-val">{completed_cnt / len(df) * 100:.0f}%</div></div>
              <div class="wl-kpi-tile"><div class="wl-kpi-label">Rata-rata Rating</div><div class="wl-kpi-val">{avg_r}</div></div>
              <div class="wl-kpi-tile"><div class="wl-kpi-label">Total Durasi</div><div class="wl-kpi-val">{total_hours}h</div></div>
            </div>
            """,
            unsafe_allow_html=True
        )

        type_palette = {"Movie": "#f59e0b", "Series": "#38bdf8"}
        genre_palette = [
            "#e09f3e", "#4ea8de", "#9b5de5", "#00bbf9", "#f15bb5",
            "#2ec4b6", "#ff6b6b", "#a3b18a", "#f4a261", "#64dfdf"
        ]
        country_palette = [
            "#38bdf8", "#f59e0b", "#a78bfa", "#34d399", "#fb7185",
            "#60a5fa", "#fbbf24", "#c084fc", "#2dd4bf", "#f87171"
        ]
        rating_palette = [
            "#ef4444", "#f97316", "#f59e0b", "#eab308", "#84cc16",
            "#22c55e", "#14b8a6", "#06b6d4", "#3b82f6", "#8b5cf6"
        ]

        c1, c2 = st.columns(2)
        with c1:
            fig_status = px.histogram(
                df, x="Status", color="Type", barmode="group",
                title="Library berdasarkan Status & Tipe",
                color_discrete_map=type_palette
            )
            st.plotly_chart(make_chart_layout(fig_status), use_container_width=True)
            st.caption("Movie (amber) dan Series (biru) dipisah warnanya di tiap status.")

        with c2:
            if not rated_df.empty:
                rated_bucket = rated_df.copy()
                rated_bucket["ScoreBucket"] = rated_bucket["Rating"].round().astype(int).astype(str)
                fig_rating = px.histogram(
                    rated_bucket, x="ScoreBucket",
                    category_orders={"ScoreBucket": [str(i) for i in range(1, 11)]},
                    title="Sebaran Rating (Skala 1–10)",
                    color="ScoreBucket",
                    color_discrete_sequence=rating_palette
                )
                fig_rating.update_layout(showlegend=False, xaxis_title="Rating")
                st.plotly_chart(make_chart_layout(fig_rating), use_container_width=True)
                st.caption("Tiap skor rating punya warna berbeda agar distribusi mudah dibaca.")
            else:
                st.info("Belum ada judul yang diberi rating (> 0).")

        c3, c4 = st.columns(2)
        with c3:
            genres = df["Genre"].str.split(",").explode().str.strip()
            genres = genres[genres.ne("") & genres.ne("Unknown")]
            if not genres.empty:
                df_genre = genres.value_counts().head(10).reset_index()
                df_genre.columns = ["Genre", "Jumlah"]
                fig_gn = px.bar(
                    df_genre, x="Jumlah", y="Genre", orientation="h",
                    title="Top 10 Genre",
                    color="Genre",
                    color_discrete_sequence=genre_palette
                )
                fig_gn.update_layout(showlegend=False)
                st.plotly_chart(make_chart_layout(fig_gn), use_container_width=True)
                st.caption("Setiap genre diberi warna unik (bukan gradasi satu warna).")
            else:
                st.info("Data genre belum terisi.")

        with c4:
            countries = df["Country"].str.split(",").explode().str.strip()
            countries = countries[countries.ne("") & countries.ne("Unknown")]
            if not countries.empty:
                df_country = countries.value_counts().head(10).reset_index()
                df_country.columns = ["Country", "Jumlah"]
                fig_ct = px.bar(
                    df_country, x="Jumlah", y="Country", orientation="h",
                    title="Top 10 Negara Produksi",
                    color="Country",
                    color_discrete_sequence=country_palette
                )
                fig_ct.update_layout(showlegend=False)
                st.plotly_chart(make_chart_layout(fig_ct), use_container_width=True)
                st.caption("Tiap negara produksi memakai warna berbeda.")
            else:
                st.info("Data negara belum terisi.")

        if not rated_df.empty:
            st.subheader("🏆 Judul dengan Rating Tertinggi")
            top_titles = rated_df.sort_values(["Rating", "Title"], ascending=[False, True]).head(10)
            st.dataframe(
                top_titles[["Title", "Type", "Genre", "Status", "Rating"]],
                use_container_width=True,
                hide_index=True
            )

elif page == "Yearly Wrapped":
    page_title("Yearly Wrapped", "Annual recap.")
    yr = date.today().year
    events = [x for x in database.get_watch_events() if str(x["event_date"]).startswith(str(yr))]
    st.metric("Watch Events This Year", len(events))

elif page == "Profile & Achievements":
    page_title("Profile & Achievements", "Your milestones.")
    all_media = get_all_media()
    completed = [x for x in all_media if x["status"] == "Completed"]
    goal = int(settings.get("yearly_goal", 50) or 50)
    st.progress(progress(len(completed), goal))
    st.caption(f"{len(completed)} / {goal} completed")

elif page == "Watchlog Lab":
    page_title("Watchlog Lab", "Eksperimen selera film dan tantangan menonton.")
    completed = [x for x in get_all_media() if x["status"] == "Completed"]
    if completed:
        pick = st.selectbox("Pilih tiket", [f"{x['title']} ({x['release_year'] or '—'})" for x in completed])
        st.success(f"🎟️ ADMIT ONE — {pick}")


# ==========================================
# DISCOVER, SEARCH, COMPARE, RECS, PEOPLE, QUIZ
# ==========================================

elif page == "Discover":
    page_title("Discover", "Trending movies and TV shows.")
    key = settings.get("tmdb_api_key", "").strip()
    if key:
        for item in fetch_tmdb_data(key, "trending/all/week").get("results", [])[:15]:
            st.markdown(f"**{item.get('title') or item.get('name')}** · ⭐ {float(item.get('vote_average') or 0):.1f}")

elif page == "Mood Matchmaker":
    page_title(
        "Mood Matchmaker & Marathon Planner",
        "Pilih suasana hati dan waktu luangmu untuk menemukan tontonan paling pas dari library sendiri."
    )

    MOOD_GENRES = {
        "Mind-Bending": {"science fiction", "mystery", "thriller"},
        "Cozy Comfort": {"comedy", "family", "animation", "romance"},
        "Adrenaline": {"action", "adventure", "war", "action & adventure"},
        "Tearjerker": {"drama", "history", "music"},
        "Late-Night Noir": {"crime", "horror", "thriller", "mystery"},
    }

    all_media = get_all_media()
    candidates = [x for x in all_media if x.get("status") in ("Plan to Watch", "Currently Watching")] or all_media

    c1, c2, c3, c4 = st.columns(4)
    mood = c1.selectbox("Mood sekarang", list(MOOD_GENRES.keys()))
    available_mins = c2.slider("Waktu tersedia (menit)", 30, 360, 120, step=15)
    audience = c3.selectbox("Suasana", ["Solo", "Date Night", "Nobar / Group"])
    only_unwatched = c4.checkbox("Prioritaskan belum selesai", value=True)

    def estimate_minutes(item):
        if item.get("media_type") == "Movie":
            return int(item.get("runtime") or 110)
        total_eps = int(item.get("total_episodes") or 0)
        watched_eps = int(item.get("watched_episodes") or 0)
        rem = max(total_eps - watched_eps, 1) if total_eps else 1
        ep_rt = int(item.get("episode_runtime") or 45)
        return rem * ep_rt

    def score_item(item):
        score = 50
        genres = {g.strip().lower() for g in str(item.get("genre") or "").split(",") if g.strip()}
        overlap = len(genres & MOOD_GENRES[mood])
        score += overlap * 18

        status = item.get("status")
        if status == "Currently Watching":
            score += 12
        elif status == "Plan to Watch":
            score += 10
        elif only_unwatched and status == "Completed":
            score -= 25

        est = estimate_minutes(item)
        score += max(0, 20 - (abs(est - available_mins) // 15))
        score += float(item.get("rating") or 0) * 1.5
        return min(99, int(round(score))), est

    ranked = sorted(
        [(item, *score_item(item)) for item in candidates],
        key=lambda t: t[1],
        reverse=True
    )

    st.subheader("Top Matches untuk Kamu")
    if not ranked:
        st.info("Tambahkan film atau series dulu agar Mood Matchmaker bisa bekerja.")
    else:
        for item, score, est in ranked[:6]:
            with st.container(border=True):
                left, mid, right = st.columns([1, 4, 2])
                with left:
                    show_poster(item.get("poster"), 95)
                with mid:
                    st.markdown(f"**{html.escape(str(item['title']))}** · `{score}% match`")
                    st.caption(
                        f"{item['media_type']} · {val(item.get('genre'), 'Unknown')} · "
                        f"Estimasi sisa: ~{est} menit · Status: {item.get('status')}"
                    )
                    if item.get("media_type") == "Series":
                        daily_eps = 2
                        days_needed = max(1, (est + (daily_eps * 45) - 1) // (daily_eps * 45))
                        st.caption(f"⏱️ Marathon Planner: ~{days_needed} hari (asumsi {daily_eps} episode/hari)")
                with right:
                    if st.button(
                        "Pilih & Catat Sesi",
                        key=f"pick_session_{item['media_type']}_{item['id']}",
                        type="primary",
                        use_container_width=True
                    ):
                        database.log_watch_session(
                            item["media_type"], item["id"],
                            mood, available_mins, audience, score
                        )
                        st.success("Sesi dicatat!")
                        st.rerun()

    st.divider()
    st.subheader("Riwayat Sesi & Akurasi Mood")
    sessions = database.get_watch_sessions(25)
    if sessions:
        decided = [s for s in sessions if s["feedback"] in ("Hit", "Miss")]
        hits = sum(1 for s in decided if s["feedback"] == "Hit")
        hit_rate = (hits / len(decided) * 100) if decided else 0.0
        m1, m2, m3 = st.columns(3)
        m1.metric("Total Sesi", len(sessions))
        m2.metric("Tercatat Hit", hits)
        m3.metric("Mood Hit Rate", f"{hit_rate:.0f}%" if decided else "—")

        for s in sessions:
            c1, c2, c3, c4 = st.columns([4, 2, 1, 1])
            c1.markdown(f"**{html.escape(str(s.get('title') or 'Untitled'))}** · *{s['mood']}* ({s['match_score']}%)")
            c2.caption(f"{s['audience']} · {s['available_minutes']}m · Status: **{s['feedback']}**")
            if c3.button("👍", key=f"hit_{s['id']}", use_container_width=True):
                database.update_watch_session_feedback(s["id"], "Hit")
                st.rerun()
            if c4.button("👎", key=f"miss_{s['id']}", use_container_width=True):
                database.update_watch_session_feedback(s["id"], "Miss")
                st.rerun()
    else:
        st.caption("Belum ada sesi yang dicatat.")

elif page == "Global Search":
    page_title("Global Search", "Search across your library.")
    q = st.text_input("Search").lower()
    for item in [x for x in get_all_media() if q in str(x["title"]).lower()]:
        render_media_card(item, "gs")

elif page == "Compare Movies":
    page_title("Compare Movies", "Compare two movies.")
    movies = [dict(x) for x in database.get_movies()]
    if len(movies) >= 2:
        names = [m["title"] for m in movies]
        col1, col2 = st.columns(2)
        title_a = col1.selectbox("Movie A", names, key="ca")
        title_b = col2.selectbox("Movie B", names, index=1, key="cb")

        a = next(m for m in movies if m["title"] == title_a)
        b = next(m for m in movies if m["title"] == title_b)

        st.dataframe(pd.DataFrame([
            {"Field": "Year", "A": a["release_year"], "B": b["release_year"]},
            {"Field": "Runtime", "A": a["runtime"], "B": b["runtime"]},
            {"Field": "Rating", "A": a["rating"], "B": b["rating"]},
        ]), use_container_width=True, hide_index=True)

elif page == "Personal Recommendations":
    page_title("Personal Recommendations", "Suggestions based on your genres.")
    key = settings.get("tmdb_api_key", "").strip()
    if key:
        for item in fetch_tmdb_data(key, "discover/movie", extra_params={"sort_by": "vote_average.desc", "vote_count.gte": 100}).get("results", [])[:10]:
            st.markdown(f"**{item.get('title')}** · ⭐ {float(item.get('vote_average') or 0):.1f}")

elif page == "Actors & Directors":
    page_title("Actors & Directors", "Search film personalities.")
    key = settings.get("tmdb_api_key", "").strip()
    q = st.text_input("Person name", placeholder="Cari nama aktor, aktris, atau sutradara...")

    st.markdown("""
    <style>
    .wl-actor-card {
      display: flex;
      gap: 18px;
      align-items: center;
      background: var(--wl-panel);
      border: 1px solid var(--wl-border);
      border-radius: var(--wl-radius);
      padding: 16px;
      margin-bottom: 12px;
      transition: transform 0.2s ease, border-color 0.2s ease, box-shadow 0.2s ease;
    }
    .wl-actor-card:hover {
      transform: translateY(-2px);
      border-color: var(--wl-accent);
      box-shadow: 0 10px 28px rgba(0, 0, 0, 0.42);
    }
    .wl-actor-avatar {
      width: 88px;
      height: 118px;
      border-radius: 12px;
      object-fit: cover;
      flex-shrink: 0;
      border: 1px solid var(--wl-border);
      background: rgba(255, 255, 255, 0.04);
    }
    .wl-actor-fallback {
      width: 88px;
      height: 118px;
      border-radius: 12px;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 2rem;
      flex-shrink: 0;
      background: linear-gradient(135deg, rgba(201,168,106,0.18), rgba(143,111,62,0.08));
      border: 1px solid var(--wl-border);
    }
    .wl-actor-body {
      min-width: 0;
      flex: 1;
    }
    .wl-actor-name {
      font-size: 1.18rem;
      font-weight: 850;
      color: var(--wl-text);
      margin: 0 0 6px 0;
      line-height: 1.2;
    }
    .wl-actor-badges {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 10px;
    }
    .wl-actor-badge {
      display: inline-block;
      font-size: 0.72rem;
      font-weight: 750;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(201,168,106,0.12);
      color: var(--wl-accent);
      border: 1px solid rgba(201,168,106,0.32);
    }
    .wl-actor-pop {
      display: inline-block;
      font-size: 0.72rem;
      font-weight: 700;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(255,255,255,0.06);
      color: var(--wl-muted);
      border: 1px solid var(--wl-border);
    }
    .wl-actor-known {
      font-size: 0.86rem;
      color: var(--wl-muted);
      line-height: 1.45;
      margin: 0;
    }
    .wl-actor-known b {
      color: var(--wl-text);
    }
    </style>
    """, unsafe_allow_html=True)

    if not key:
        st.info("Tambahkan TMDB API Key di Settings untuk mencari aktor & sutradara.")
    elif q.strip():
        results = fetch_tmdb_data(key, "search/person", query=q.strip()).get("results", [])[:12]
        if not results:
            st.info("Tidak ditemukan.")
        else:
            cols = st.columns(2)
            for idx, person in enumerate(results):
                profile = person.get("profile_path")
                if profile:
                    avatar_html = f'<img class="wl-actor-avatar" src="{TMDB_IMAGE_BASE}{profile}" alt="{html.escape(str(person.get("name", "Unknown")))}" />'
                else:
                    avatar_html = '<div class="wl-actor-fallback">🎭</div>'

                name = html.escape(str(person.get("name", "Unknown")))
                dept = html.escape(str(person.get("known_for_department") or "—"))
                pop = person.get("popularity")
                pop_html = f'<span class="wl-actor-pop">🔥 {float(pop):.1f}</span>' if pop else ""

                known_for = [
                    html.escape(str(k.get("title") or k.get("name")))
                    for k in person.get("known_for", [])
                    if k.get("title") or k.get("name")
                ]
                known_html = (
                    f'<p class="wl-actor-known"><b>Dikenal lewat:</b> {", ".join(known_for[:4])}</p>'
                    if known_for else ""
                )

                card_html = f"""
                <div class="wl-actor-card">
                  {avatar_html}
                  <div class="wl-actor-body">
                    <div class="wl-actor-name">{name}</div>
                    <div class="wl-actor-badges">
                      <span class="wl-actor-badge">{dept}</span>
                      {pop_html}
                    </div>
                    {known_html}
                  </div>
                </div>
                """
                with cols[idx % 2]:
                    st.markdown(card_html, unsafe_allow_html=True)

elif page == "Movie Quiz":
    page_title("Movie Quiz", "Short trivia quiz.")
    q1 = st.radio("Kota asal Batman?", ["Metropolis", "Gotham City", "Star City"])
    if st.button("Check"):
        st.success("Benar!" if q1 == "Gotham City" else "Jawaban: Gotham City")




elif page == "AI Penilaian":
    st.markdown(
        """
        <div class="wl-banner">
          <div class="wl-banner-kicker">DEDICATED AI EVALUATOR</div>
          <div class="wl-banner-title">AI Penilaian Otomatis</div>
          <p class="wl-banner-sub">Menu khusus untuk menilai film & series secara otomatis (Gemini AI atau mode heuristik offline) tanpa mencampur rating pribadimu.</p>
        </div>
        """,
        unsafe_allow_html=True
    )

    with st.expander("⚙️ Konfigurasi AI (Gemini API Key & Model)", expanded=not bool(settings.get("gemini_api_key"))):
        with st.form("ai_scoring_config_form"):
            g_key = st.text_input("Gemini API Key", value=settings.get("gemini_api_key", ""), type="password")
            model_opts = ["gemini-flash-lite-latest", "gemini-flash-latest", "gemma-4-26b-a4b-it", "gemini-2.5-flash"]
            cur_model = settings.get("ai_model", "gemini-2.5-flash")
            g_model = st.selectbox(
                "Model Gemini",
                model_opts,
                index=model_opts.index(cur_model) if cur_model in model_opts else 0,
            )
            if st.form_submit_button("Simpan Konfigurasi AI"):
                settings["gemini_api_key"] = g_key.strip()
                settings["ai_model"] = g_model
                save_settings(settings)
                st.success("Konfigurasi AI tersimpan.")
                st.rerun()

    all_media = get_all_media()
    ai_cache = load_ai_scores()

    if not all_media:
        st.info("Belum ada film atau series di library.")
    else:
        lookup = {f"{x['media_type']} · {x['title']} ({x.get('release_year') or '-'})": x for x in all_media}
        col_pick, col_btn = st.columns([3, 1])
        selected_label = col_pick.selectbox("Pilih Judul untuk Dinilai", list(lookup.keys()))
        selected_item = lookup[selected_label]
        score_key = f"{selected_item['media_type']}_{selected_item['id']}"

        use_gemini = bool(str(settings.get("gemini_api_key", "")).strip())
        if col_btn.button("🤖 Nilai Sekarang", type="primary", use_container_width=True):
            try:
                if use_gemini:
                    res = call_gemini_ai_score(
                        selected_item,
                        str(settings.get("gemini_api_key", "")).strip(),
                        str(settings.get("ai_model", "gemini-2.5-flash")),
                    )
                else:
                    res = heuristic_ai_score(selected_item)
                ai_cache[score_key] = res
                save_ai_scores(ai_cache)
                st.success(f"Skor AI tersimpan: {res['score']}/10 ({res['mode']})")
                st.rerun()
            except Exception as exc:
                st.error(f"Gagal memanggil Gemini API: {exc}")
                if score_key not in ai_cache:
                    fallback = heuristic_ai_score(selected_item)
                    fallback["verdict"] += f" (Fallback heuristik karena error API: {exc})"
                    ai_cache[score_key] = fallback
                    save_ai_scores(ai_cache)
                    st.info("Belum ada skor tersimpan sebelumnya — disimpan sebagai fallback heuristik.")

        if st.button("⚡ Nilai Semua Judul Belum Dinilai (Batch)"):
            added = 0
            api_k = str(settings.get("gemini_api_key", "")).strip()
            mdl = str(settings.get("ai_model", "gemini-2.5-flash"))
            for it in all_media:
                k = f"{it['media_type']}_{it['id']}"
                if k in ai_cache:
                    continue
                if api_k:
                    try:
                        ai_cache[k] = call_gemini_ai_score(it, api_k, mdl)
                    except Exception:
                        continue
                else:
                    ai_cache[k] = heuristic_ai_score(it)
                added += 1
            save_ai_scores(ai_cache)
            st.success(f"Selesai menilai {added} judul baru.")
            st.rerun()

        cur_score = ai_cache.get(score_key)
        if cur_score:
            bd = cur_score.get("breakdown", {})
            st.markdown(
                f"""
                <div class="wl-kpi-grid">
                  <div class="wl-kpi-tile"><div class="wl-kpi-label">Skor AI</div><div class="wl-kpi-val">{cur_score.get('score', '-')}/10</div></div>
                  <div class="wl-kpi-tile"><div class="wl-kpi-label">Story</div><div class="wl-kpi-val">{bd.get('story', '-')}</div></div>
                  <div class="wl-kpi-tile"><div class="wl-kpi-label">Pacing</div><div class="wl-kpi-val">{bd.get('pacing', '-')}</div></div>
                  <div class="wl-kpi-tile"><div class="wl-kpi-label">Acting</div><div class="wl-kpi-val">{bd.get('acting', '-')}</div></div>
                  <div class="wl-kpi-tile"><div class="wl-kpi-label">Rewatch</div><div class="wl-kpi-val">{bd.get('rewatch_value', '-')}</div></div>
                </div>
                """,
                unsafe_allow_html=True
            )
            st.markdown(
                f"""
                <div class="wl-insight-card">
                  <h4>🧠 Ringkasan Penilaian AI ({html.escape(str(cur_score.get('mode', 'ai')))})</h4>
                  <p>{html.escape(str(cur_score.get('verdict', '')))}</p>
                </div>
                """,
                unsafe_allow_html=True
            )
            p_col, c_col = st.columns(2)
            with p_col:
                st.markdown("**Kelebihan**")
                for p in cur_score.get("pros", []):
                    st.write(f"• {p}")
            with c_col:
                st.markdown("**Catatan / Kekurangan**")
                for c in cur_score.get("cons", []):
                    st.write(f"• {c}")

        st.divider()
        st.subheader("Rekap Skor AI Tersimpan")
        rows = []
        for it in all_media:
            k = f"{it['media_type']}_{it['id']}"
            if k in ai_cache:
                sc = ai_cache[k]
                rows.append({
                    "Judul": it.get("title"),
                    "Tipe": it.get("media_type"),
                    "Rating User": it.get("rating") or 0,
                    "Skor AI": sc.get("score"),
                    "Selisih": round(float(sc.get("score") or 0) - float(it.get("rating") or 0), 1) if (it.get("rating") or 0) > 0 else None,
                    "Mode": sc.get("mode"),
                    "Update": sc.get("updated_at"),
                })
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        else:
            st.caption("Belum ada penilaian AI yang tersimpan.")




elif page == "Chat AI":
    st.markdown(
        """
        <div class="wl-banner">
          <div class="wl-banner-kicker">PERSONAL CINEMA ASSISTANT</div>
          <div class="wl-banner-title">Chat dengan AI</div>
          <p class="wl-banner-sub">Tanya rekomendasi tontonan, diskusi plot, atau bedah isi library Watchlog-mu dalam menu khusus.</p>
        </div>
        """,
        unsafe_allow_html=True
    )

    api_key = str(settings.get("gemini_api_key", "")).strip()
    model_name = str(settings.get("ai_model", "gemini-2.5-flash"))

    with st.expander("⚙️ Pengaturan Chat AI", expanded=not bool(api_key)):
        default_opts = ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash", "gemini-1.5-flash"]
        fetched_models = st.session_state.get("gemini_available_models") or []
        model_opts = list(dict.fromkeys(fetched_models + default_opts + ([model_name] if model_name else [])))

        if st.button("🔄 Cek Daftar Model Aktif dari API Key", key="btn_check_gemini_models"):
            if not api_key:
                st.warning("Isi Gemini API Key dulu.")
            else:
                try:
                    found = list_gemini_models(api_key)
                    st.session_state["gemini_available_models"] = found
                    if found:
                        st.success(f"Ditemukan {len(found)} model aktif: {', '.join(found[:6])}")
                    else:
                        st.warning("API merespons, tapi tidak ada model generateContent yang terdaftar.")
                except Exception as exc:
                    st.error(f"Gagal ambil daftar model: {exc}")

        with st.form("ai_chat_config_form"):
            c_key = st.text_input("Gemini API Key", value=api_key, type="password")
            c_model = st.selectbox(
                "Model Gemini",
                model_opts,
                index=model_opts.index(model_name) if model_name in model_opts else 0,
            )
            c_custom = st.text_input("Atau ketik nama model manual (opsional)", value="")
            if st.form_submit_button("Simpan"):
                settings["gemini_api_key"] = c_key.strip()
                settings["ai_model"] = c_custom.strip() or c_model
                save_settings(settings)
                st.success("Pengaturan Chat AI tersimpan.")
                st.rerun()

    if "ai_chat_messages" not in st.session_state:
        st.session_state.ai_chat_messages = load_ai_chat_history()

    all_media = get_all_media()
    ai_cache = load_ai_scores()
    include_ctx = st.checkbox("Sertakan konteks library & skor AI ke AI", value=True)

    col_clr, _ = st.columns([1, 4])
    if col_clr.button("🗑️ Bersihkan Chat", use_container_width=True):
        st.session_state.ai_chat_messages = []
        save_ai_chat_history([])
        st.rerun()

    for msg in st.session_state.ai_chat_messages:
        role = msg.get("role", "user")
        with st.chat_message("assistant" if role == "assistant" else "user"):
            st.markdown(msg.get("content", ""))

    prompt = st.chat_input("Tanya AI tentang film, series, atau library kamu...")
    if prompt:
        user_msg = {"role": "user", "content": prompt}
        st.session_state.ai_chat_messages.append(user_msg)
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("AI sedang berpikir..."):
                if api_key:
                    try:
                        ctx = build_library_context(all_media, ai_cache) if include_ctx else ""
                        reply = call_gemini_chat(st.session_state.ai_chat_messages, api_key, model_name, ctx)
                        if not reply:
                            reply = "(Respons kosong dari Gemini API.)"
                    except Exception as exc:
                        reply = (
                            f"Gagal menghubungi Gemini API (`{exc}`).\n\n"
                            "Coba klik **🔄 Cek Daftar Model Aktif dari API Key** di Pengaturan Chat AI "
                            "untuk melihat nama model yang didukung key ini.\n\n"
                            + offline_chat_reply(prompt, all_media, ai_cache)
                        )
                else:
                    reply = offline_chat_reply(prompt, all_media, ai_cache)
                st.markdown(reply)

        st.session_state.ai_chat_messages.append({"role": "assistant", "content": reply})
        save_ai_chat_history(st.session_state.ai_chat_messages)


# ==========================================
# SOCIAL HUB
# ==========================================

elif page == "Social Hub":
    page_title("Watchlog Community", "Berbagi review, mengikuti sesama penonton, dan membuat watchlist publik.")
    me = current_social_user
    feed_tab, people_tab, lists_tab, profile_tab = st.tabs(["Feed", "Cari Pengguna", "Shared Watchlists", "Profil"])

    with feed_tab:
        with st.form("social_post_form"):
            title = st.text_input("Judul film atau series", max_chars=120)
            kind = st.selectbox("Jenis", ["Movie", "Series"])
            rating = st.slider("Rating", 0.0, 10.0, 8.0, 0.5)
            vis = st.selectbox("Visibilitas", ["public", "followers"])
            spoiler = st.checkbox("Spoiler")
            review = st.text_area("Review", max_chars=1500)
            if st.form_submit_button("Bagikan"):
                database.social_create_post(me["id"], title, kind, review, rating, spoiler, vis)
                st.rerun()
        for post in database.social_feed(me["id"]):
            with st.container(border=True):
                st.markdown(f"**{post['display_name']}** · `@{post['username']}` · ⭐ {post['rating']}/10")
                st.subheader(post["title"])
                st.write(post["review_text"])
                if st.button(f"{'♥' if post['liked'] else '♡'} {post['likes']}", key=f"like_{post['id']}"):
                    database.social_like(post["id"], me["id"])
                    st.rerun()

    with people_tab:
        q = st.text_input("Cari username atau nama tampilan")
        for person in database.social_search_users(q, me["id"]):
            st.write(f"**{person['display_name']}** (@{person['username']})")

    with lists_tab:
        for wl in database.social_lists(me["id"]):
            st.write(f"📁 **{wl['name']}** (@{wl['username']}) · {wl['item_count']} judul")

    with profile_tab:
        st.write(f"@{me['username']} · Pengikut: {me['followers']} · Mengikuti: {me['following']}")
        with st.form("social_profile_form"):
            new_display = st.text_input("Nama tampilan", value=me.get("display_name") or "")
            new_bio = st.text_area("Bio", value=me.get("bio") or "", max_chars=300)
            if st.form_submit_button("Simpan Profil", type="primary", use_container_width=True):
                if not new_display.strip():
                    st.error("Nama tampilan tidak boleh kosong.")
                else:
                    updated = False
                    for fn_name in ("social_update_profile", "social_update_user", "update_social_profile"):
                        fn = getattr(database, fn_name, None)
                        if callable(fn):
                            try:
                                fn(me["id"], new_display.strip(), new_bio.strip())
                                updated = True
                                break
                            except TypeError:
                                try:
                                    fn(me["id"], display_name=new_display.strip(), bio=new_bio.strip())
                                    updated = True
                                    break
                                except Exception:
                                    pass
                    if not updated:
                        try:
                            import sqlite3
                            conn = sqlite3.connect(database.DB_NAME)
                            cur = conn.cursor()
                            cols = [r[1] for r in cur.execute("PRAGMA table_info(social_users)").fetchall()]
                            sets = []
                            params = []
                            if "display_name" in cols:
                                sets.append("display_name = ?")
                                params.append(new_display.strip())
                            if "bio" in cols:
                                sets.append("bio = ?")
                                params.append(new_bio.strip())
                            if sets:
                                params.append(me["id"])
                                cur.execute(f"UPDATE social_users SET {', '.join(sets)} WHERE id = ?", params)
                                conn.commit()
                                updated = True
                            conn.close()
                        except Exception as exc:
                            st.error(f"Gagal menyimpan profil: {exc}")
                    if updated:
                        refreshed = database.social_get_user(me["id"])
                        if refreshed:
                            st.session_state.social_user = refreshed
                        st.success("Profil berhasil diperbarui!")
                        st.rerun()


# ==========================================
# SETTINGS
# ==========================================

elif page == "Settings":
    page_title("Settings", "Personalize, back up, and manage your Watchlog.")

    with st.form("profile_settings"):
        display_name = st.text_input("Display Name", settings.get("name", "User"))
        yearly_goal = st.number_input("Yearly Watching Goal", 1, 1000, int(settings.get("yearly_goal", 50)))
        tmdb_key = st.text_input("TMDB API Key", value=settings.get("tmdb_api_key", ""), type="password")
        selected_theme = st.radio("Theme", ["Dark", "Light"], index=0 if theme == "Dark" else 1, horizontal=True)
        accent_options = ["#e50914", "#e5a93c", "#38bdf8", "#a78bfa", "#34d399", "#c9a86a"]
        accent = st.selectbox("Accent Color", accent_options, index=accent_options.index(accent_color) if accent_color in accent_options else 0)
        uploaded_photo = st.file_uploader("Profile Photo", type=["png", "jpg", "jpeg", "webp"])
        if st.form_submit_button("Save Settings"):
            settings["name"] = display_name.strip() or "User"
            settings["yearly_goal"] = int(yearly_goal)
            settings["tmdb_api_key"] = tmdb_key.strip()
            settings["theme"] = selected_theme
            settings["accent_color"] = accent
            if uploaded_photo is not None:
                settings["profile_photo"] = save_poster(uploaded_photo, settings.get("profile_photo"))
            save_settings(settings)
            st.success("Settings saved.")
            st.rerun()

    st.divider()
    if st.button("Prepare Backup"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            if os.path.exists(database.DB_NAME):
                archive.write(database.DB_NAME, arcname="watchlog.db")
            if os.path.exists(SETTINGS_FILE):
                archive.write(SETTINGS_FILE, arcname="settings.json")
        st.download_button("⬇ Download Backup", data=buffer.getvalue(), file_name=f"watchlog_backup_{date.today()}.zip", mime="application/zip")


# ==========================================
# REFERENSI RENDER BLUEPRINT (render.yaml)
# ==========================================
# services:
#   - type: web
#     name: watchlog-netflix
#     runtime: python
#     plan: starter
#     buildCommand: pip install -r requirements.txt
#     startCommand: streamlit run app.py --server.port=$PORT --server.address=0.0.0.0
#     envVars:
#       - key: WATCHLOG_DATA_DIR
#         value: /data
#       - key: WATCHLOG_SETTINGS_FILE
#         value: /data/settings.json
#     disk:
#       name: watchlog-data
#       mountPath: /data
#       sizeGB: 1
