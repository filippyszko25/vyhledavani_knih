"""Testy proti regresím. Spuštění:  python3 -m unittest discover -s tests -v
Nepotřebují internet: odpovědi databází jsou podvržené (tests/data = skutečná data z Wikidat)."""
import json
import threading
import unittest
import urllib.parse as up
import urllib.request
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402

DATA = Path(__file__).resolve().parent / "data"
NESBO_ROWS = json.loads((DATA / "wikidata_nesbo.json").read_text(encoding="utf-8"))


def wd_search(*pages):
    return {"batchcomplete": "", "query": {"pages": {str(i): {"title": q, "index": i, "entityterms": {"label": [l], "description": [d]}}
                                                   for i, (q, l, d) in enumerate(pages, 1)}}}


def gbook(id_, title, author, year, lang="cs", desc="popis"):
    return {"id": id_, "volumeInfo": {"title": title, "authors": [author], "publishedDate": str(year),
                                       "description": desc, "language": lang, "pageCount": 300}}


def row(w, a, cs=None, orig=None, year=None, typ="Q7725634", ol=None, links="3", perf=None, d_edition=None):
    b = {"w": {"value": "http://www.wikidata.org/entity/" + w}, "a": {"value": "http://www.wikidata.org/entity/" + a},
         "type": {"value": "http://www.wikidata.org/entity/" + typ}}
    if cs:
        b["cs"] = {"value": cs, "xml:lang": "cs"}
    if orig:
        b["orig"] = {"value": orig[1], "xml:lang": orig[0]}
    if year:
        b["d"] = {"value": f"{year}-01-01T00:00:00Z"}
    if ol:
        b["ol"] = {"value": ol}
    if links is not None:
        b["wp"] = {"value": "1" if links != "0" else "0"}
    if perf:
        b["perf"] = {"value": f"{perf}-01-29T00:00:00Z"}
    return b


SIMILAR_ROWS = {"results": {"bindings": [
    row("W1", "QDOYLE", "Pes baskervillský", ("en", "The Hound"), 1902, ol="OL1W"),
    row("W3", "QAGATHA", "Vražda v Orient expresu", ("en", "Murder on the Orient Express"), 1934),
    row("W4", "QMANKELL", "Vrazi bez tváře", ("sv", "Mördare utan ansikte"), 1991),
    row("W5", "QMANKELL", None, ("sv", "Jen švédsky"), 2024),
]}}


class FakeNet:
    """Podvržené API. Open Library a Google Books schválně nefungují (jako teď na Pi)."""

    def __init__(self, google=False, wikidata=True):
        self.google, self.wikidata, self.calls = google, wikidata, []

    def __call__(self, url, **kw):
        self.calls.append(url)
        q = up.parse_qs(up.urlparse(url).query)
        if "openlibrary.org" in url:
            raise server.SourceError("<urlopen error [Errno 111] Connection refused>")
        if "googleapis.com" in url:
            if not self.google:
                raise server.SourceError("HTTP 429")
            if "inauthor" in q.get("q", [""])[0]:
                return {"items": [gbook("g1", "Krvavé pouto", "Jo Nesbø", 2025)]} if q.get("startIndex", ["0"]) == ["0"] else {}
            return {"items": [gbook("g2", "Detektivka 1", "Autor A", 2023), gbook("g3", "Detektivka 2", "Autor B", 2010),
                              gbook("g4", "Detektivka 3", "Autor C", 1990)]}
        if not self.wikidata:
            raise server.SourceError("HTTP 429")
        if "wbgetentities" in url:
            cl = lambda p, v: [{"mainsnak": {"datavalue": {"value": {"id": x}}}} for x in v]
            return {"entities": {q["ids"][0]: {"claims": {"P136": cl("P136", ["Q186424"]), "P27": cl("P27", ["Q20"])}}}}
        if "generator" in q:
            s = server.fold(q["gsrsearch"][0])
            if "p136=" in s:
                return wd_search(("QMANKELL", "Henning Mankell", "švédský spisovatel"), ("QAGATHA", "Agatha Christie", "spisovatelka"),
                                 ("QDOYLE", "Arthur Conan Doyle", "spisovatel"), ("Q202693", "Jo Nesbø", "norský spisovatel"))
            if "nesbo" in s:
                return wd_search(("Q202693", "Jo Nesbø", "norský spisovatel"))
            if "capek" in s:
                return wd_search(("Q155855", "Karel Čapek", "český spisovatel"))
            return {"batchcomplete": ""}
        if "query.wikidata.org" in url:
            query = q["query"][0]
            if "wd:Q202693" in query and "VALUES ?a { wd:Q202693 }" in query:
                return NESBO_ROWS
            if "wd:Q155855" in query:
                return {"results": {"bindings": [row("C1", "Q155855", "R.U.R.", ("cs", "R.U.R."), 1920),
                                                 row("C2", "Q155855", "Válka s mloky", ("cs", "Válka s mloky"), 1936),
                                                 row("C3", "Q155855", "Krakatit", ("cs", "Krakatit"), 1924),
                                                 row("C4", "Q155855", "Povídka", ("cs", "Povídka"), 1930, typ="Q49084"),
                                                 # fejeton zapsaný jako „literární dílo“, ale bez Wikipedie, ISBN i OL
                                                 row("C5", "Q155855", "Fejeton", ("cs", "Fejeton"), 1925, links="0")]}}
            return SIMILAR_ROWS
        raise AssertionError("neočekávaná adresa " + url)


