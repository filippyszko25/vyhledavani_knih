#!/usr/bin/env python3
"""Doporučovač knih – jednoduchý server bez závislostí (jen Python 3.9+).

Spuštění:  python3 server.py
Nastavení přes proměnné prostředí (viz README.md):
  KNIHA_HOST, KNIHA_PORT, GOOGLE_BOOKS_API_KEY, KNIHA_KONTAKT
"""
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("KNIHA_HOST", "127.0.0.1")
PORT = int(os.environ.get("KNIHA_PORT", "8080"))
GOOGLE_KEY = os.environ.get("GOOGLE_BOOKS_API_KEY", "").strip()
KONTAKT = os.environ.get("KNIHA_KONTAKT", "").strip()
STATIC_DIR = Path(__file__).resolve().parent / "static"
CACHE_TTL = 24 * 3600
USER_AGENT = "kniha-doporucovac/1.0" + (f" ({KONTAKT})" if KONTAKT else "")

# --- Dotazník: žánry, nálady ------------------------------------------------

GENRES = {
    "fantasy":     {"label": "fantasy", "gb": ["subject:fantasy", "fantasy"], "ol": "fantasy"},
    "scifi":       {"label": "sci-fi", "gb": ['subject:"science fiction"', "sci-fi"], "ol": "science_fiction"},
    "detektivka":  {"label": "detektivka", "gb": ["subject:mystery", "detektivka"], "ol": "mystery"},
    "thriller":    {"label": "thriller", "gb": ["subject:thriller", "thriller"], "ol": "thriller"},
    "romantika":   {"label": "romantika", "gb": ["subject:romance", "romantický román"], "ol": "romance"},
    "historicky":  {"label": "historický román", "gb": ['subject:"historical fiction"', "historický román"], "ol": "historical_fiction"},
    "horor":       {"label": "horor", "gb": ["subject:horror", "horor"], "ol": "horror"},
    "humor":       {"label": "humor", "gb": ["subject:humor", "humoristický román"], "ol": "humor"},
    "klasika":     {"label": "klasika", "gb": ["subject:classics", "klasická literatura"], "ol": "classic_literature"},
    "zivotopis":   {"label": "životopis", "gb": ["subject:biography", "životopis"], "ol": "biography"},
    "naucna":      {"label": "populárně-naučná", "gb": ["subject:science", "populárně naučná"], "ol": "popular_science"},
    "rozvoj":      {"label": "osobní rozvoj", "gb": ['subject:"self-help"', "osobní rozvoj"], "ol": "self-help"},
    "dobrodruzne": {"label": "dobrodružná", "gb": ["subject:adventure", "dobrodružný román"], "ol": "adventure"},
    "mladez":      {"label": "pro mládež", "gb": ['subject:"juvenile fiction"', "pro mládež"], "ol": "juvenile_fiction"},
}

MOODS = {
    "odpocinkova": ("odpočinková", ["humor", "vtip", "laskav", "pohod", "úsměv", "funny", "heartwarming", "cozy", "charming"]),
    "napinava":    ("napínavá", ["napět", "napínav", "vražd", "pátr", "tajemstv", "suspense", "thrill", "mystery", "murder"]),
    "zamysleni":   ("k zamyšlení", ["filozof", "otázk", "smysl", "společnost", "morál", "svědom", "profound", "philosoph", "society"]),
    "emotivni":    ("emotivní", ["láska", "lásk", "ztrát", "rodin", "dojem", "přátelstv", "love", "loss", "family", "friendship"]),
    "temna":       ("temná", ["temn", "smrt", "zlo", "děs", "krut", "dark", "death", "evil", "haunt"]),
}

LENGTHS = {"kratka": (0, 250), "stredni": (250, 450), "dlouha": (450, 100000)}

# --- Stahování s cache --------------------------------------------------------

_cache = {}
_cache_lock = threading.Lock()


class SourceError(Exception):
    pass


def fetch_json(url):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(url)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SourceError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise SourceError(str(e)) from e
    with _cache_lock:
        if len(_cache) > 2000:
            _cache.clear()
        _cache[url] = (now, data)
    return data


def parse_year(s):
    m = re.match(r"(\d{4})", str(s or ""))
    return int(m.group(1)) if m else None


# --- Google Books -------------------------------------------------------------

def google_queries(ans):
    kw = ans.get("klicove_slovo", "").strip()
    qs = []
    for g in ans.get("zanry") or [None]:
        if g in GENRES:
            for q in GENRES[g]["gb"]:
                qs.append(((kw + " " + q).strip(), g))
        elif kw:
            qs.append((kw, None))
    if not qs:
        qs.append(("subject:fiction", None))
    return qs[:8]


