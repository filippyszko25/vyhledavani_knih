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
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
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
# Wikidata a Open Library chtějí v User-Agentu kontakt (e-mail nebo web), jinak dotazy omezují (HTTP 429/403).
USER_AGENT = "kniha-doporucovac/1.0 (" + (KONTAKT or "https://github.com/filippyszko25/vyhledavani_knih") + ")"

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


def fetch_json(url, timeout=12):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(url)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or "googleapis" in url:
                raise
            time.sleep(2)  # přetížení (víc dotazů naráz) – jednou zkusit znovu
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SourceError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise SourceError(str(e)) from e
    if isinstance(data, dict) and "error" in data:
        # API vrátilo chybu se stavem 200 (např. přetížení) – necachovat, jinak by „nic“ vydrželo 24 h
        err = data["error"]
        raise SourceError(err.get("info") or err.get("message") or str(err) if isinstance(err, dict) else str(err))
    if isinstance(data, dict) and "query" not in data and "batchcomplete" in data:
        return data  # prázdný výsledek hledání – necachovat, ať se příště zkusí znovu
    with _cache_lock:
        if len(_cache) > 2000:
            _cache.clear()
        _cache[url] = (now, data)
    return data


def parse_year(s):
    m = re.match(r"(\d{4})", str(s or ""))
    return int(m.group(1)) if m else None


def era_ok(year, era, this_year):
    """Tvrdý filtr podle roku vydání. Kniha bez roku neprojde."""
    if not era or era == "jedno":
        return True
    if not year:
        return False
    if era == "novinka":
        return year >= this_year - 5
    if era == "moderni":
        return year >= 2000
    if era == "starsi":
        return year < 2000
    return True


def book_era_ok(b, era, this_year):
    """Jako era_ok, jen u knih z Wikidat bez známého prvního vydání (rok je jen nejstarší známé
    vydání, třeba reedice) nevěříme, že jde o novinku – Waltari s vydáním 2022 není nová kniha."""
    if era in ("novinka", "moderni") and b.get("source") == "Wikidata" and not b.get("first_pub"):
        return False
    return era_ok(b.get("year"), era, this_year)


def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


SPECIAL = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ß": "ss", "ı": "i"})


def fold(s):
    """Malá písmena bez diakritiky: „Jo Nesbø“ -> „jo nesbo“, „Čapek“ -> „capek“."""
    s = norm(s).translate(SPECIAL)
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def by_author(book, autor):
    """Je kniha od daného autora? Stačí shoda příjmení (posledního slova), bez ohledu na diakritiku."""
    parts = fold(autor).split()
    if not parts:
        return False
    last = parts[-1]
    return any(last in fold(a).replace(".", " ").split() for a in book["authors"])


def name_matches(name, query):
    f = fold(name)
    return all(t in f for t in fold(query).split())


def find_authors(query, limit=8, errors=None):
    """Našeptávač autorů: Open Library + Wikidata (umí i „nesbo“ -> Jo Nesbø) + jména z Google Books."""
    found = {}
    errors = [] if errors is None else errors

    def add(name, works=None, top=None, src=""):
        key = fold(name)
        if key and key not in found:
            found[key] = {"name": name, "works": works, "top_work": top, "source": src, "match": name_matches(name, query)}
        elif key and works and not found[key].get("works"):
            found[key]["works"] = works

    try:
        data = fetch_json("https://openlibrary.org/search/authors.json?" + urllib.parse.urlencode({"q": query, "limit": "15"}))
        docs = sorted(data.get("docs", []), key=lambda d: -(d.get("work_count") or 0))
        for d in docs:
            if d.get("name") and (d.get("work_count") or 0) > 0:
                add(d["name"], d.get("work_count"), d.get("top_work"), "Open Library")
    except SourceError as e:
        errors.append(f"Open Library: {e}")

    try:  # Wikidata – fulltext mezi spisovateli, umí i bez diakritiky („nesbo“ -> Jo Nesbø)
        for qid, label, desc in wd_search_writers(query):
            add(label, None, desc, "Wikidata")
            found[fold(label)].setdefault("qid", qid)
    except SourceError as e:
        errors.append(f"Wikidata: {e}")

    counts = Counter()
    for q in (f"inauthor:{query}", query):
        if sum(1 for a in found.values() if a["match"]) >= 3:
            break
        params = {"q": q, "printType": "books", "maxResults": "40"}
        if GOOGLE_KEY:
            params["key"] = GOOGLE_KEY
        try:
            data = fetch_json("https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(params))
        except SourceError as e:
            errors.append(f"Google Books: {e}")
            break
        for it in data.get("items", []) or []:
            for a in (it.get("volumeInfo", {}).get("authors") or []):
                if name_matches(a, query):
                    counts[a] += 1
    for a, n in counts.most_common():
        add(a, None, None, "Google Books")

    res = sorted(found.values(), key=lambda a: (not a["match"], -(a["works"] or 0)))
    return [{k: v for k, v in a.items() if k != "match"} for a in res[:limit]]


STOP = set("""který která které kteří jejich jeho její když také další mezi proto protože tento tato toto
které jsou bude byla bylo byli této tohoto kniha knihy knize román románu příběh příběhu autor autora
autorka života světa svého svou svým nebo ještě však již velmi kterou jako jenom pouze about which their
there would could after before book books novel story author these those where while other into from with
have been this that what when your will them than then more most only also first years""".split())

GENERIC_CATS = {"fiction", "general", "literary collections", "juvenile fiction", "young adult fiction",
                "foreign language study", "literary criticism", "czech fiction", "fiction in czech"}


def words(text):
    return {w for w in re.findall(r"[^\W\d_]{5,}", text.lower()) if w not in STOP}


# --- Dotazy na zdroje ---------------------------------------------------------

def build_specs(ans, profile=None):
    """Seznam dotazů. gb = dotaz pro Google Books, ol = pro Open Library."""
    kw = ans.get("klicove_slovo", "").strip()
    autor = ans.get("autor", "").strip()
    specs = []
    if autor and ans.get("autor_rezim") == "jeho":
        # jen knihy toho autora: celé jméno i samotné příjmení (kvůli různým zápisům)
        last = autor.split()[-1]
        specs.append({"gb": f'{kw} inauthor:"{autor}"'.strip(), "ol": f'{kw} author:"{autor}"'.strip(), "genre": None, "via": "autor"})
        if last != autor:
            specs.append({"gb": f"{kw} inauthor:{last}".strip(), "ol": None, "genre": None, "via": "autor"})
        return specs
    for g in ans.get("zanry") or []:
        for i, q in enumerate(GENRES[g]["gb"]):
            specs.append({"gb": f"{kw} {q}".strip(),
                          "ol": f"{kw} subject:{GENRES[g]['ol']}".strip() if i == 0 else None,
                          "genre": g, "via": None})
    if profile:
        for subj in profile["subjects"][:3]:
            specs.append({"gb": f'{kw} subject:"{subj}"'.strip(), "ol": f'{kw} subject:"{subj}"'.strip(), "genre": None, "via": "styl"})
    if not specs:
        # žádný žánr ani téma -> široké hledání napříč beletrií
        for q in ([kw] if kw else ["subject:fiction", "román", "subject:thriller", "subject:fantasy"]):
            specs.append({"gb": q, "ol": q if q.startswith("subject:") or kw else None, "genre": None, "via": None})
    return specs[:9]


# --- Google Books -------------------------------------------------------------

def google_search(specs, lang, era=None):
    order = "newest" if era == "novinka" else "relevance"
    results, errors = [], []

    def one(spec):
        params = {"q": spec["gb"], "printType": "books", "maxResults": "40", "orderBy": order}
        if lang in ("cs", "en"):
            params["langRestrict"] = lang
        if GOOGLE_KEY:
            params["key"] = GOOGLE_KEY
        return spec, fetch_json("https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(params))

    with ThreadPoolExecutor(max_workers=4) as ex:
        for f in [ex.submit(one, s) for s in specs if s.get("gb")]:
            try:
                spec, data = f.result()
            except SourceError as e:
                errors.append(str(e))
                continue
            for it in data.get("items", []) or []:
                b = google_to_book(it, spec)
                if b:
                    results.append(b)
    if not results and errors:
        raise SourceError("; ".join(sorted(set(errors))))
    return results


def google_to_book(it, spec):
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
        "genre": spec.get("genre"),
        "via": spec.get("via"),
        "source": "Google Books",
    }


# --- Open Library (záloha) ----------------------------------------------------

OL_FIELDS = "key,title,author_name,first_publish_year,number_of_pages_median,cover_i,subject,ratings_average,ratings_count,language"
OL_ERA = {"novinka": lambda y: f"first_publish_year:[{y - 5} TO *]",
          "moderni": lambda y: "first_publish_year:[2000 TO *]",
          "starsi": lambda y: "first_publish_year:[* TO 1999]"}


def openlib_search(specs, lang, era=None):
    lang3 = {"cs": "cze", "en": "eng"}.get(lang)
    era_q = OL_ERA[era](date.today().year) if era in OL_ERA else ""
    results, errors = [], []
    for spec in [s for s in specs if s.get("ol")][:5]:
        params = {"q": f"{spec['ol']} {era_q}".strip(), "fields": OL_FIELDS, "limit": "40"}
        if lang3:
            # jen díla s vydáním v daném jazyce + název toho vydání (česky)
            params.update(q=params["q"] + f" language:{lang3}", lang=lang,
                          fields=OL_FIELDS + ",editions,editions.title,editions.language,editions.cover_i")
        try:
            data = fetch_json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params))
        except SourceError as e:
            errors.append(str(e))
            continue
        for d in data.get("docs", []):
            if not d.get("title"):
                continue
            ed = next((e for e in ((d.get("editions") or {}).get("docs") or []) if lang3 and lang3 in (e.get("language") or [])), None)
            if ed and ed.get("cover_i"):
                d["cover_i"] = ed["cover_i"]
            results.append({
                "id": "ol:" + d.get("key", d["title"]),
                "title": ed["title"] if ed and ed.get("title") else d["title"],
                "authors": d.get("author_name") or [],
                "year": d.get("first_publish_year"),
                "pages": d.get("number_of_pages_median"),
                "description": "",
                "categories": (d.get("subject") or [])[:15],
                "language": lang3,
                "rating": d.get("ratings_average"),
                "ratings_count": d.get("ratings_count") or 0,
                "cover": f"https://covers.openlibrary.org/b/id/{d['cover_i']}-M.jpg" if d.get("cover_i") else None,
                "link": "https://openlibrary.org" + d["key"] if d.get("key") else None,
                "genre": spec.get("genre"),
                "via": spec.get("via"),
                "source": "Open Library",
            })
    if not results and errors:
        raise SourceError("; ".join(sorted(set(errors))))
    return results


