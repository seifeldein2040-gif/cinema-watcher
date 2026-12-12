import requests, json, time, os, re, sys
from urllib.parse import urljoin
from bs4 import BeautifulSoup

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
INTERVAL = 300  # بالثواني، للوضع loop
HEADLESS = os.getenv("HEADLESS", "1") != "0"
STATE_FILE = os.getenv("STATE_FILE", "state.json")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
HEADERS = {"User-Agent": UA}

WATCHERS = [
    {
        "name": "Mava",
        "type": "shopify",
        "base": "https://mavabrand.com",
    },
    {
        "name": "VOX",
        "type": "cinema",
        "urls": [
            "https://egy.voxcinemas.com/movies/whatson",
            "https://egy.voxcinemas.com/movies/comingsoon",
        ],
        "movie_regex": r"/movies/(?!whatson|comingsoon|summary)[^/?#]+$",
        "book_regex": r"#showtimes$",
        "impersonate": True,
    },
    {
        "name": "Premiere",
        "type": "cinema",
        "urls": [
            "https://www.premiere-cinemas.com/en",
            "https://www.premiere-cinemas.com/en/now-showing",
            "https://www.premiere-cinemas.com/en/coming-soon",
        ],
        "movie_regex": r"/(coming-soon-)?movie-details/",
        "book_regex": r"^(?!.*coming-soon).*/movie-details/",
        "render": True,
    },
    {
        "name": "Scene",
        "type": "cinema",
        "urls": [
            "https://scenecinemas.com/english/cfc",
            "https://scenecinemas.com/english/d5",
        ],
        "movie_regex": r"/movie-details/[^/?#]+\.html$",
        "always_bookable": True,
        "branch_regex": r"/english/([^/]+)/",
        "render": True,
    },
]

# اختياري: SITES=VOX,Scene يخلّي البوت يتابع المواقع دي بس
_sites = [s.strip().lower() for s in os.getenv("SITES", "").split(",") if s.strip()]
if _sites:
    WATCHERS = [w for w in WATCHERS if w["name"].lower() in _sites]

GENERIC_TEXT = {
    "", "view movie", "book", "book now", "book tickets", "get ticket", "get tickets",
    "buy ticket", "buy tickets", "details", "more info", "read more", "trailer",
    "watch trailer", "play trailer", "watch now", "احجز", "تفاصيل",
}
NOISE_RE = re.compile(r"^(\d+\s*(min|mins|m|minutes)?|[0-9:./\-+ ]+|pg|g|r|\d{1,2}\+|18tc|18\+|16\+|12\+)$", re.I)

# ---------------- المتصفح المخفي ----------------
_pw = None
_browser = None


def get_browser():
    global _pw, _browser
    if _browser is None:
        from playwright.sync_api import sync_playwright
        _pw = sync_playwright().start()
        args = ["--disable-http2", "--disable-blink-features=AutomationControlled"]
        try:
            _browser = _pw.chromium.launch(
                channel="chrome", headless=HEADLESS, args=args,
                ignore_default_args=["--enable-automation"],
            )
        except Exception:
            _browser = _pw.chromium.launch(headless=HEADLESS, args=args)
    return _browser


def close_browser():
    global _pw, _browser
    try:
        if _browser:
            _browser.close()
        if _pw:
            _pw.stop()
    except Exception:
        pass
    _browser = None
    _pw = None


def browser_page(url, as_text=False):
    page = get_browser().new_page(user_agent=UA, locale="en-US")
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(3000)
        return page.inner_text("body") if as_text else page.content()
    finally:
        page.close()


# ---------------- الشبكة ----------------
def http_get(url, tries=2, timeout=25):
    last = None
    for _ in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            return r
        except requests.HTTPError as e:
            last = e
            if e.response is not None and e.response.status_code < 500:
                break
            time.sleep(2)
        except Exception as e:
            last = e
            time.sleep(2)
    raise last


def cffi_get(url, tries=3):
    """طلب بتقليد Chrome الحقيقي (بيعدّي حماية كتير من المتصفحات الآلية)."""
    from curl_cffi import requests as creq
    last = None
    for _ in range(tries):
        try:
            r = creq.get(url, impersonate="chrome", timeout=40)
            r.raise_for_status()
            return r.text
        except Exception as e:
            last = e
            time.sleep(3)
    raise last


def fetch_html(url, render, impersonate=False):
    if impersonate:
        try:
            return cffi_get(url)
        except Exception as e:
            print(f"   (curl_cffi فشل: {e}) بجرب بالمتصفح...")
        return browser_page(url)
    if render:
        return browser_page(url)
    try:
        return http_get(url).text
    except Exception as e:
        print(f"   (الطلب العادي فشل: {e}) بجرب بالمتصفح...")
        return browser_page(url)


