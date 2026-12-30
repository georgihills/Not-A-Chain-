"""London-wide strict Companies House ownership check, run in resumable batches.

A venue is marked "checked" only when ALL of these hold:
  - an active company's name matches the venue name
  - the company's registered postcode area (e.g. NW6) matches the venue's
  - the company is registered as a food business (SIC code)
  - every current owner (person with significant control) is an individual
Venues whose matched company has a corporate owner are recorded as "corporate" (not shown as checked).
Everything else is "nomatch". Results are cached in ch_results.json so each run continues where the last stopped.
The app reads ch.json (checked venues only). Owner names are not published in the app.

Env: CH_API_KEY. Optional: MAX_MINUTES (default 300).
"""
import base64, json, math, os, re, subprocess, sys, time, urllib.parse, urllib.request

FOOD_SIC = {"56101", "56102", "56103", "56210", "56290", "56301", "56302", "10710"}
KEY = os.environ.get("CH_API_KEY") or sys.exit("CH_API_KEY not set")
AUTH = "Basic " + base64.b64encode((KEY + ":").encode()).decode()
API = "https://api.company-information.service.gov.uk"
DEADLINE = time.time() + 60 * float(os.environ.get("MAX_MINUTES", "300"))
RECHECK_DAYS = 180


def get(path, **params):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for _ in range(5):
        try:
            req = urllib.request.Request(url, headers={"Authorization": AUTH})
            with urllib.request.urlopen(req, timeout=30) as r:
                time.sleep(0.52)  # ~575 requests per 5 minutes, under the 600 limit
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                time.sleep(0.52); return None
            if e.code == 401:
                sys.exit("Companies House rejected the API key (401)")
            time.sleep(60 if e.code == 429 else 5)
        except Exception:
            time.sleep(5)
    return None


def norm(n):
    n = n.lower()
    n = re.sub(r"\s*[-–(|@].*$", "", n)
    n = re.sub(r"^the\s+", "", n)
    n = re.sub(r"\b(ltd|limited|llp|plc|uk|london|ldn|restaurant|cafe|café|coffee|kitchen|bar|co|company|and|&)\b", " ", n)
    return re.sub(r"[^a-z0-9]", "", n)


def outward(pc):
    return re.sub(r"\s+", " ", (pc or "").upper().strip()).split(" ")[0]


VERSION = 2  # v2: postcodes and registered names from the Food Hygiene Rating data


def check(v):
    r = check_name(v, v["n"])
    if r["r"] == "nomatch" and v.get("f"):
        r = check_name(v, v["f"])  # registered business name from the food hygiene register
        if r["r"] != "nomatch":
            r["via"] = "fhrs"
    return r


def check_name(v, query):
    vn, vout = norm(query), outward(v.get("p"))
    if len(vn) < 3 or not vout:
        return {"r": "nomatch"}
    res = get("/search/companies", q=query, items_per_page=20) or {}
    for c in res.get("items", []):
        if c.get("company_status") != "active":
            continue
        cn = norm(c.get("title", ""))
        if not cn or not (cn == vn or (len(vn) >= 5 and (cn.startswith(vn) or vn.startswith(cn)))):
            continue
        if outward((c.get("address") or {}).get("postal_code")) != vout:
            continue
        prof = get(f"/company/{c['company_number']}") or {}
        if not set(prof.get("sic_codes", [])) & FOOD_SIC:
            continue
        psc = get(f"/company/{c['company_number']}/persons-with-significant-control", items_per_page=50) or {}
        active = [p for p in psc.get("items", []) if not p.get("ceased_on")]
        if not active:
            continue
        corporate = [p for p in active if "individual" not in p.get("kind", "")]
        return {"r": "corporate" if corporate else "checked", "co": c.get("title"), "no": c["company_number"],
                "owners": len(active), "since": prof.get("date_of_creation")}
    return {"r": "nomatch"}


places = json.load(open("data.json"))["places"]
# All non-brand venues with a postcode. Sites no longer exclude a place (the app has a "3 or fewer sites" filter);
# small places come first so they keep their head start.
todo = [p for p in places if not p.get("b") and p.get("p")]
try:
    cache = json.load(open("ch_results.json"))
except FileNotFoundError:
    cache = {}
today = time.strftime("%Y-%m-%d")
cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - RECHECK_DAYS * 86400))
pending = [p for p in todo if p["i"] not in cache or cache[p["i"]].get("d", "") < cutoff
           or (cache[p["i"]]["r"] == "nomatch" and cache[p["i"]].get("v", 1) < VERSION and p.get("f"))]
# Central London first (Tottenham Court Road), working outwards.
C = (51.5163, -0.1310)
pending.sort(key=lambda p: (p["y"] - C[0]) ** 2 + ((p["x"] - C[1]) * math.cos(math.radians(51.5))) ** 2)


def save_and_publish(msg):
    json.dump(cache, open("ch_results.json", "w"), separators=(",", ":"))
    checked = {k: {"co": r["co"], "no": r["no"], "since": r.get("since")} for k, r in cache.items() if r["r"] == "checked"}
    json.dump({"updated": today, "venues": checked}, open("ch.json", "w"), separators=(",", ":"), ensure_ascii=False)
    if os.environ.get("GITHUB_ACTIONS"):
        subprocess.run("git add ch_results.json ch.json && (git diff --cached --quiet || git commit -qm '%s') && git pull -q --rebase && git push -q" % msg, shell=True)
    return len(checked)
print(f"{len(todo)} eligible venues, {len(pending)} still to check")

done = 0
for v in pending:
    if time.time() > DEADLINE:
        break
    r = check(v)
    r["d"] = today
    r["v"] = VERSION
    cache[v["i"]] = r
    done += 1
    if done % 300 == 0:
        print(f"{done} checked this run; {save_and_publish('Ownership check progress')} ownership-checked so far")

n_checked = save_and_publish("Ownership check batch")
checked = range(n_checked)
left = sum(1 for p in todo if p["i"] not in cache)
print(f"Checked {done} this run. Total cached {len(cache)}, ownership-checked {len(checked)}, still unchecked {left}")