SOURCES = [("Google Books", google_search), ("Open Library", openlib_search)]


def author_profile(autor, lang, search):
    """Z knih oblíbeného autora vytáhne jeho témata (kategorie) a typická slova z popisů."""
    spec = [{"gb": f'inauthor:"{autor}"', "ol": f'author:"{autor}"', "genre": None, "via": None}]
    books = [b for b in search(spec, lang) if by_author(b, autor)]
    if not books and lang in ("cs", "en"):
        books = [b for b in search(spec, "jedno") if by_author(b, autor)]
    if not books:
        return None
    cats, wc = Counter(), Counter()
    for b in books:
        for c in b["categories"]:
            for part in c.split(" / "):
                if norm(part) not in GENERIC_CATS:
                    cats[part.strip()] += 1
        wc.update(words(b["title"] + " " + b["description"]))
    return {"subjects": [c for c, _ in cats.most_common(3)],
            "words": {w for w, n in wc.most_common(40) if n >= 2} or {w for w, _ in wc.most_common(25)},
            "name": books[0]["authors"][0] if books[0]["authors"] else autor,
            "count": len(books)}


# --- Všechny knihy jednoho autora ---------------------------------------------

def ol_author_key(autor):
    """Klíč autora v Open Library (např. OL1234A) – ať nepleteme autory se stejným příjmením."""
    try:
        data = fetch_json("https://openlibrary.org/search/authors.json?" + urllib.parse.urlencode({"q": autor, "limit": "10"}))
    except SourceError:
        return None
    docs = [d for d in data.get("docs", []) if d.get("key") and name_matches(d.get("name", ""), autor)]
    exact = [d for d in docs if fold(d["name"]) == fold(autor)]
    best = sorted(exact or docs, key=lambda d: -(d.get("work_count") or 0))
    return best[0]["key"].split("/")[-1] if best else None


OL_WORK_FIELDS = OL_FIELDS + ",editions,editions.title,editions.language,editions.cover_i,editions.key"


def title_key(t):
    return re.sub(r"[^a-z0-9 ]", "", fold((t or "").split(":")[0])).strip()


DBK_BASE = "https://www.databazeknih.cz"


def dbk_surname(authors):
    return (authors[0].split()[-1] if authors else "")


def dbk_search_url(q):
    return DBK_BASE + "/search?q=" + urllib.parse.quote_plus(q)


def dbk_link(title, authors, isbn=None, dbk_id=None):
    """Odkaz na Databázi knih. Zná-li Wikidata ID knihy (P10386), vede rovnou na ni.
    Jinak vede přes náš /api/dbk, který teprve po kliknutí jednou zeptá vyhledávání
    Databáze knih a přesměruje na knihu, u které sedí název i autor (výsledek si pamatuje)."""
    if dbk_id:
        return f"{DBK_BASE}/knihy/dilo-{urllib.parse.quote(str(dbk_id))}"
    return "/api/dbk?" + urllib.parse.urlencode({"t": (title or "").split(":")[0].strip(), "a": dbk_surname(authors)})