class Base(unittest.TestCase):
    net_args = {}

    def setUp(self):
        server._cache.clear()
        self.net = FakeNet(**self.net_args)
        self._orig = server.fetch_json
        server.fetch_json = self.net
        self._key = server.GOOGLE_KEY
        server.GOOGLE_KEY = "testovaci-klic" if self.net_args.get("google") else ""

    def tearDown(self):
        server.fetch_json = self._orig
        server.GOOGLE_KEY = self._key

    def rec(self, **ans):
        return server.recommend(server.clean_answers(ans))


class TestText(unittest.TestCase):
    def test_fold(self):
        self.assertEqual(server.fold("Jo Nesbø"), "jo nesbo")
        self.assertEqual(server.fold("Karel Čapek"), "karel capek")

    def test_title_key_merges_variants(self):
        self.assertEqual(server.title_key("Netopýr: první případ"), server.title_key("Netopýr"))
        self.assertEqual(server.title_key("Doktor Proktor a konec světa. Možná--"),
                         server.title_key("Doktor Proktor a konec světa, možná"))


class TestAutori(Base):
    def test_nesbo_bez_diakritiky(self):
        a = server.find_authors("nesbo")
        self.assertEqual(a[0]["name"], "Jo Nesbø")
        self.assertEqual(a[0]["qid"], "Q202693")

    def test_plne_jmeno(self):
        self.assertEqual(server.find_authors("Jo Nesbø")[0]["name"], "Jo Nesbø")

    def test_prepnuti_na_capka(self):
        self.assertEqual(server.find_authors("capek")[0]["name"], "Karel Čapek")