def google_search(ans):
    lang = ans.get("jazyk", "cs")
    results = []

    def one(item):
        q, genre = item
        params = {"q": q, "printType": "books", "maxResults": "40", "orderBy": "relevance"}
        if lang in ("cs", "en"):
            params["langRestrict"] = lang
        if GOOGLE_KEY:
            params["key"] = GOOGLE_KEY
        url = "https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(params)
        return genre, fetch_json(url)

    errors = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futures = [ex.submit(one, it) for it in google_queries(ans)]
        for f in futures:
            try:
                genre, data = f.result()
            except SourceError as e:
                errors.append(str(e))
                continue
            for it in data.get("items", []) or []:
                b = google_to_book(it, genre)
                if b:
                    results.append(b)
    if not results and errors:
        raise SourceError("; ".join(sorted(set(errors))))
    return results


def google_to_book(it, genre):
    v = it.get("volumeInfo", {})
    title = v.get("title")
    if not title:
        return None
    if v.get("subtitle"):
        title = f"{title}: {v['subtitle']}"
    img = (v.get("imageLinks") or {}).get("thumbnail") or (v.get("imageLinks") or {}).get("smallThumbnail")
    return {
        "id": "gb:" + it.get("id", title),
        "title": title,
        "authors": v.get("authors") or [],
        "year": parse_year(v.get("publishedDate")),
        "pages": v.get("pageCount") or None,
        "description": re.sub(r"<[^>]+>", "", v.get("description") or ""),
        "categories": v.get("categories") or [],
        "language": v.get("language"),
        "rating": v.get("averageRating"),
        "ratings_count": v.get("ratingsCount") or 0,
        "cover": img.replace("http://", "https://") if img else None,
        "link": v.get("infoLink") or v.get("canonicalVolumeLink"),
        "genre": genre,
        "source": "Google Books",
    }


# --- Open Library (záloha) ----------------------------------------------------

OL_FIELDS = "key,title,author_name,first_publish_year,number_of_pages_median,cover_i,subject,ratings_average,ratings_count,language"


def openlib_search(ans):
    lang = {"cs": "cze", "en": "eng"}.get(ans.get("jazyk", "cs"))
    kw = ans.get("klicove_slovo", "").strip()
    genres = [g for g in ans.get("zanry") or [] if g in GENRES] or [None]
    results, errors = [], []
    for g in genres[:4]:
        q = " ".join(x for x in [kw, f"subject:{GENRES[g]['ol']}" if g else ""] if x) or "subject:fiction"
        params = {"q": q, "fields": OL_FIELDS, "limit": "40"}
        if lang:
            params["language"] = lang
        try:
            data = fetch_json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params))
        except SourceError as e:
            errors.append(str(e))
            continue
        for d in data.get("docs", []):
            if not d.get("title"):
                continue
            results.append({
                "id": "ol:" + d.get("key", d["title"]),
                "title": d["title"],
                "authors": d.get("author_name") or [],
                "year": d.get("first_publish_year"),
                "pages": d.get("number_of_pages_median"),
                "description": "",
                "categories": (d.get("subject") or [])[:15],
                "language": lang,
                "rating": d.get("ratings_average"),
                "ratings_count": d.get("ratings_count") or 0,
                "cover": f"https://covers.openlibrary.org/b/id/{d['cover_i']}-M.jpg" if d.get("cover_i") else None,
                "link": "https://openlibrary.org" + d["key"] if d.get("key") else None,
                "genre": g,
                "source": "Open Library",
            })
    if not results and errors:
        raise SourceError("; ".join(sorted(set(errors))))
    return results


# --- Hodnocení a výběr --------------------------------------------------------