_dbk_cache = {}          # (název, příjmení) -> adresa knihy (jen úspěchy)
_dbk_lock = threading.Lock()
_dbk_last = [0.0]
DBK_BOOK_RE = re.compile(r'href="(?:https?://www\.databazeknih\.cz)?(/(?:knihy|prehled-knihy)/([a-z0-9][a-z0-9-]*?)-(\d+))/?"')


def slugify(t):
    return re.sub(r"[^a-z0-9]+", "-", fold(t)).strip("-")


def page_text(html):
    return " " + re.sub(r"[^a-z0-9]+", " ", fold(re.sub(r"<[^>]+>", " ", html))) + " "


def dbk_candidates(html, title, surname):
    """Výsledky hledání: každá kniha s úsekem HTML až po další knihu.
    Vrací [{path, slug, autor_ok, nazev_ok}]."""
    hits = [(m.start(), m.group(1), m.group(2)) for m in DBK_BOOK_RE.finditer(html)]
    out, seen = [], set()
    want_slug, want_sur = slugify(title), " " + slugify(surname).replace("-", " ") + " "
    for i, (pos, path, slug) in enumerate(hits):
        if path in seen:
            continue
        seen.add(path)
        end = next((p for p, pa, _ in hits[i + 1:] if pa != path), len(html))
        block = page_text(html[pos:min(end, pos + 2500)])
        out.append({"path": path, "slug": slug,
                    "autor_ok": bool(surname) and want_sur in block,
                    "nazev_ok": slug == want_slug,
                    "nazev_konec": slug.endswith("-" + want_slug),  # se sérií: harry-hole-snehulak
                    "nazev_zacatek": slug.startswith(want_slug + "-"),
                    "text": block.strip()[:160]})
    return out


def dbk_pick(html, title, surname):
    """Jen kniha, u které sedí autor; přednost má přesný název. Jinak None (→ obyčejné hledání)."""
    cands = dbk_candidates(html, title, surname)
    for key in ("nazev_ok", "nazev_konec", "nazev_zacatek"):
        for c in cands:
            if c["autor_ok"] and c[key]:
                return DBK_BASE + c["path"]
    return None


def dbk_fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html", "Accept-Language": "cs"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        return resp.geturl(), resp.read(2_000_000).decode("utf-8", "replace")


def dbk_resolve(title, surname, info=None):
    """Adresa knihy v Databázi knih, nebo None.
    Jen jeden dotaz na kliknutí, nejvýš jeden za sekundu, úspěch v paměti."""
    title, surname = title.strip()[:120], surname.strip()[:60]
    if not title or not surname:
        return None
    key = (fold(title), fold(surname))
    with _dbk_lock:
        if key in _dbk_cache and info is None:
            return _dbk_cache[key]
        wait = _dbk_last[0] + 1.0 - time.time()
        if wait > 0:
            time.sleep(wait)
        _dbk_last[0] = time.time()
    try:
        final, html = dbk_fetch(dbk_search_url(f"{title} {surname}"))
    except Exception as e:  # noqa: BLE001 – nevadí, otevře se obyčejné hledání
        if info is not None:
            info["chyba"] = str(e)[:200]
        return None
    m = re.match(r"https?://www\.databazeknih\.cz(/(?:knihy|prehled-knihy)/[a-z0-9-]+-\d+)", final)
    if m:  # vyhledávání rovnou přesměrovalo na knihu – ověřit autora na její stránce
        url = DBK_BASE + m.group(1) if (" " + slugify(surname).replace("-", " ") + " ") in page_text(html) else None
    else:
        url = dbk_pick(html, title, surname)
    if info is not None:
        info.update({"adresa": final, "kandidati": dbk_candidates(html, title, surname)[:15]})
    if url:
        with _dbk_lock:
            if len(_dbk_cache) > 5000:
                _dbk_cache.clear()
            _dbk_cache[key] = url
    return url


_cover_sem = threading.Semaphore(2)
_cover_cache = {}


def cover_lookup(title, author):
    """Obálka podle názvu a autora z Open Library (poslední záloha, když žádné ISBN obálku nemá)."""
    title, author = title.strip()[:120], author.strip()[:80]
    if not title:
        return None
    key = (fold(title), fold(author))
    hit = _cover_cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    url = None
    with _cover_sem:
        if GOOGLE_KEY:  # české vydání z Google Books, když sedí název (a autor)
            sur = author.split()[-1] if author else ""
            tk, fsur = title_key(title), fold(sur)
            variants = [sur] + ([fsur] if sur and fsur != sur.lower() else [])  # Nesbø i Nesbo
            for v in variants:
                q = f'intitle:"{title.split(":")[0]}"' + (f' inauthor:"{v}"' if v else "")
                try:
                    data = fetch_json("https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(
                        {"q": q, "maxResults": "10", "key": GOOGLE_KEY}), timeout=8)
                except SourceError:
                    break
                for it in data.get("items") or []:
                    g = google_to_book(it, {})
                    if not g or not g.get("cover"):
                        continue
                    gk = title_key(g["title"])
                    by = any(fsur and fsur in fold(a) for a in g.get("authors") or [])
                    if gk == tk or (by and gk.startswith(tk + " ")):  # „Pudlenka, aneb…“, „Kalendář (jak je rok dlouhý)“
                        url = g["cover"]
                        break
                if url:
                    break
        for params in ([] if url else ({"title": title, "author": author}, {"q": f"{title} {author}"})):
            try:
                data = fetch_json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(
                    dict(params, limit="10", fields="cover_i,author_name")), timeout=8)
            except SourceError:
                return None  # chybu si nepamatujeme
            sur = fold(author.split()[-1]) if author else ""
            c = next((d["cover_i"] for d in data.get("docs", []) if d.get("cover_i")
                      and (not sur or any(sur in fold(a) for a in d.get("author_name") or []))), None)
            if c:
                url = f"https://covers.openlibrary.org/b/id/{c}-M.jpg"
                break
    if len(_cover_cache) > 5000:
        _cover_cache.clear()
    _cover_cache[key] = (time.time(), url)
    return url