class TestKnihyOdAutora(Base):
    def test_nesbo_cesky(self):
        r = self.rec(autor="Jo Nesbø", autor_vybran=True, autor_qid="Q202693", autor_rezim="jeho")
        tituly = [b["title"] for b in r["books"]]
        self.assertGreaterEqual(len(tituly), 25)
        self.assertEqual(len(tituly), len({server.title_key(t) for t in tituly}), "duplicity")
        for t in ("Netopýr", "Sněhulák", "Červenka", "Krev na sněhu", "Zatmění"):
            self.assertIn(t, tituly)
        for t in ("Flaggermusmannen", "Kakerlakkene", "Rødstrupe"):
            self.assertNotIn(t, tituly)
        self.assertEqual(tituly[0], "Netopýr")  # podle roku
        self.assertTrue(all(b["dbk_link"].startswith(("https://www.databazeknih.cz/", "/api/dbk?t=")) for b in r["books"]))
        self.assertIn("/api/dbk?t=Netop%C3%BDr&a=Nesb%C3%B8", [b["dbk_link"] for b in r["books"]])

    def test_nesbo_bez_qid_jmenem(self):
        r = self.rec(autor="Jo Nesbø", autor_vybran=True, autor_rezim="jeho")
        self.assertGreaterEqual(len(r["books"]), 25)

    def test_nesbo_napsany_rucne(self):
        r = self.rec(autor="nesbo", autor_rezim="jeho")
        self.assertGreaterEqual(len(r["books"]), 25)

    def test_capek_bez_povidek(self):
        r = self.rec(autor="Karel Čapek", autor_vybran=True, autor_qid="Q155855", autor_rezim="jeho")
        self.assertEqual({b["title"] for b in r["books"]}, {"R.U.R.", "Válka s mloky", "Krakatit"})

    def test_obdobi(self):
        r = self.rec(autor="Jo Nesbø", autor_vybran=True, autor_rezim="jeho", obdobi="novinka")
        self.assertTrue(r["books"])
        self.assertTrue(all(b["year"] >= server.date.today().year - 5 for b in r["books"]))


class TestPodobnyStyl(Base):
    def test_tri_podobni_autori_a_jeho_novinka(self):
        for _ in range(5):
            r = self.rec(autor="Jo Nesbø", autor_vybran=True, autor_qid="Q202693")
            autori = [tuple(b["authors"]) for b in r["books"]]
            self.assertEqual(len(r["books"]), 4)
            self.assertEqual(len(set(autori)), 4)
            # první je novější kniha od samotného autora, další tři od podobných autorů
            self.assertEqual(autori[0], ("Jo Nesbø",))
            self.assertGreaterEqual(r["books"][0]["year"], 2015)
            self.assertIn("novější kniha od Jo Nesbø", r["books"][0]["reasons"])
            self.assertTrue(all(b["title"] != "Jen švédsky" for b in r["books"]))


class TestBezAutora(Base):
    net_args = {"google": True}

    def test_bez_odpovedi(self):
        self.assertTrue(self.rec()["books"])

    def test_novinky_jen_nove(self):
        r = self.rec(zanry=["detektivka"], obdobi="novinka")
        self.assertTrue(r["books"])
        self.assertTrue(all(b["year"] >= server.date.today().year - 5 for b in r["books"]))


class TestZanrBezGooglu(Base):
    def test_open_library_jen_zaloha(self):
        """Bez klíče má přednost Wikidata; Open Library (Harry Potter jako „detektivka“) se nepoužije."""
        calls = []
        net = self.net
        server.fetch_json = lambda url, **k: calls.append(url) or net(url, **k)
        r = self.rec(zanry=["detektivka"])
        self.assertEqual(r["source"], "Wikidata")
        self.assertFalse([u for u in calls if "openlibrary.org" in u or "googleapis" in u])
        self.assertFalse([n for n in r["notes"] if "Google" in n])

    """Na Pi teď Google ani Open Library nejdou – žánr musí fungovat přes Wikidata."""

    def test_detektivka(self):
        r = self.rec(zanry=["detektivka"])
        self.assertEqual(r["source"], "Wikidata")
        self.assertEqual(len(r["books"]), 3)
        self.assertEqual(len({tuple(b["authors"]) for b in r["books"]}), 3)
        self.assertTrue(all("žánr detektivka" in b["reasons"] for b in r["books"]))
        self.assertTrue(any("P136%3DQ186424" in c for c in self.net.calls))

    def test_bez_odpovedi(self):
        self.assertTrue(self.rec()["books"])

    def test_obdobi(self):
        r = self.rec(zanry=["detektivka"], obdobi="starsi")
        self.assertTrue(r["books"])
        self.assertTrue(all(b["year"] < 2000 for b in r["books"]))

    def test_vsechny_zanry_maji_wikidata(self):
        self.assertEqual(set(server.GENRE_WD), set(server.GENRES))


