# Co si přečíst? – doporučovač knih

Webová stránka, která se zeptá na 7 otázek (žánr, nálada, délka, stáří knihy, jazyk, téma,
oblíbený autor – s našeptávačem, buď jeho knihy, nebo podobný styl)
a doporučí 3 knihy. Data bere z **Google Books API** (dobré pokrytí českých knih),
a když Google nefunguje, z **Open Library**. U každé knihy je odkaz „Otevřít na Databázi knih“.

Potřebuje jen **Python 3.9+**, žádné další balíčky. Na Raspberry Pi OS už je.

## Soubory
- `server.py` – server (stránka + `/api/doporuc`), drží si 24h cache dotazů
- `static/` – stránka (HTML, CSS, JS)
- `kniha.service` – systemd služba, aby běžel sám po startu
- `nginx-kniha.conf` – nginx pro doménu kniha.mojelan.cz

## 1. Rychlé vyzkoušení
```bash
scp -r kniha pi@<IP-raspberry>:/home/pi/
ssh pi@<IP-raspberry>
cd ~/kniha
KNIHA_HOST=0.0.0.0 python3 server.py
```
Pak otevři `http://<IP-raspberry>:8080` v prohlížeči. Ukončení: Ctrl+C.

## 2. Trvalý provoz (systemd)
Pokud máš jiného uživatele než `pi`, uprav `User=` a cesty v `kniha.service`.
```bash
sudo cp ~/kniha/kniha.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now kniha
systemctl status kniha        # kontrola
journalctl -u kniha -f        # logy
```

## 3. Doména kniha.mojelan.cz (nginx)
```bash
sudo apt install nginx
sudo cp ~/kniha/nginx-kniha.conf /etc/nginx/sites-available/kniha
sudo ln -s /etc/nginx/sites-available/kniha /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```
Doména musí mířit na Raspberry (DNS / router). HTTPS: `sudo apt install certbot python3-certbot-nginx && sudo certbot --nginx -d kniha.mojelan.cz`.
Pokud už na Pi máš jiný reverzní proxy (Caddy, Apache…), stačí přesměrovat doménu na `127.0.0.1:8080`.

## 4. Klíč Google Books API (nutný, zdarma)
Bez klíče Google Books neodpovídá vůbec (sdílený limit pro dotazy bez klíče je 0), takže by chyběly
české názvy i popisy a stránka by brala jen originální názvy z Open Library. S klíčem je limit 1 000 dotazů denně zdarma
(a server si výsledky pamatuje 24 hodin, takže to bohatě stačí).
1. https://console.cloud.google.com → nový projekt
2. „APIs & Services → Library“ → zapni **Books API**
3. „Credentials → Create credentials → API key“
4. Do `kniha.service` odkomentuj řádek `GOOGLE_BOOKS_API_KEY=...`, vlož klíč a
   `sudo systemctl daemon-reload && sudo systemctl restart kniha`

## Testy
`python3 -m unittest discover -s tests -v` (bez internetu, s uloženými daty z Wikidat).

## Když něco nefunguje
Otevři `http://kniha.mojelan.cz/api/diagnostika` – ukáže, jestli se server dostane na Open Library,
Wikidata a Google Books, a jestli je nastavený klíč a kontakt.

## Nastavení (proměnné prostředí)
| Proměnná | Výchozí | Význam |
|---|---|---|
| `KNIHA_HOST` | `127.0.0.1` | adresa, na které server poslouchá (`0.0.0.0` = celá síť) |
| `KNIHA_PORT` | `8080` | port |
| `GOOGLE_BOOKS_API_KEY` | – | klíč Google Books API |
| `KNIHA_KONTAKT` | – | **nutné**: e‑mail nebo web do hlavičky User-Agent; Wikidata bez něj dotazy odmítají (HTTP 429) |

## Poznámky k doporučování
- **Období** je tvrdý filtr: knihy mimo zvolené roky ani knihy bez roku se nenabídnou.
  Google Books ale uvádí rok konkrétního vydání, takže nové vydání staré klasiky může projít jako „novinka“.
- **Našeptávač autorů** hledá v Open Library a Google Books a nevadí mu chybějící diakritika
  („nesbo“ najde Jo Nesbø). I bez výběru ze seznamu se ručně napsané jméno zkusí dohledat.
- **Podobný styl autora**: server si stáhne knihy autora, vezme jejich kategorie a typická slova z popisů
  a hledá jiné knihy s podobnými tématy. Je to přibližné – „styl“ v pravém smyslu z databáze nevyčteme.

## Odkaz na Databázi knih
Databázi knih server nikdy nestahuje, takže ID knihy zná jen z Wikidat (vlastnost P10386).
Když tam je, vede „Otevřít na Databázi knih“ přímo na stránku knihy, jinak na vyhledávání
v Databázi knih podle českého názvu a autora.

## Odkud jsou české názvy
- **Knihy od autora**: z Wikidat (otevřená data, CC0) – díla, jejich české názvy, originální názvy,
  roky a česká vydání (ISBN). Díla, která česky nevyšla, se při volbě češtiny skryjí.
- **Doporučení**: Google Books (s klíčem), záloha Open Library jen s českými vydáními.

## Odkaz na Databázi knih
databazeknih.cz nemá veřejné API a její podmínky automatické dotazy nepovolují. Na přání
provozovatele tohoto webu (riziko nese on) vede odkaz „Otevřít na Databázi knih“ přes `/api/dbk`:
teprve po kliknutí se server jednou zeptá jejich vyhledávání (nejvýš 1 dotaz za sekundu),
vezme odkaz na první odpovídající knihu a přesměruje na ni. Výsledek si pamatuje, nic se
nepřednačítá ani hromadně nestahuje. Když se kniha nenajde nebo dotaz selže, otevře se
obyčejné vyhledávání. Při velkém provozu může Databáze knih adresu serveru zablokovat –
pak odkaz jen spadne zpět na vyhledávání.