def author_all_books(autor, lang, notes):
    """Všechna díla autora, každé jednou.
    Česky/anglicky: hlavní zdroj jsou vydání v daném jazyce z Google Books (název + popis),
    doplněná o díla, u kterých Open Library zná vydání v tom jazyce. Jinak seznam děl z Open Library."""
    lang3 = {"cs": "cze", "en": "eng"}.get(lang)
    found, google_ok = {}, False

    def put(b):
        tk = title_key(b["title"])
        if not tk:
            return
        old = found.get(tk)
        if not old:
            found[tk] = b
        else:  # stejná kniha v jiném vydání: doplň chybějící údaje, rok nech nejstarší
            for f in ("description", "pages", "cover", "orig_title"):
                if not old.get(f) and b.get(f):
                    old[f] = b[f]
            if b.get("year") and (not old.get("year") or b["year"] < old["year"]):
                old["year"] = b["year"]

    # 1) Google Books – vydání ve zvoleném jazyce
    if lang3:
        for start in range(0, 240, 40):
            params = {"q": f'inauthor:"{autor}"', "printType": "books", "maxResults": "40",
                      "startIndex": str(start), "langRestrict": lang}
            if GOOGLE_KEY:
                params["key"] = GOOGLE_KEY
            try:
                items = fetch_json("https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(params)).get("items") or []
            except SourceError as e:
                notes.append(f"Google Books teď nefunguje ({e})" + ("" if GOOGLE_KEY else " – chybí klíč API, bez něj Google neodpovídá") + ".")
                break
            google_ok = True
            for it in items:
                b = google_to_book(it, {})
                if b and by_author(b, autor) and (b.get("language") in (None, lang)):
                    b.update(orig_title=None, in_lang=True)
                    put(b)
            if len(items) < 40:
                break

    # 2) Open Library – seznam děl (+ vydání ve zvoleném jazyce)
    key = ol_author_key(autor)
    q = f"author_key:{key}" if key else f'author:"{autor}"'
    try:
        if lang3:
            params = {"q": f"{q} language:{lang3}", "lang": lang, "limit": "100",
                      "fields": OL_FIELDS + ",editions,editions.title,editions.language,editions.cover_i"}
            for d in fetch_json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)).get("docs", []):
                eds = (d.get("editions") or {}).get("docs") or []
                ed = next((e for e in eds if lang3 in (e.get("language") or [])), None)
                if not ed or not ed.get("title"):
                    continue
                cover = ed.get("cover_i") or d.get("cover_i")
                put({"id": "ol:" + d["key"], "title": ed["title"],
                     "orig_title": d["title"] if title_key(d["title"]) != title_key(ed["title"]) else None,
                     "authors": d.get("author_name") or [autor], "year": d.get("first_publish_year"),
                     "pages": d.get("number_of_pages_median"), "description": "",
                     "cover": f"https://covers.openlibrary.org/b/id/{cover}-M.jpg" if cover else None,
                     "link": "https://openlibrary.org" + d["key"], "in_lang": True, "source": "Open Library"})
        if not lang3 or not google_ok:
            # bez jazyka (nebo když Google nejede): všechna díla v originále
            for page in (1, 2):
                params = {"q": q, "fields": OL_FIELDS, "limit": "100", "page": str(page), "sort": "old"}
                docs = fetch_json("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)).get("docs", [])
                for d in docs:
                    if d.get("key") and d.get("title") and (key or any(name_matches(a, autor) for a in d.get("author_name") or [])):
                        put({"id": "ol:" + d["key"], "title": d["title"], "orig_title": None,
                             "authors": d.get("author_name") or [autor], "year": d.get("first_publish_year"),
                             "pages": d.get("number_of_pages_median"), "description": "",
                             "cover": f"https://covers.openlibrary.org/b/id/{d['cover_i']}-M.jpg" if d.get("cover_i") else None,
                             "link": "https://openlibrary.org" + d["key"], "in_lang": None if not lang3 else False,
                             "source": "Open Library"})
                if len(docs) < 100:
                    break
            if lang3 and not google_ok:
                notes.append("Bez Google Books mám jen originální názvy z Open Library, české názvy a popisy doplním, až Google pojede.")
    except SourceError as e:
        notes.append(f"Open Library teď nefunguje ({e}).")
    return list(found.values())


WRITER_JOBS = ["Q36180", "Q6625963", "Q482980", "Q49757", "Q214917", "Q4853732", "Q18844224", "Q11774202"]


def wd_search_writers(query):
    """Fulltextové hledání ve Wikidatech jen mezi lidmi s povoláním spisovatel/romanopisec/autor/básník…"""
    jobs = "|".join(f"P106={q}" for q in WRITER_JOBS)
    data = fetch_json("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "generator": "search", "gsrsearch": f"{query} haswbstatement:{jobs}",
         "gsrlimit": "10", "prop": "entityterms", "wbetterms": "label|description",
         "wbetlanguage": "cs", "format": "json"}))
    pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
    out = []
    for p in pages:
        terms = p.get("entityterms") or {}
        label = (terms.get("label") or [None])[0]
        if label and p.get("title", "").startswith("Q"):
            out.append((p["title"], label, (terms.get("description") or [""])[0]))
    return out


# --- Wikidata: české názvy děl -----------------------------------------------

WORK_TYPES = {"Q7725634", "Q47461344", "Q8261", "Q571", "Q1279564",  # literární dílo, psané dílo, román, kniha, sbírka povídek
              "Q116476516", "Q1164267", "Q108329152"}  # dramatické dílo, cestopis, sbírka
EDITION_TYPE = "Q3331189"
SKIP_TYPES = {"Q277759", "Q1667921", "Q13442814", "Q49084", "Q5185279", "Q1371849",  # série, vědecký článek, povídka, báseň, sloupek
              "Q1980247", "Q191067", "Q5707594", "Q909887", "Q11022340"}  # kapitola, článek, novinový článek, črta, zpěv

WD_QUERY = """SELECT ?w ?a ?cs ?en ?orig ?work ?dbk ?isbn ?d ?perf ?inc ?img ?type ?ol ?wp WHERE {
  VALUES ?a { %s }
  ?w wdt:P50 ?a ; wdt:P31 ?type .
  OPTIONAL { ?w rdfs:label ?cs FILTER(LANG(?cs)="cs") }
  OPTIONAL { ?w rdfs:label ?en FILTER(LANG(?en)="en") }
  OPTIONAL { ?w wdt:P1476 ?orig }
  OPTIONAL { ?w wdt:P629 ?work }
  OPTIONAL { ?w wdt:P10386 ?dbk }
  OPTIONAL { ?w wdt:P212 ?isbn }
  OPTIONAL { ?w wdt:P577 ?d }
  OPTIONAL { ?w wdt:P1191 ?perf }
  OPTIONAL { ?w wdt:P571 ?inc }
  OPTIONAL { ?w wdt:P18 ?img }
  OPTIONAL { ?w wdt:P648 ?ol }
  OPTIONAL { ?wpcs schema:about ?w ; schema:isPartOf <https://cs.wikipedia.org/> }
  OPTIONAL { ?wpen schema:about ?w ; schema:isPartOf <https://en.wikipedia.org/> }
  BIND(IF(BOUND(?wpcs) || BOUND(?wpen), "1", "0") AS ?wp)
} LIMIT 8000"""


def wd_author_ids(autor, qid=None):
    """QID autora ve Wikidatech. Vybraný ze seznamu má QID rovnou, jinak hledáme jménem (i bez diakritiky)."""
    if qid:
        return [qid]
    ids = [q for q, _, _ in wd_search_writers(autor)]
    if not ids and fold(autor) != norm(autor):
        ids = [q for q, _, _ in wd_search_writers(fold(autor))]
    return ids[:5]