class TestOdolnost(Base):
    net_args = {"wikidata": False}

    def test_vse_nefunguje_bez_padu(self):
        r = self.rec(autor="Jo Nesbø", autor_vybran=True, autor_rezim="jeho")
        self.assertEqual(r["books"], [])
        self.assertTrue(r["notes"])

    def test_chyba_api_se_necachuje(self):
        server.fetch_json = self._orig
        calls = []

        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"error": {"info": "too many requests"}}'

        real = urllib.request.urlopen
        urllib.request.urlopen = lambda *a, **k: (calls.append(1), Resp())[1]
        try:
            for _ in range(2):
                with self.assertRaises(server.SourceError):
                    server.fetch_json("https://www.wikidata.org/w/api.php?x=1")
        finally:
            urllib.request.urlopen = real
        self.assertEqual(len(calls), 2)


class TestHttp(Base):
    def test_endpointy(self):
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        srv.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            self.assertEqual(urllib.request.urlopen(base + "/").status, 200)
            self.assertIn("javascript", urllib.request.urlopen(base + "/app.js").headers["Content-Type"])
            a = json.load(urllib.request.urlopen(base + "/api/autori?q=nesbo"))
            self.assertEqual(a["authors"][0]["name"], "Jo Nesbø")
            req = urllib.request.Request(base + "/api/doporuc", headers={"Content-Type": "application/json"},
                                         data=json.dumps({"autor": "Jo Nesbø", "autor_vybran": True, "autor_qid": "Q202693",
                                                          "autor_rezim": "jeho"}).encode())
            self.assertGreaterEqual(len(json.load(urllib.request.urlopen(req))["books"]), 25)
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(base + "/../server.py")
        finally:
            srv.shutdown()


def ed(w, title, year, isbn, work=None):
    r = {"w": w, "a": "Q155855", "type": "Q3331189", "cs": title, "orig": title, "orig_lang": "cs",
         "d": f"{year}-01-01T00:00:00Z", "isbn": isbn, "wp": "0"}
    if work:
        r["work"] = work
    return r


