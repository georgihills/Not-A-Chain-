"""Ownership pilot: match venues near a point to Companies House companies and classify ownership.

Groups:
  likely_independent - matched company, all owners (PSCs) are individuals, 3 or fewer sites
  flagged            - matched company has a corporate/legal-entity owner, or more than 3 sites
  unmatched          - no confident company match (sole traders, partnerships, odd trading names)

Needs env CH_API_KEY (Companies House REST API key). Writes pilot/results.json and pilot/summary.md.
"""
import base64, json, math, os, re, sys, time, urllib.parse, urllib.request

CENTRE = (51.5413, -0.1975)   # Kilburn, NW6 7HY
RADIUS_M = 2000
FOOD_SIC = {"56101", "56102", "56103", "56210", "56290", "56301", "56302", "10710"}  # restaurants, cafés, takeaways, bars, bakeries
KEY = os.environ.get("CH_API_KEY") or sys.exit("CH_API_KEY not set")
AUTH = "Basic " + base64.b64encode((KEY + ":").encode()).decode()
API = "https://api.company-information.service.gov.uk"


def get(path, **params):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"Authorization": AUTH})
            with urllib.request.urlopen(req, timeout=30) as r:
                time.sleep(0.55)  # stay under 600 requests / 5 minutes
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429:
                time.sleep(60); continue
            if e.code == 401:
                sys.exit("Companies House rejected the API key (401)")
            time.sleep(5)
        except Exception:
            time.sleep(5)
    return None


def norm(n):
    n = n.lower()
    n = re.sub(r"\s*[-–(|@].*$", "", n)
    n = re.sub(r"^the\s+", "", n)
    n = re.sub(r"\b(ltd|limited|llp|plc|uk|london|restaurant|cafe|café|coffee|kitchen|bar|co)\b", " ", n)
    return re.sub(r"[^a-z0-9]", "", n)


def dist(a, b):
    r = math.pi / 180
    x = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(x))


def outward(pc):
    return (pc or "").upper().split(" ")[0]


def match(venue):
    """Return (company, reason) for the best confident match, or (None, reason)."""
    vn = norm(venue["n"])
    if len(vn) < 3:
        return None, "name too short to match"
    res = get("/search/companies", q=venue["n"], items_per_page=20) or {}
    best = None
    for c in res.get("items", []):
        if c.get("company_status") != "active":
            continue
        cn = norm(c.get("title", ""))
        if not cn or not (cn == vn or (len(vn) >= 5 and (cn.startswith(vn) or vn.startswith(cn)))):
            continue
        prof = get(f"/company/{c['company_number']}") or {}
        sic = set(prof.get("sic_codes", []))
        reg_pc = (prof.get("registered_office_address") or {}).get("postal_code", "")
        food = bool(sic & FOOD_SIC)
        same_area = venue.get("p") and outward(reg_pc) == outward(venue["p"])
        score = (2 if cn == vn else 1) + (2 if food else 0) + (1 if same_area else 0)
        if food and (best is None or score > best[0]):
            best = (score, c, prof, food, same_area)
    if not best:
        return None, "no active food-business company with a matching name"
    return best, "matched"


def owners(number):
    data = get(f"/company/{number}/persons-with-significant-control", items_per_page=50) or {}
    people, corporate = [], []
    for it in data.get("items", []):
        if it.get("ceased_on"):
            continue
        kind = it.get("kind", "")
        name = it.get("name", "")
        (people if "individual" in kind else corporate).append(name)
    return people, corporate, data.get("total_results", 0)


places = json.load(open("data.json"))["places"]
near = [p for p in places if dist(CENTRE, (p["y"], p["x"])) <= RADIUS_M and not p.get("b") and p["c"] <= 3]
print(f"{len(near)} candidate venues within {RADIUS_M} m")

results = []
for i, v in enumerate(near, 1):
    m, why = match(v)
    row = {"id": v["i"], "name": v["n"], "postcode": v.get("p"), "sites_in_london_osm": v["c"]}
    if not m:
        row.update(group="unmatched", reason=why)
    else:
        score, c, prof, food, same_area = m
        people, corporate, total = owners(c["company_number"])
        row.update(company=c.get("title"), company_number=c["company_number"], match_score=score,
                   same_postcode_area=bool(same_area), owners_individual=people, owners_corporate=corporate)
        if corporate:
            row.update(group="flagged", reason="corporate or legal-entity owner")
        elif not people:
            row.update(group="unmatched", reason="company found but no owners listed")
        else:
            row.update(group="likely_independent", reason="all owners are individuals")
    results.append(row)
    if i % 25 == 0:
        print(f"{i}/{len(near)}")

# Compare against the hand-checked answer key
key = json.load(open("verified.json"))["venues"]
agree, disagree = [], []
for r in results:
    k = key.get(r["id"])
    if not k:
        continue
    auto = r["group"]
    ok = (k["status"] == "pass" and auto == "likely_independent") or (k["status"] == "fail" and auto == "flagged")
    (agree if ok else disagree).append(f"{r['name']}: hand={k['status']}, auto={auto} ({r['reason']})")

os.makedirs("pilot", exist_ok=True)
json.dump(results, open("pilot/results.json", "w"), indent=1, ensure_ascii=False)
groups = {g: sum(1 for r in results if r["group"] == g) for g in ("likely_independent", "flagged", "unmatched")}
with open("pilot/summary.md", "w") as f:
    f.write(f"# Ownership pilot — Kilburn, {RADIUS_M} m\n\nVenues checked: {len(results)}\n\n")
    for g, n in groups.items():
        f.write(f"- {g}: {n} ({round(100 * n / max(1, len(results)))}%)\n")
    f.write("\n## Agreement with hand-checked venues\n\n")
    f.write("\n".join(f"- agrees: {a}" for a in agree) + "\n")
    f.write("\n".join(f"- DISAGREES: {d}" for d in disagree) + "\n")
print(open("pilot/summary.md").read())