def wd_rows(qids):
    """Řádky děl a vydání; každý autor zvlášť (souběžně), aby plodný autor neusekl ostatní limitem."""
    qids = list(qids)
    if len(qids) > 1:
        with ThreadPoolExecutor(max_workers=4) as ex:
            parts = list(ex.map(lambda q: _safe_rows(q), qids))
        if all(p is None for p in parts):
            raise SourceError("Wikidata neodpovídají")
        return [r for p in parts if p for r in p]
    q = WD_QUERY % " ".join("wd:" + x for x in qids)
    data = fetch_json("https://query.wikidata.org/sparql?" + urllib.parse.urlencode({"format": "json", "query": q}), timeout=45)
    out = []
    for b in data.get("results", {}).get("bindings", []):
        r = {}
        for k, v in b.items():
            val = v.get("value", "").replace("http://www.wikidata.org/entity/", "")
            r[k] = val
            if k == "orig":
                r["orig_lang"] = v.get("xml:lang", "")
        out.append(r)
    return out


def _safe_rows(qid):
    try:
        return wd_rows([qid])
    except SourceError:
        return None


def wd_group_works(rows, lang):
    """Z řádků Wikidat (díla + jednotlivá vydání) poskládá seznam děl, každé jednou."""
    items = {}
    for r in rows:
        it = items.setdefault(r["w"], {"id": r["w"], "a": r.get("a"), "types": set(), "cs": None, "en": None,
                                       "orig": None, "orig_lang": None, "work": None, "dbk": None, "ol": None,
                                       "isbn": set(), "years": set(), "perf": set(), "inc": set(),
                                       "img": None, "wp": False})
        it["types"].add(r.get("type"))
        for k in ("cs", "en", "work", "dbk", "ol", "img"):
            if r.get(k) and not it[k]:
                it[k] = r[k]
        # víc názvů (P1476) v různých jazycích: přednost má angličtina, pak cokoli kromě češtiny
        rank = lambda l: 2 if l == "en" else (0 if l == "cs" else 1)
        if r.get("orig") and (not it["orig"] or rank(r.get("orig_lang")) > rank(it["orig_lang"])):
            it["orig"], it["orig_lang"] = r["orig"], r.get("orig_lang")
        if r.get("isbn"):
            it["isbn"].add(r["isbn"])
        if r.get("wp") == "1":
            it["wp"] = True
        for src, dst in (("d", "years"), ("perf", "perf"), ("inc", "inc")):
            y = parse_year(r.get(src))
            if y:
                it[dst].add(y)
    items = {k: v for k, v in items.items() if not (v["types"] & SKIP_TYPES) and (v["cs"] or v["en"] or v["orig"])}

    parent = {k: k for k in items}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        parent[find(x)] = find(y)

    for k, it in items.items():  # vydání -> dílo
        if it["work"] in items:
            union(k, it["work"])
    by_key = {}
    for k, it in items.items():  # stejný (český nebo originální) název -> stejné dílo
        for t in (it["cs"], it["orig"]):
            tk = title_key(t)
            if tk:
                if tk in by_key:
                    union(k, by_key[tk])
                else:
                    by_key[tk] = k

    groups = {}
    for k in items:
        groups.setdefault(find(k), []).append(items[k])

    works = []
    for members in groups.values():
        is_work = lambda m: bool(m["types"] & WORK_TYPES) and EDITION_TYPE not in m["types"]
        wk = [m for m in members if is_work(m)]
        cz_eds = [m for m in members if EDITION_TYPE in m["types"] and m["orig_lang"] == "cs"]
        cs_title = next((m["cs"] for m in wk if m["cs"]), None)
        if not cs_title and cz_eds:
            # český název z vydání: raději krátký titul (P1476) než popisek s podtitulem
            cs_title = Counter(m["orig"] or m["cs"] for m in cz_eds).most_common(1)[0][0]
        orig = next((m["orig"] for m in wk if m["orig"] and m["orig_lang"] != "cs"), None)
        en = next((m["en"] for m in wk if m["en"]), None)
        if not wk and not cz_eds:
            continue  # samotné cizojazyčné vydání bez díla – spíš šum
        if not any(m["wp"] or m["isbn"] or m["ol"] for m in members):
            continue  # bez článku na české/anglické Wikipedii, ISBN i záznamu v Open Library: povídka, fejeton, kapitola…
        # rok prvního vydání: vydání (P577) nebo premiéra (P1191) díla; jinak vznik díla (P571);
        # jinak nejstarší známé vydání v jakémkoli jazyce
        work_years = [y for m in wk for y in m["years"] | m["perf"]] or [y for m in wk for y in m["inc"]]
        years = work_years or [y for m in members for y in m["years"] | m["perf"]]
        cz_isbn = sorted(((max(m["years"] or {0}), i) for m in cz_eds for i in m["isbn"]), reverse=True)
        other_isbn = [i for m in members if m not in cz_eds for i in sorted(m["isbn"])]
        works.append({
            "qid": (wk[0] if wk else members[0])["id"],
            "cs": cs_title, "en": en, "orig": orig,
            "in_cs": bool(cs_title and (cz_eds or any(m["cs"] for m in wk))),
            "year": min(years) if years else None, "first_pub": bool(work_years),
            "dbk": next((m["dbk"] for m in members if m["dbk"]), None),
            "isbn": cz_isbn[0][1] if cz_isbn else next((i for m in members for i in m["isbn"]), None),
            "isbns": [i for _, i in cz_isbn[:3]] + other_isbn[:2],
            "img": next((m["img"] for m in wk if m["img"]), None) or next((m["img"] for m in members if m["img"]), None),
            "ol": next((m["ol"] for m in wk if m["ol"]), None) or next((m["ol"] for m in members if m["ol"]), None),
            "a": members[0].get("a"),
        })
    return works


def covers_for(isbn=None, ol=None, isbns=(), img=None):
    """Kandidáti na obálku (prohlížeč zkouší postupně): česká vydání podle ISBN, obrázek z Wikidat,
    další vydání, obálka díla z Open Library."""
    out = []
    for i in ([isbn] if isbn else []) + [x for x in isbns if x != isbn]:
        u = f"https://covers.openlibrary.org/b/isbn/{i.replace('-', '')}-M.jpg?default=false"
        if u not in out:
            out.append(u)
    if img:
        name = urllib.parse.unquote(img.rsplit("/", 1)[-1])
        out.insert(min(len(out), 3), "https://commons.wikimedia.org/wiki/Special:FilePath/"
                   + urllib.parse.quote(name.replace(" ", "_")) + "?width=300")
    if ol:
        kind = "w" if ol.endswith("W") else "b"
        out.append(f"https://covers.openlibrary.org/{kind}/olid/{ol}-M.jpg?default=false")
    return out