def fetch_json(url):
    errors = []
    try:
        return json.loads(cffi_get(url, tries=2))
    except Exception as e:
        errors.append(f"curl_cffi: {str(e)[:120]}")
    try:
        return http_get(url).json()
    except Exception as e:
        errors.append(f"requests: {str(e)[:120]}")
    txt = ""
    try:
        txt = browser_page(url, as_text=True)
        return json.loads(txt)
    except Exception as e:
        errors.append(f"browser: {str(e)[:120]} | بداية الصفحة: {txt[:150]!r}")
    raise RuntimeError(" || ".join(errors))


# ---------------- تليجرام والحالة ----------------
def send(msg):
    for _ in range(3):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                data={"chat_id": CHAT_ID, "text": msg, "disable_web_page_preview": "true"},
                timeout=20,
            )
            if r.status_code == 429:
                wait = r.json().get("parameters", {}).get("retry_after", 5)
                time.sleep(wait + 1)
                continue
            if not r.ok:
                print("Telegram error:", r.status_code, r.text[:200])
            return
        except Exception as e:
            print("Telegram error:", e)
            time.sleep(2)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


# ---------------- الاستخراج ----------------
def slug_title(base):
    parts = [p for p in base.split("/") if p]
    seg = parts[-1]
    if re.fullmatch(r"[\d.]+", seg) and len(parts) > 1:
        seg = parts[-2]
    seg = re.sub(r"\.html$", "", seg)
    return seg.replace("-", " ").title()


def clean_title(t):
    t = re.sub(r"^Movie poster for\s*", "", t.strip(), flags=re.I)
    t = re.sub(r"\s*[-–]?\s*(artwork|poster|image|photo)\s*$", "", t, flags=re.I)
    return t.strip()


def good(t):
    return bool(t) and t.lower().strip() not in GENERIC_TEXT and not NOISE_RE.match(t.strip()) and len(t.strip()) >= 3


def title_from_node(node):
    img = node.find("img", alt=True)
    if img:
        t = clean_title(img["alt"])
        if good(t):
            return t
    h = node.find(["h1", "h2", "h3", "h4", "h5", "h6"])
    if h:
        t = h.get_text(" ", strip=True)
        if good(t):
            return t
    for seg in node.get_text("\n", strip=True).split("\n"):
        if good(seg):
            return seg.strip()
    return None


def guess_title(a, movie_re):
    t = clean_title(a.get("title") or "")
    if good(t):
        return t
    t = title_from_node(a)
    if t:
        return t
    node = a.parent
    for _ in range(4):
        if node is None or node.name in ("body", "html"):
            break
        links = {
            urljoin("http://x/", x["href"]).split("#")[0].split("?")[0]
            for x in node.find_all("a", href=True)
            if re.search(movie_re, x["href"])
        }
        if len(links) > 1:
            break
        t = title_from_node(node)
        if t:
            return t
        node = node.parent
    return None


def page_title(url, w):
    """لو العنوان مش واضح، نفتح صفحة الفيلم نفسها ونقرأ اسمه."""
    try:
        soup = BeautifulSoup(fetch_html(url, w.get("render"), w.get("impersonate")), "html.parser")
    except Exception:
        return None
    h1 = soup.find("h1")
    if h1 and good(h1.get_text(" ", strip=True)):
        return h1.get_text(" ", strip=True)
    og = soup.find("meta", attrs={"property": "og:title"})
    if og and og.get("content") and good(og["content"]):
        return re.split(r"\s[|\-–]\s", og["content"])[0].strip()
    if soup.title and soup.title.string:
        t = re.split(r"\s[|\-–]\s", soup.title.string)[0].strip()
        if good(t):
            return t
    return None


def scrape_cinema(w):
    movies = {}
    for url in w["urls"]:
        try:
            html = fetch_html(url, w.get("render"), w.get("impersonate"))
        except Exception as e:
            print(f"   فشل تحميل {url}: {e}")
            continue
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = urljoin(url, a["href"])
            base = href.split("#")[0].split("?")[0]
            if not re.search(w["movie_regex"], base):
                continue
            m = movies.setdefault(base, {
                "title": None,
                "url": base,
                "bookable": bool(w.get("always_bookable")),
            })
            if w.get("book_regex") and re.search(w["book_regex"], href):
                m["bookable"] = True
            if not m["title"]:
                m["title"] = guess_title(a, w["movie_regex"])
    for base, m in movies.items():
        if not m["title"]:
            m["title"] = page_title(base, w) or slug_title(base)
        if w.get("branch_regex"):
            br = re.search(w["branch_regex"], base)
            if br:
                m["title"] += f" ({br.group(1).upper()})"
    return movies


def scrape_shopify(w):
    items, page = {}, 1
    while True:
        data = fetch_json(f"{w['base']}/products.json?limit=250&page={page}")
        products = data.get("products", [])
        if not products:
            break
        for p in products:
            items[p["handle"]] = {
                "title": p["title"],
                "url": f"{w['base']}/products/{p['handle']}",
                "available": any(v.get("available") for v in p.get("variants", [])),
            }
        page += 1
        if page > 20:
            break
    return items