class TestRokPrvnihoVydani(unittest.TestCase):
    """Bílá nemoc (skutečná data Wikidat): hra má jen premiéru 1937, vydání jsou z let 2018–2022."""
    PLAY = [{"w": "Q3562484", "a": "Q155855", "type": t, "cs": "Bílá nemoc", "orig": "Bílá nemoc", "orig_lang": "cs",
             "perf": "1937-01-29T00:00:00Z", "wp": "1", "img": "http://commons.wikimedia.org/wiki/Special:FilePath/B%C3%ADl%C3%A1%20nemoc.jpg"}
            for t in ("Q7725634", "Q2416176")]
    EDS = [ed("Q122012014", "Bílá nemoc", 2018, "978-80-7546-146-9"),
           ed("Q122050587", "Bílá nemoc", 2019, "978-80-7483-113-3"),
           ed("Q122129630", "Bílá nemoc: drama o třech aktech ve čtrnácti obrazech", 2022, "978-80-277-1370-7")]

    def test_premiera_je_prvni_vydani(self):
        works = server.wd_group_works(self.PLAY + self.EDS, "cs")
        self.assertEqual(len(works), 1)
        self.assertEqual((works[0]["year"], works[0]["first_pub"]), (1937, True))
        b = server.wd_works_to_books(works, "cs", {"Q155855": "Karel Čapek"})[0]
        self.assertIn("poprvé vydáno 1937", server.format_wd(b)["reasons"])
        self.assertTrue(any("commons.wikimedia.org" in c for c in b["covers"]))
        self.assertGreaterEqual(len([c for c in b["covers"] if "/isbn/" in c]), 3)

    def test_vydani_dila_ma_prednost_pred_vznikem(self):
        rows = [{"w": "Q1", "a": "Q155855", "type": "Q7725634", "cs": "Krakatit", "wp": "1",
                 "d": "1924-01-01T00:00:00Z", "inc": "1922-01-01T00:00:00Z"}, ed("Q2", "Krakatit", 2015, "978-1")]
        w = server.wd_group_works(rows, "cs")[0]
        self.assertEqual((w["year"], w["first_pub"]), (1924, True))

    def test_bez_data_dila_nejstarsi_vydani(self):
        w = server.wd_group_works(self.EDS, "cs")[0]
        self.assertEqual((w["year"], w["first_pub"]), (2018, False))
        b = server.wd_works_to_books([w], "cs", {"Q155855": "Karel Čapek"})[0]
        self.assertIn("nejstarší známé vydání 2018", server.format_wd(b)["reasons"])

    def test_reedice_neni_novinka(self):
        w = server.wd_group_works(self.EDS, "cs")[0]  # jen vydání 2018+, první vydání neznámé
        b = server.wd_works_to_books([w], "cs", {"Q155855": "Karel Čapek"})[0]
        self.assertFalse(server.book_era_ok(dict(b, year=server.date.today().year), "novinka", server.date.today().year))
        self.assertTrue(server.book_era_ok(b, "jedno", server.date.today().year))

    def test_originalni_nazev_anglicky(self):
        rows = [{"w": "Q9", "a": "Q1", "type": "Q7725634", "cs": "Němý svědek", "wp": "1", "d": "1937-01-01T00:00:00Z",
                 "orig": o, "orig_lang": l} for o, l in (("Dumb Witness", "en"), ("Poirot Perde uma Cliente", "pt"))]
        for rr in (rows, rows[::-1]):
            self.assertEqual(server.wd_group_works(rr, "cs")[0]["orig"], "Dumb Witness")

    def test_kazdy_autor_zvlast(self):
        calls = []
        orig = server.fetch_json
        server.fetch_json = lambda url, **k: calls.append(url) or {"results": {"bindings": []}}
        try:
            server.wd_rows(["Q1", "Q2", "Q3"])
        finally:
            server.fetch_json = orig
        self.assertEqual(len(calls), 3)


class TestGoogleDoplneni(unittest.TestCase):
    def setUp(self):
        self._f, self._k = server.fetch_json, server.GOOGLE_KEY
        server.GOOGLE_KEY = "testovaci-klic"

    def tearDown(self):
        server.fetch_json, server.GOOGLE_KEY = self._f, self._k

    def test_obalka_a_popis_rok_zustava(self):
        server.fetch_json = lambda url, **k: {"items": [
            {"id": "x", "volumeInfo": {"title": "Jiná kniha", "imageLinks": {"thumbnail": "http://g/jina.jpg"}}},
            {"id": "y", "volumeInfo": {"title": "Bílá nemoc", "publishedDate": "2022", "description": "Hra o epidemii.",
                                       "imageLinks": {"thumbnail": "http://g/bila.jpg"}}}]}
        b = {"id": "wd:Q1", "title": "Bílá nemoc", "authors": ["Karel Čapek"], "year": 1937, "first_pub": True,
             "covers": ["https://covers.openlibrary.org/b/isbn/1-M.jpg"], "link": "x", "source": "Wikidata"}
        server.google_enrich([b])
        out = server.format_wd(b)
        self.assertEqual(out["year"], 1937)
        self.assertIn("poprvé vydáno 1937", out["reasons"])
        self.assertTrue(out["covers"][0].startswith("https://books.google") or "bila" in out["covers"][0])
        self.assertEqual(out["description"], "Hra o epidemii.")

    def test_bez_klice_nic(self):
        server.GOOGLE_KEY = ""
        server.fetch_json = lambda url, **k: self.fail("bez klíče se Google nevolá")
        server.google_enrich([{"title": "X", "authors": ["Y"]}])