def score(book, ans, this_year):
    s, why = 0.0, []
    text = (book["title"] + " " + book["description"] + " " + " ".join(book["categories"])).lower()

    if book.get("genre"):
        s += 3
        why.append(f"žánr {GENRES[book['genre']]['label']}")

    mood = ans.get("nalada")
    if mood in MOODS:
        hits = sum(1 for w in MOODS[mood][1] if w in text)
        if hits:
            s += min(hits, 3)
            why.append(f"{MOODS[mood][0]} nálada")

    rng = LENGTHS.get(ans.get("delka"))
    if rng and book["pages"]:
        if rng[0] <= book["pages"] <= rng[1]:
            s += 2
            why.append(f"{book['pages']} stran")
        else:
            s -= 2

    era, y = ans.get("obdobi"), book["year"]
    if era and era != "jedno" and y:
        ok = (era == "novinka" and y >= this_year - 5) or (era == "moderni" and y >= 2000) or (era == "starsi" and y < 1990)
        s += 2 if ok else -1
        if ok:
            why.append(f"vydáno {y}")

    kw = ans.get("klicove_slovo", "").strip().lower()
    if kw and any(w in text for w in kw.split() if len(w) > 2):
        s += 2
        why.append(f"téma „{ans['klicove_slovo'].strip()}“")

    want_lang = ans.get("jazyk")
    if want_lang in ("cs", "en") and book.get("language") and book["language"] != want_lang and book["language"] != {"cs": "cze", "en": "eng"}[want_lang]:
        s -= 5

    if book["description"]:
        s += 1
    if book["cover"]:
        s += 1
    if book["rating"] and book["ratings_count"]:
        s += (book["rating"] - 3) * min(book["ratings_count"], 20) / 20
    s += random.uniform(0, 1.5)  # trocha náhody, ať se doporučení střídají
    return s, why


def recommend(ans):
    sources = [("Google Books", google_search), ("Open Library", openlib_search)]
    books, used, notes = [], None, []
    for name, fn in sources:
        try:
            books = fn(ans)
        except SourceError as e:
            notes.append(f"{name} teď nefunguje ({e}).")
            continue
        if books:
            used = name
            break
        notes.append(f"{name} nic nenašel.")

    skip = set(ans.get("vynechat") or [])
    seen, uniq = set(), []
    for b in books:
        key = (b["title"].lower(), tuple(a.lower() for a in b["authors"][:1]))
        if b["id"] in skip or key in seen:
            continue
        seen.add(key)
        uniq.append(b)

    this_year = date.today().year
    scored = []
    for b in uniq:
        sc, why = score(b, ans, this_year)
        b = dict(b, reasons=why, description=b["description"][:700])
        b["dbk_link"] = "https://www.databazeknih.cz/search?q=" + urllib.parse.quote(b["title"])
        scored.append((sc, b))
    scored.sort(key=lambda x: x[0], reverse=True)
    return {"books": [b for _, b in scored[:3]], "source": used, "notes": notes, "candidates": len(uniq)}


# --- HTTP server --------------------------------------------------------------

MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png"}


def clean_answers(raw):
    if not isinstance(raw, dict):
        raw = {}
    def s(k, allowed=None, maxlen=80):
        v = raw.get(k)
        v = v.strip()[:maxlen] if isinstance(v, str) else ""
        return v if allowed is None or v in allowed else ""
    zanry = raw.get("zanry") if isinstance(raw.get("zanry"), list) else []
    vyn = raw.get("vynechat") if isinstance(raw.get("vynechat"), list) else []
    return {
        "zanry": [g for g in zanry if g in GENRES][:4],
        "nalada": s("nalada", MOODS.keys()),
        "delka": s("delka", LENGTHS.keys()),
        "obdobi": s("obdobi", {"novinka", "moderni", "starsi", "jedno"}),
        "jazyk": s("jazyk", {"cs", "en", "jedno"}) or "cs",
        "klicove_slovo": s("klicove_slovo"),
        "vynechat": [str(x)[:100] for x in vyn][:300],
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "Kniha/1.0"

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/health":
            return self._json(200, {"ok": True})
        if path == "/":
            path = "/index.html"
        target = (STATIC_DIR / path.lstrip("/")).resolve()
        if STATIC_DIR not in target.parents or not target.is_file():
            return self._send(404, b"Nenalezeno", "text/plain; charset=utf-8")
        self._send(200, target.read_bytes(), MIME.get(target.suffix, "application/octet-stream"))

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/api/doporuc":
            return self._send(404, b"Nenalezeno", "text/plain; charset=utf-8")
        length = int(self.headers.get("Content-Length") or 0)
        if length > 20000:
            return self._json(413, {"error": "Příliš velký požadavek."})
        try:
            ans = clean_answers(json.loads(self.rfile.read(length) or b"{}"))
        except ValueError:
            return self._json(400, {"error": "Neplatná data."})
        try:
            self._json(200, recommend(ans))
        except Exception as e:  # noqa: BLE001
            self.log_error("Chyba doporučení: %r", e)
            self._json(500, {"error": "Něco se pokazilo, zkus to znovu."})


if __name__ == "__main__":
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Doporučovač knih běží na http://{HOST}:{PORT}  (Google API klíč: {'ano' if GOOGLE_KEY else 'ne'})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