def scrape(w):
    return scrape_shopify(w) if w["type"] == "shopify" else scrape_cinema(w)


# ---------------- المقارنة والإشعارات ----------------
def check(w, state):
    name = w["name"]
    try:
        items = scrape(w)
    except Exception as e:
        print(f"[{name}] فشل: {e}")
        return
    if not items:
        print(f"[{name}] مفيش عناصر")
        return

    first_run = name not in state
    old = state.get(name, {})

    for key, it in items.items():
        prev = old.get(key)
        if not first_run:
            if w["type"] == "shopify":
                if prev is None:
                    send(f"🆕 منتج جديد في {name}:\n{it['title']}\n{it['url']}")
                elif prev["available"] and not it["available"]:
                    send(f"❌ سولد أوت في {name}:\n{it['title']}\n{it['url']}")
                elif not prev["available"] and it["available"]:
                    send(f"✅ رجع متاح في {name}:\n{it['title']}\n{it['url']}")
            else:
                if prev is None:
                    send(f"🎬 فيلم جديد في {name}:\n{it['title']}\n{it['url']}")
                    if it["bookable"]:
                        send(f"🎟️ الحجز مفتوح في {name}:\n{it['title']}\n{it['url']}")
                elif not prev["bookable"] and it["bookable"]:
                    send(f"🎟️ الحجز فتح في {name}:\n{it['title']}\n{it['url']}")
        old[key] = it

    state[name] = old
    if first_run:
        print(f"[{name}] تم تسجيل {len(items)} عنصر كبداية (من غير إشعارات)")
        send(f"✅ بدأت متابعة {name} ({len(items)} عنصر)")
    else:
        print(f"[{name}] {time.strftime('%H:%M:%S')} تمام: {len(items)} عنصر")


# ---------------- التيست: ابعت كل الموجود ----------------
def fmt_item(w, it):
    if w["type"] == "shopify":
        head = f"✅ {it['title']}" if it["available"] else f"❌ {it['title']} (سولد أوت)"
    else:
        head = f"🎟️ {it['title']}" if it["bookable"] else f"⏳ {it['title']} (قريبًا)"
    return f"{head}\n{it['url']}"


def send_list(header, entries, limit=3800):
    chunk = header
    for e in entries:
        if len(chunk) + len(e) + 2 > limit:
            send(chunk)
            time.sleep(1.1)
            chunk = header + " (تابع)"
        chunk += "\n\n" + e
    send(chunk)
    time.sleep(1.1)


def dump(state):
    send("🧪 تيست: هبعتلك كل اللي موجود دلوقتي على المواقع، وبعدها هتوصلك التحديثات بس.")
    time.sleep(1.1)
    for w in WATCHERS:
        name = w["name"]
        try:
            items = scrape(w)
        except Exception as e:
            send(f"⚠️ {name}: فشل التحميل ({str(e)[:150]})")
            continue
        if not items:
            send(f"⚠️ {name}: مفيش عناصر (الموقع ممكن يكون بيحجب السيرفر)")
            continue
        entries = [fmt_item(w, it) for it in items.values()]
        send_list(f"📋 {name} — {len(items)} عنصر", entries)
        state[name] = items
        save_state(state)
    send("✅ خلص التيست. من دلوقتي هتوصلك التحديثات بس.")


def run_once(state):
    for w in WATCHERS:
        check(w, state)
        save_state(state)
        time.sleep(2)


def main(loop=False, dump_mode=False):
    if not BOT_TOKEN or not CHAT_ID:
        print("BOT_TOKEN أو CHAT_ID مش متحطين")
        sys.exit(1)
    state = load_state()
    if dump_mode:
        try:
            dump(state)
        finally:
            close_browser()
        return
    while True:
        try:
            run_once(state)
        finally:
            close_browser()
        if not loop:
            break
        print(f"استنى {INTERVAL} ثانية...")
        time.sleep(INTERVAL)


def debug():
    for w in WATCHERS:
        print(f"\n===== {w['name']} =====")
        try:
            items = scrape(w)
        except Exception as e:
            print("فشل:", e)
            continue
        print(f"لقيت {len(items)} عنصر")
        for k, v in list(items.items())[:40]:
            if w["type"] == "shopify":
                print(" -", v["title"], "| متاح:", v["available"])
            else:
                print(" -", v["title"], "| حجز:", v["bookable"], "|", v["url"])


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    dump_env = os.getenv("DUMP", "").lower() == "true"
    try:
        if arg == "debug":
            debug()
        elif arg == "loop":
            main(loop=True)
        else:
            main(dump_mode=(arg == "dump" or dump_env))
    finally:
        close_browser()