def wd_works_to_books(works, lang, author_names, notes=None, recent_untranslated=True):
    this_year = date.today().year
    out, hidden = [], 0
    for w in works:
        not_cs = False
        if lang == "cs":
            if w["in_cs"]:
                title = w["cs"]
            elif recent_untranslated and w["year"] and w["year"] >= this_year - 4 and w["first_pub"]:
                title, not_cs = w["en"] or w["orig"], True  # novinka, česky (zatím) nevyšla
            else:
                hidden += 1
                continue
        elif lang == "en":
            title = w["en"] or w["orig"] or w["cs"]
        else:
            title = w["cs"] or w["orig"] or w["en"]
        if not title:
            continue
        cov = covers_for(w["isbn"], w["ol"], w.get("isbns", ()), w.get("img"))
        out.append({
            "id": "wd:" + w["qid"], "title": title,
            "orig_title": w["orig"] if w["orig"] and title_key(w["orig"]) != title_key(title) else None,
            "authors": [author_names.get(w.get("a"), "")] if author_names.get(w.get("a")) else [],
            "year": w["year"], "first_pub": w["first_pub"], "pages": None, "description": "",
            "cover": cov[0] if cov else None, "covers": cov,
            "link": "https://www.wikidata.org/wiki/" + w["qid"], "isbn": w["isbn"], "dbk_id": w["dbk"],
            "in_lang": (not not_cs) if lang == "cs" else None, "source": "Wikidata",
        })
    if hidden and notes is not None:
        notes.append(f"Dalších {hidden} starších děl česky podle Wikidat nevyšlo, ty nezobrazuji.")
    return out


def wikidata_author_books(autor, lang, notes, qid=None):
    qids = wd_author_ids(autor, qid)
    if not qids:
        return None
    rows = wd_rows(qids[:2])
    if not rows:
        return None
    best = Counter(r["a"] for r in rows).most_common(1)[0][0]  # autor s nejvíc díly
    works = wd_group_works([r for r in rows if r["a"] == best], lang)
    return wd_works_to_books(works, lang, {best: autor}, notes)


def wd_similar(autor, ans, notes):
    """Podobný styl: autoři se stejným žánrem (a ideálně ze stejné země), jejich česky vydané knihy."""
    lang = ans.get("jazyk", "cs")
    qids = wd_author_ids(autor, ans.get("autor_qid"))
    if not qids:
        return None
    me = qids[0]
    ent = fetch_json("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "wbgetentities", "ids": me, "props": "claims|labels", "languages": "cs|en", "format": "json"}))
    claims = ((ent.get("entities") or {}).get(me) or {}).get("claims") or {}
    ids = lambda p: [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims.get(p, [])
                     if c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")]
    genres, countries, langs = ids("P136"), ids("P27"), ids("P1412")
    if not genres:
        return None
    books = wd_books_by_genres(genres, lang, me, countries, langs)
    for b in books:
        b["reasons"] = [f"podobné jako {autor}"]
    return books


def wd_books_by_genres(genres, lang, me=None, countries=(), langs=()):
    """Autoři píšící v daných žánrech (Wikidata, fulltext – rychlé) a jejich česky vydané knihy."""
    jobs = "|".join(f"P106={q}" for q in WRITER_JOBS)
    g = "|".join(f"P136={x}" for x in genres)
    searches = []
    if countries:
        searches.append(f"haswbstatement:{g} haswbstatement:{jobs} haswbstatement:" + "|".join(f"P27={c}" for c in countries))
    if langs:
        searches.append(f"haswbstatement:{g} haswbstatement:{jobs} haswbstatement:" + "|".join(f"P1412={c}" for c in langs))
    searches.append(f"haswbstatement:{g} haswbstatement:{jobs}")
    cands = []
    for sq in searches:
        data = fetch_json("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "generator": "search", "gsrsearch": sq, "gsrlimit": "30", "prop": "entityterms",
             "wbetterms": "label", "wbetlanguage": "cs", "format": "json"}))
        for p in sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 99)):
            label = ((p.get("entityterms") or {}).get("label") or [None])[0]
            if label and p["title"] != me and p["title"] not in [c[0] for c in cands]:
                cands.append((p["title"], label))
    if not cands:
        return []
    # pár autorů z čela seznamu + trocha náhody, ať „Ukaž jiné“ dává jiné knihy
    top = cands[:5] + random.sample(cands[5:30], min(5, len(cands[5:30])))
    rows = wd_rows([q for q, _ in top])
    names = dict(top)
    books = []
    for q in names:
        works = wd_group_works([r for r in rows if r.get("a") == q], lang)
        books += wd_works_to_books(works, lang, names, None, recent_untranslated=False)
    return books


GENRE_WD = {
    "fantasy": ["Q132311"], "scifi": ["Q24925"], "detektivka": ["Q186424", "Q5937792", "Q20664530"],
    "thriller": ["Q182015"], "romantika": ["Q858330"], "historicky": ["Q1196408", "Q192239"],
    "horor": ["Q193606", "Q16575965"], "humor": ["Q121389176", "Q2561390", "Q40831"], "klasika": ["Q8261"],
    "zivotopis": ["Q36279"], "naucna": ["Q1129795"], "rozvoj": ["Q3739522"],
    "dobrodruzne": ["Q319226", "Q21802675"], "mladez": ["Q1233720", "Q131539"],
}


def pick_and_format(books, ans, notes, n=3):
    """Z každého autora nejvýš jedna kniha, náhodně; období a „už jsem četl“ se dodrží."""
    this_year = date.today().year
    skip = set(ans.get("vynechat") or [])
    books = [b for b in books if b["id"] not in skip and book_era_ok(b, ans.get("obdobi"), this_year)]
    random.shuffle(books)
    picked, used = [], set()
    for b in books:
        a = tuple(b["authors"])
        if a in used:
            continue
        used.add(a)
        picked.append(b)
        if len(picked) == n:
            break
    return picked, len(books)


def format_wd(b):
    why = list(b.get("reasons") or [])
    if b.get("year"):
        why.append(f"poprvé vydáno {b['year']}" if b.get("first_pub") else f"nejstarší známé vydání {b['year']}")
    if b.get("orig_title"):
        why.append(f"originál: {b['orig_title']}")
    return {"id": b["id"], "title": b["title"], "authors": b["authors"], "year": b["year"], "pages": None,
            "description": (b.get("description") or "")[:700], "cover": b.get("cover"), "covers": b.get("covers") or [], "link": b["link"],
            "source": "Wikidata", "reasons": why,
            "dbk_link": dbk_link(b["title"], b["authors"], b.get("isbn"), b.get("dbk_id"))}


def google_enrich(books):
    """S klíčem doplní z Google Books obálku a popis (rok necháváme z Wikidat = první vydání)."""
    if not GOOGLE_KEY or not books:
        return books

    def one(b):
        sur = (b.get("authors") or [""])[0].split()[-1:] or [""]
        q = f'intitle:"{b["title"].split(":")[0]}"' + (f' inauthor:"{sur[0]}"' if sur[0] else "")
        try:
            data = fetch_json("https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(
                {"q": q, "langRestrict": "cs", "maxResults": "5", "key": GOOGLE_KEY}), timeout=8)
        except SourceError:
            return
        for it in data.get("items") or []:
            g = google_to_book(it, {})
            if not g or title_key(g["title"]) != title_key(b["title"]):
                continue
            if g.get("description") and not b.get("description"):
                b["description"] = g["description"]
            if g.get("cover"):
                b["covers"] = [g["cover"]] + [c for c in (b.get("covers") or []) if c != g["cover"]]
                b["cover"] = g["cover"]
            if b.get("description") and b.get("cover"):
                return

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(one, books))
    return books


