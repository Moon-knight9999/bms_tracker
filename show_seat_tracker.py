import os, re, json, requests
from datetime import date, datetime
from playwright.sync_api import sync_playwright

# ---------- SETTINGS ----------
THEATRES = [
    {"name": "Prasads Multiplex",
     "url": "https://in.bookmyshow.com/cinemas/HYD/prasads-multiplex-hyderabad/buytickets/PRHN/20261217"},
    {"name": "ALLU Cinemas Kokapet",
     "url": "https://in.bookmyshow.com/cinemas/HYD/allu-cinemas-kokapet/buytickets/ALUC/20261217"},
]
MOVIES = ["Avengers: Doomsday"]   # matched against the movie title on the page
DATES = ["20261217"]               # add more like "20261218" if needed
DISCOVER = True                    # first run True, then False
AVAILABLE_SELECTOR = ""            # fill after discovery, e.g. "a._available"
# ------------------------------

STATE_FILE = "state.json"
TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]

# Finds every showtime box and reads: time, screen, movie title, language/format
FIND_SHOWS = r"""() => {
  const re = /^\d{1,2}:\d{2}\s?(AM|PM)$/i;
  const lines = e => ((e && e.innerText) || '').trim().split('\n').map(s => s.trim()).filter(Boolean);
  const els = [...document.querySelectorAll('body *')].filter(e =>
      re.test((e.innerText || '').trim()) &&
      ![...e.children].some(c => re.test((c.innerText || '').trim())));
  window.__bmsTimes = els;
  return els.map((el, i) => {
    let btn = el;
    while (btn.parentElement && re.test(lines(btn.parentElement)[0] || '') &&
           lines(btn.parentElement).length <= 2) btn = btn.parentElement;
    const screen = lines(btn)[1] || '';
    let row = btn.parentElement;
    while (row && re.test(lines(row)[0] || '')) row = row.parentElement;
    const r = lines(row);
    return {i, time: el.innerText.trim(), screen, movie: r[0] || '', version: r[1] || ''};
  });
}"""

def telegram(msg):
    print(msg)
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT_ID, "text": msg}, timeout=20)
    except Exception as e:
        print("Telegram error:", e)

def safe(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s)[:60]

def url_for(url, d):
    return re.sub(r"\d{8}(?=/?(\?|$))", d, url)

def blocked(page):
    t = page.inner_text("body").lower()
    return "access denied" in t or "verify you are human" in t

def close_popups(page):
    for label in ["Accept", "Select Seats", "Select seats", "Continue", "Proceed"]:
        btn = page.get_by_text(label, exact=True)
        if btn.count():
            try:
                btn.first.click(timeout=3000)
                page.wait_for_timeout(2500)
            except Exception:
                pass

def load_theatre(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(7000)
    if blocked(page):
        raise RuntimeError("Blocked by BookMyShow")

def wanted(show):
    return any(m.lower() in show["movie"].lower() for m in MOVIES)

def discover(page, label):
    groups = page.evaluate(r"""() => {
      const out = {};
      const desc = e => e ? e.tagName.toLowerCase() + '.' + [...e.classList].join('.') : '';
      for (const el of document.querySelectorAll('body *')) {
        if (el.children.length) continue;
        if (!/^\d{1,3}$/.test((el.textContent || '').trim())) continue;
        const k = desc(el) + '   | parent: ' + desc(el.parentElement);
        out[k] = (out[k] || 0) + 1;
      }
      return out;
    }""")
    print(f"\n=== SEAT DISCOVERY ({label}) ===")
    for k, v in sorted(groups.items(), key=lambda x: -x[1])[:15]:
        print(f"{v:5d}  {k}")
    page.screenshot(path=f"debug_seatmap_{safe(label)}.png", full_page=True)

def main():
    state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    today = date.today().strftime("%Y%m%d")
    state = {k: v for k, v in state.items() if k.split("|")[0] >= today}
    first_run = not state
    discovered = False

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 1000}, user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"))

        for th in THEATRES:
            for d in DATES:
                if d < today:
                    continue
                turl = url_for(th["url"], d)
                nice_date = datetime.strptime(d, "%Y%m%d").strftime("%d %b")
                tag = f"{th['name']} {nice_date}"
                try:
                    load_theatre(page, turl)
                    if d not in page.url:
                        print(f"{tag}: bookings not open yet")
                        continue
                    shows = [s for s in page.evaluate(FIND_SHOWS) if wanted(s)]
                    if not shows:
                        print(f"{tag}: no matching showtimes found")
                        page.screenshot(path=f"debug_theatre_{safe(tag)}.png", full_page=True)
                        continue
                    print(f"{tag}: {len(shows)} shows")

                    seen = {}
                    for s in shows:
                        base = f"{d}|{th['name']}|{s['version']}|{s['time']}|{s['screen']}"
                        seen[base] = seen.get(base, 0) + 1
                        key = base if seen[base] == 1 else f"{base}#{seen[base]}"
                        label = (f"{th['name']}\n{s['movie']} – {s['version']}\n"
                                 f"{nice_date}, {s['time']} {('(' + s['screen'] + ')') if s['screen'] else ''}")

                        try:
                            load_theatre(page, turl)
                            page.evaluate(FIND_SHOWS)
                            page.evaluate("(i) => window.__bmsTimes[i].click()", s["i"])
                            page.wait_for_timeout(5000)
                            close_popups(page)
                            page.wait_for_timeout(3000)
                            show_url = page.url

                            if DISCOVER or not AVAILABLE_SELECTOR:
                                if not discovered:
                                    discover(page, label)
                                    discovered = True
                                print(f"  found: {label.replace(chr(10), ' | ')}")
                                continue

                            count = page.locator(AVAILABLE_SELECTOR).count()
                            prev = state.get(key)
                            print(f"  {label.replace(chr(10), ' | ')}: {count} available")

                            if prev is None:
                                if not first_run:
                                    telegram(f"🆕 New show added!\n{label}\nAvailable: {count}\n{show_url}")
                            elif count > prev:
                                telegram(f"🎟️ Seats released!\n{label}\n{prev} → {count} available\n{show_url}")
                            elif count == 0 and prev > 0:
                                telegram(f"❌ Sold out:\n{label}")
                            state[key] = count
                        except Exception as e:
                            print(f"  {label.replace(chr(10), ' | ')}: error - {e}")
                            page.screenshot(path=f"debug_show_{safe(label)}.png", full_page=True)
                except Exception as e:
                    print(f"{tag}: error - {e}")

        browser.close()

    if first_run and state and not DISCOVER:
        telegram(f"👀 Tracking started: {len(state)} Avengers: Doomsday shows on 17 Dec.")
    json.dump(state, open(STATE_FILE, "w"), indent=1)

if __name__ == "__main__":
    main()