class TestObalka(unittest.TestCase):
    def setUp(self):
        server._cover_cache.clear()
        self._orig = server.fetch_json

    def tearDown(self):
        server.fetch_json = self._orig

    def test_dohleda_obalku_spravneho_autora(self):
        calls = []

        def fake(url, **k):
            calls.append(url)
            return {"docs": [{"cover_i": 1, "author_name": ["Hana Petráková"]}, {"author_name": ["Karel Čapek"]},
                             {"cover_i": 7, "author_name": ["Karel Čapek"]}]}
        server.fetch_json = fake
        self.assertEqual(server.cover_lookup("Bílá nemoc", "Karel Čapek"), "https://covers.openlibrary.org/b/id/7-M.jpg")
        server.cover_lookup("Bílá nemoc", "Karel Čapek")
        self.assertEqual(len(calls), 1)  # podruhé z paměti

    def test_s_klicem_nejdriv_google(self):
        k = server.GOOGLE_KEY
        server.GOOGLE_KEY = "testovaci-klic"
        calls = []

        def fake(url, **kw):
            calls.append(url)
            return {"items": [{"id": "a", "volumeInfo": {"title": "Švábi jinak", "imageLinks": {"thumbnail": "http://g/x.jpg"}}},
                              {"id": "b", "volumeInfo": {"title": "Švábi", "subtitle": "Harry Hole 2",
                                                         "imageLinks": {"thumbnail": "http://g/svabi.jpg"}}}]}
        server.fetch_json = fake
        try:
            self.assertIn("svabi", server.cover_lookup("Švábi", "Jo Nesbø"))
        finally:
            server.GOOGLE_KEY = k
        self.assertEqual(len(calls), 1)
        self.assertIn("googleapis", calls[0])

    def test_google_varianta_jmena_a_delsi_nazev(self):
        k = server.GOOGLE_KEY
        server.GOOGLE_KEY = "testovaci-klic"
        calls = []

        def fake(url, **kw):
            calls.append(url)
            if "Nesb%C3%B8" in url:
                return {"items": []}
            return {"items": [{"id": "h", "volumeInfo": {"title": "Království jinde", "authors": ["Někdo"],
                                                         "imageLinks": {"thumbnail": "http://g/jine.jpg"}}},
                              {"id": "k", "volumeInfo": {"title": "Království (román)", "authors": ["Jo Nesbo"],
                                                         "imageLinks": {"thumbnail": "http://g/kralovstvi.jpg"}}}]}
        server.fetch_json = fake
        try:
            self.assertIn("kralovstvi", server.cover_lookup("Království", "Jo Nesbø"))
        finally:
            server.GOOGLE_KEY = k
        self.assertEqual(len(calls), 2)

    def test_chyba_neni_v_pameti(self):
        def fake(url, **k):
            raise server.SourceError("refused")
        server.fetch_json = fake
        self.assertIsNone(server.cover_lookup("Krakatit", "Karel Čapek"))
        self.assertEqual(server._cover_cache, {})


DBK_HTML = """<div><a href="/autori/jo-nesbo-1234">Jo Nesbø</a></div>
<p><a href="/prehled-knihy/snehulak-misa-555"><img></a> <a href="/prehled-knihy/snehulak-misa-555">Sněhulák Míša</a>
<span>2015, Hana Petráková</span></p>
<p><a href="https://www.databazeknih.cz/knihy/levhart-777">Levhart</a> <span>1964, Victor Stafford Reid</span></p>
<p><a href="/prehled-knihy/snehulak-62049">Sněhulák</a> <span>2008, Jo Nesbø</span></p>
<p><a href="/knihy/levhart-888">Levhart</a> <span>2010, Jo Nesbø</span></p>
<p><a href="/prehled-knihy/harry-hole-zatmeni-4242">Zatmění</a> <span>2022, Jo Nesbø</span></p>
<p><a href="/prehled-knihy/stmivani-zatmeni-4343">Zatmění</a> <span>2007, Stephenie Meyer</span></p>
<p><a href="/knihy/netopyr-harry-hole-1-999">Netopýr (Harry Hole 1)</a> <span>1997, Jo Nesbø</span></p>"""