def genre_list(ans, notes):
    """Doporučení podle žánru z Wikidat – funguje i bez Google Books."""
    zanry = ans.get("zanry") or random.sample(["detektivka", "fantasy", "scifi", "historicky", "humor", "thriller"], 2)
    books = []
    with ThreadPoolExecutor(max_workers=4) as ex:  # žánry souběžně, každý dotaz trvá pár sekund
        futures = {z: ex.submit(wd_books_by_genres, GENRE_WD[z], ans.get("jazyk", "cs")) for z in zanry}
        for z, f in futures.items():
            try:
                found = f.result()
            except SourceError as e:
                notes.append(f"Wikidata teď nefungují ({e}).")
                continue
            for b in found:
                b["reasons"] = [f"žánr {GENRES[z]['label']}"]
            books += found
    picked, total = pick_and_format(books, ans, notes)
    if books and not picked:
        notes.append("Ve zvoleném období jsem nic nenašel, zkus jiné období.")
    return [format_wd(b) for b in google_enrich(picked)], total


def similar_list(ans):
    autor, era = ans["autor"], ans.get("obdobi")
    notes = []
    try:
        books = wd_similar(autor, ans, notes)
    except SourceError as e:
        notes.append(f"Wikidata teď nefungují ({e}).")
        books = None
    if not books:
        return None
    this_year = date.today().year
    skip = set(ans.get("vynechat") or [])
    picked, _ = pick_and_format(books, ans, notes)
    # k podobným přidej jednu z nejnovějších knih samotného autora (česky vydanou)
    try:
        own = wikidata_author_books(autor, ans.get("jazyk", "cs"), [], ans.get("autor_qid")) or []
    except SourceError:
        own = []
    own = [b for b in own if b.get("in_lang") is not False and b["id"] not in skip
           and book_era_ok(b, era, this_year) and b.get("year")]
    # přednost mají knihy se známým prvním vydáním (ne sborníky a reedice)
    newest = sorted(own, key=lambda b: (bool(b.get("first_pub")), b["year"]), reverse=True)[:3]
    if newest:
        b = dict(random.choice(newest))
        b["authors"] = [autor]
        b["reasons"] = [f"novější kniha od {autor}"]
        picked.insert(0, b)
    out = [format_wd(b) for b in google_enrich(picked)]
    if not out:
        notes.append("Ve zvoleném období jsem podobné knihy nenašel.")
    return {"books": out, "source": "Wikidata", "notes": notes, "candidates": len(books)}


def author_list(ans):
    autor, lang, era = ans["autor"], ans.get("jazyk", "cs"), ans.get("obdobi")
    notes = []
    books = None
    try:
        books = wikidata_author_books(autor, lang, notes, ans.get("autor_qid"))
    except SourceError as e:
        notes.append(f"Wikidata teď nefungují ({e}), beru Google Books a Open Library.")
    if books:
        if GOOGLE_KEY:  # popisy a obálky z Google Books
            extra = {title_key(b["title"]): b for b in author_all_books(autor, lang, []) if b.get("source") == "Google Books"}
            known = set()
            for b in books:
                known.add(title_key(b["title"]))
                g = extra.get(title_key(b["title"]))
                if g:
                    for f in ("description", "pages"):
                        if g.get(f):
                            b[f] = g[f]
                    if g.get("cover"):
                        b["covers"] = [g["cover"]] + (b.get("covers") or [])
                        b["cover"] = g["cover"]
            for tk, g in extra.items():  # české knihy, které Wikidata ještě nemají (novinky)
                if tk not in known:
                    books.append(dict(g, orig_title=None, in_lang=True, first_pub=False))
    else:
        books = author_all_books(autor, lang, notes)
    this_year = date.today().year
    in_era = [b for b in books if book_era_ok(b, era, this_year)]
    if era and era != "jedno" and books and not in_era:
        notes.append("Ve zvoleném období od autora nic není, ukazuji všechny jeho knihy.")
    elif len(in_era) < len(books):
        notes.append(f"Ve zvoleném období je {len(in_era)} z {len(books)} knih.")
    books = in_era or books
    jazyk = {"cs": "česky", "en": "anglicky"}.get(lang)
    out = []
    for b in sorted(books, key=lambda b: (b["year"] or 9999, fold(b["title"]))):
        why = []
        if b.get("year"):
            why.append(f"poprvé vydáno {b['year']}" if b.get("first_pub") else
                       (f"nejstarší známé vydání {b['year']}" if b.get("source") == "Wikidata" else f"rok vydání {b['year']}"))
        if b.get("orig_title"):
            why.append(f"originál: {b['orig_title']}")
        if jazyk and b.get("in_lang") is False:
            why.append(f"novinka, {jazyk} zatím nevyšla" if b.get("source") == "Wikidata" else f"originální název, {jazyk} jsem nenašel")
        out.append({
            "id": b["id"], "title": b["title"], "authors": b["authors"], "year": b["year"], "pages": b.get("pages"),
            "description": (b.get("description") or "")[:700], "cover": b.get("cover"),
            "covers": b.get("covers") or ([b["cover"]] if b.get("cover") else []), "link": b.get("link"),
            "source": b["source"], "reasons": why,
            "dbk_link": dbk_link(b["title"], [autor], b.get("isbn"), b.get("dbk_id")),
        })
    if not out:
        notes.append(f"Od autora „{autor}“ jsem žádné knihy nenašel.")
    src = sorted({b["source"] for b in books}) or ["—"]
    return {"books": out, "mode": "autor", "autor": autor, "source": " + ".join(src), "notes": notes, "candidates": len(out)}


# --- Hodnocení a výběr --------------------------------------------------------