class TestDatabazeKnih(unittest.TestCase):
    def setUp(self):
        server._dbk_cache.clear()
        self.calls = []
        self._orig = server.dbk_fetch

    def tearDown(self):
        server.dbk_fetch = self._orig

    def fake(self, final=None, html=DBK_HTML, fail=False):
        def f(url):
            self.calls.append(url)
            if fail:
                raise OSError("refused")
            return final or url, html
        server.dbk_fetch = f

    def test_jen_kniha_spravneho_autora(self):
        B = "https://www.databazeknih.cz"
        self.assertEqual(server.dbk_pick(DBK_HTML, "Sněhulák", "Nesbø"), B + "/prehled-knihy/snehulak-62049")
        self.assertEqual(server.dbk_pick(DBK_HTML, "Levhart", "Nesbø"), B + "/knihy/levhart-888")
        self.assertEqual(server.dbk_pick(DBK_HTML, "Levhart", "Nesbo"), B + "/knihy/levhart-888")
        self.assertEqual(server.dbk_pick(DBK_HTML, "Netopýr", "Nesbø"), B + "/knihy/netopyr-harry-hole-1-999")
        self.assertEqual(server.dbk_pick(DBK_HTML, "Zatmění", "Nesbø"), B + "/prehled-knihy/harry-hole-zatmeni-4242")
        self.assertIsNone(server.dbk_pick(DBK_HTML, "Krakatit", "Čapek"))      # autor nikde → hledání
        self.assertIsNone(server.dbk_pick(DBK_HTML, "Žízeň", "Nesbø"))          # název nesedí → hledání
        self.assertIsNone(server.dbk_pick("<a href='/x'>", "Netopýr", "Nesbø"))

    def test_odkaz_z_vysledku(self):
        self.assertEqual(server.dbk_link("Sněhulák: román", ["Jo Nesbø"]), "/api/dbk?t=Sn%C4%9Bhul%C3%A1k&a=Nesb%C3%B8")

    def test_jeden_dotaz_a_pamet(self):
        self.fake()
        u1 = server.dbk_resolve("Sněhulák", "Nesbø")
        u2 = server.dbk_resolve("Sněhulák", "Nesbø")
        self.assertEqual(u1, u2)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0].startswith("https://www.databazeknih.cz/search?q="))

    def test_presmerovani_rovnou_na_knihu(self):
        self.fake(final="https://www.databazeknih.cz/prehled-knihy/krakatit-77", html="<h1>Krakatit</h1> Karel Čapek")
        self.assertEqual(server.dbk_resolve("Krakatit", "Čapek"), "https://www.databazeknih.cz/prehled-knihy/krakatit-77")
        self.fake(final="https://www.databazeknih.cz/prehled-knihy/krakatit-78", html="<h1>Krakatit</h1> Někdo Jiný")
        self.assertIsNone(server.dbk_resolve("Krakatit", "Novák"))

    def test_chyba_nepamatovat(self):
        self.fake(fail=True)
        self.assertIsNone(server.dbk_resolve("Sněhulák", "Nesbø"))
        self.assertEqual(server._dbk_cache, {})

    def test_endpoint_presmeruje(self):
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        srv.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        try:
            self.fake()
            for q, cil in (("t=Sn%C4%9Bhul%C3%A1k&a=Nesb%C3%B8", "https://www.databazeknih.cz/prehled-knihy/snehulak-62049"),
                           ("q=Levhart+Nesb%C3%B8", "https://www.databazeknih.cz/knihy/levhart-888"),
                           ("t=Krakatit&a=%C4%8Capek", "https://www.databazeknih.cz/search?q=Krakatit+%C4%8Capek")):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    opener.open(base + "/api/dbk?" + q)
                self.assertEqual(e.exception.code, 302)
                self.assertEqual(e.exception.headers["Location"], cil)
            info = json.load(urllib.request.urlopen(base + "/api/dbk?t=Levhart&a=Nesb%C3%B8&info=1"))
            self.assertEqual(info["vybrano"], "https://www.databazeknih.cz/knihy/levhart-888")
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