def score(book, ans, profile):
    s, why = 0.0, []
    text = (book["title"] + " " + book["description"] + " " + " ".join(book["categories"])).lower()

    if book.get("via") == "autor":
        s += 4
        why.append(f"od autora {ans['autor']}")
    if book.get("genre"):
        s += 3
        why.append(f"žánr {GENRES[book['genre']]['label']}")

    if profile:
        overlap = len(words(text) & profile["words"])
        bonus = min(overlap, 4) * 0.75 + (1.5 if book.get("via") == "styl" else 0)
        s += bonus
        if bonus >= 1.5:
            why.append(f"podobné jako {profile['name']}")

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

    if ans.get("obdobi") not in ("", "jedno") and book["year"]:
        why.append(f"vydáno {book['year']}")

    kw = ans.get("klicove_slovo", "").strip().lower()
    if kw and any(w in text for w in kw.split() if len(w) > 2):
        s += 2
        why.append(f"téma „{ans['klicove_slovo'].strip()}“")

    want = ans.get("jazyk")
    if want in ("cs", "en") and book.get("language") and book["language"] not in (want, {"cs": "cze", "en": "eng"}[want]):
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
    lang, era, autor = ans.get("jazyk", "cs"), ans.get("obdobi"), ans.get("autor", "")
    if autor and not ans.get("autor_vybran"):
        # napsané ručně (třeba „nesbo“) -> zkusíme najít skutečné jméno
        cands = find_authors(autor, limit=1)
        if cands and cands[0]["name"] != autor and name_matches(cands[0]["name"], autor):
            autor = ans["autor"] = cands[0]["name"]
    jeho = bool(autor) and ans.get("autor_rezim") == "jeho"
    if jeho:
        return author_list(ans)
    if autor:
        res = similar_list(ans)
        if res:
            return res
    podobne = bool(autor) and not jeho
    books, used, notes, profile = [], None, [], None
    if not podobne:
        # Wikidata znají žánry spolehlivěji (Open Library za „detektivku“ dávala i Harryho Pottera)
        # a dávají rok prvního vydání; Google Books (s klíčem) doplní obálky a popisy.
        # Google Books / Open Library jen jako záloha.
        wd_books, total = genre_list(ans, notes)
        if wd_books:
            return {"books": wd_books, "source": "Wikidata", "notes": notes, "candidates": total}
    for name, search in SOURCES:
        if name == "Google Books" and not GOOGLE_KEY:
            continue
        try:
            if podobne:
                profile = author_profile(autor, lang, search)
                if not profile:
                    notes.append(f"Autora „{autor}“ jsem v {name} nenašel, hledám bez něj.")
            specs = build_specs(ans, profile)
            # u autora necháme rok až na filtr níž, ať Google neřadí podle novosti cizí knihy
            books = search(specs, lang, None if jeho else era)
            if jeho:
                books = [b for b in books if by_author(b, autor)]
                if not books and lang in ("cs", "en"):
                    books = [b for b in search(specs, "jedno") if by_author(b, autor)]
                    if books:
                        notes.append(f"V požadovaném jazyce od autora nic není, ukazuji jiné jazyky.")
        except SourceError as e:
            notes.append(f"{name} teď nefunguje ({e}).")
            continue
        if books:
            used = name
            break
        notes.append(f"{name} nic nenašel." if not jeho else f"{name} nemá od autora „{autor}“ žádné knihy.")

    if not books and not jeho and podobne:
        wd_books, total = genre_list(ans, notes)
        if wd_books:
            notes[:] = [n for n in notes if "Google" not in n and "Open Library" not in n]
            return {"books": wd_books, "source": "Wikidata", "notes": notes, "candidates": total}

    this_year = date.today().year
    skip = set(ans.get("vynechat") or [])

    def vyber(ignore_era):
        seen, out, dropped = set(), [], 0
        for b in books:
            key = (fold(b["title"]), tuple(fold(a) for a in b["authors"][:1]))
            if b["id"] in skip or key in seen:
                continue
            if podobne and by_author(b, autor):
                continue  # chceme podobné autory, ne jeho samotného
            if not ignore_era and not era_ok(b["year"], era, this_year):
                dropped += 1
                continue
            seen.add(key)
            out.append(b)
        return out, dropped

    uniq, dropped_era = vyber(False)
    if jeho and not uniq and dropped_era:
        uniq, _ = vyber(True)
        notes.append(f"Od autora „{autor}“ nic ve zvoleném období není, ukazuji jeho ostatní knihy.")
        dropped_era = 0

    scored = []
    for b in uniq:
        sc, why = score(b, ans, profile)
        b = dict(b, reasons=why, description=b["description"][:700])
        b.pop("via", None)
        b["dbk_link"] = dbk_link(b["title"], b["authors"])
        scored.append((sc, b))
    scored.sort(key=lambda x: x[0], reverse=True)
    if len(scored) < 3 and dropped_era:
        notes.append("Podle zvoleného období toho moc nezbylo, zkus ubrat jiné podmínky.")
    return {"books": [b for _, b in scored[:3]], "source": used, "notes": notes, "candidates": len(uniq)}

def diagnostika():
    """Zkusí jeden dotaz na každý zdroj (bez cache) – pro hledání chyb v síti/klíči."""
    tests = {
        "Open Library": "https://openlibrary.org/search/authors.json?q=capek&limit=1",
        "Wikidata": "https://www.wikidata.org/w/api.php?action=wbsearchentities&search=capek&language=cs&limit=1&format=json",
        "Wikidata SPARQL": "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote("SELECT ?x WHERE { wd:Q155855 rdfs:label ?x } LIMIT 1"),
        "Google Books": "https://www.googleapis.com/books/v1/volumes?q=capek&maxResults=1" + (f"&key={GOOGLE_KEY}" if GOOGLE_KEY else ""),
    }
    out = {"google_klic": bool(GOOGLE_KEY), "user_agent": USER_AGENT}
    for name, url in tests.items():
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                out[name] = f"OK ({resp.status})"
        except urllib.error.HTTPError as e:
            out[name] = f"chyba HTTP {e.code}"
        except Exception as e:  # noqa: BLE001
            out[name] = f"chyba: {e}"
    return out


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
        "autor": s("autor"),
        "autor_rezim": s("autor_rezim", {"podobne", "jeho"}) or "podobne",
        "autor_vybran": raw.get("autor_vybran") is True,
        "autor_qid": raw.get("autor_qid") if isinstance(raw.get("autor_qid"), str) and re.fullmatch(r"Q\d{1,12}", raw.get("autor_qid")) else "",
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
        if path == "/api/diagnostika":
            return self._json(200, diagnostika())
        if path == "/api/autori":
            q = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("q") or [""])[0].strip()[:60]
            if len(q) < 2:
                return self._json(200, {"authors": []})
            try:
                errs = []
                found = find_authors(q, errors=errs)
                out = {"authors": found}
                if not found and len(errs) >= 2:
                    out["error"] = "Databáze autorů teď neodpovídají (" + "; ".join(errs) + ")."
                return self._json(200, out)
            except Exception as e:  # noqa: BLE001
                self.log_error("Chyba hledání autora: %r", e)
                return self._json(500, {"error": "Hledání autora selhalo."})
        if path == "/api/obalka":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            url = cover_lookup((qs.get("t") or [""])[0], (qs.get("a") or [""])[0])
            if not url:
                return self._send(404, b"", "text/plain")
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if path == "/api/dbk":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            t, a = (qs.get("t") or [""])[0][:120], (qs.get("a") or [""])[0][:60]
            if not t and qs.get("q"):  # starší odkazy „název příjmení“
                parts = qs["q"][0][:150].rsplit(" ", 1)
                t, a = parts[0], (parts[1] if len(parts) > 1 else "")
            if qs.get("info"):  # kontrola: co by se vybralo (nepřesměrovává)
                info = {}
                info["vybrano"] = dbk_resolve(t, a, info)
                return self._json(200, info)
            url = dbk_resolve(t, a) or dbk_search_url(f"{t} {a}".strip())
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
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
    if not GOOGLE_KEY:
        print("POZOR: chybí GOOGLE_BOOKS_API_KEY. Google Books bez klíče neodpovídá, české názvy a popisy nebudou (viz README).")
    print(f"Doporučovač knih běží na http://{HOST}:{PORT}  (Google API klíč: {'ano' if GOOGLE_KEY else 'ne'})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
