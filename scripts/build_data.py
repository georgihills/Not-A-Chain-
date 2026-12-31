"""Download London cafés and restaurants from OpenStreetMap and write data.json for the app.

Each place gets a branch count: how many places across Greater London share its name.
"""
import json, math, re, sys, time, urllib.parse, urllib.request

BBOX = "51.28,-0.52,51.70,0.34"  # Greater London
SERVERS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
QUERY = f"""[out:json][timeout:300][bbox:{BBOX}];
(nwr[amenity=cafe][name];nwr[amenity=restaurant][name];nwr[amenity=fast_food][name];nwr[amenity=pub][name];nwr[amenity=bar][name];);
out center tags;"""


def fetch():
    body = urllib.parse.urlencode({"data": QUERY}).encode()
    for attempt in range(3):
        for url in SERVERS:
            try:
                req = urllib.request.Request(url, data=body, headers={"User-Agent": "not-a-chain/1.0 (github.com/georgihills)"})
                with urllib.request.urlopen(req, timeout=400) as r:
                    data = json.load(r)
                if len(data.get("elements", [])) > 1000:
                    return data
                print(f"{url}: too few results", file=sys.stderr)
            except Exception as e:
                print(f"{url}: {e}", file=sys.stderr)
        time.sleep(60)
    sys.exit("All Overpass servers failed")


def norm(n):
    n = n.lower()
    n = re.sub(r"\s*[-–(|@].*$", "", n)
    n = re.sub(r"^the\s+", "", n)
    return re.sub(r"[^a-z0-9]", "", n)


els = fetch()["elements"]
counts = {}
for e in els:
    k = norm(e["tags"]["name"])
    if k:
        counts[k] = counts.get(k, 0) + 1

out = []
for e in els:
    t = e["tags"]
    if t.get("amenity") not in ("cafe", "restaurant"):
        continue
    lat = e.get("lat") or e.get("center", {}).get("lat")
    lon = e.get("lon") or e.get("center", {}).get("lon")
    if lat is None:
        continue
    out.append({
        "i": e["type"][0] + str(e["id"]),
        "n": t["name"],
        "t": t["amenity"],
        "y": round(lat, 6),
        "x": round(lon, 6),
        "c": counts.get(norm(t["name"]), 1),
        "b": 1 if (t.get("brand:wikidata") or t.get("brand:wikipedia")) else 0,
        **{k2: t[k1] for k1, k2 in [("cuisine", "u"), ("opening_hours", "h"), ("website", "w"), ("contact:website", "w"),
                                    ("addr:street", "s"), ("addr:postcode", "p"), ("addr:city", "z"), ("fhrs:id", "fid")] if k1 in t},
    })


# ---- Food Hygiene Rating Scheme (FSA): fill missing postcodes and record the registered business name ----
def fhrs(path):
    req = urllib.request.Request("https://api.ratings.food.gov.uk" + path,
                                 headers={"x-api-version": "2", "Accept": "application/json", "User-Agent": "not-a-chain/1.0"})
    for _ in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except Exception as e:
            print(f"FHRS {path}: {e}", file=sys.stderr); time.sleep(10)
    return None


def fhrs_london():
    auths = (fhrs("/Authorities") or {}).get("authorities", [])
    london = [a for a in auths if a.get("RegionName") == "London"]
    print(f"FHRS: {len(london)} London authorities")
    est = []
    for a in london:
        for btype in (1, 7844):  # Restaurant/Cafe/Canteen, Takeaway/sandwich shop
            page = 1
            while True:
                d = fhrs(f"/Establishments?localAuthorityId={a['LocalAuthorityId']}&businessTypeId={btype}&pageSize=5000&pageNumber={page}")
                if not d:
                    break
                est += d.get("establishments", [])
                if page >= (d.get("meta") or {}).get("totalPages", 1):
                    break
                page += 1
    return est


def similar(a, b):
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))))


try:
    est = fhrs_london()
    print(f"FHRS: {len(est)} establishments")
    by_id, grid = {}, {}
    for e in est:
        g = e.get("geocode") or {}
        try:
            lat, lon = float(g.get("latitude")), float(g.get("longitude"))
        except (TypeError, ValueError):
            lat = lon = None
        rec = {"id": str(e.get("FHRSID")), "name": e.get("BusinessName") or "", "pc": (e.get("PostCode") or "").strip(), "lat": lat, "lon": lon}
        by_id[rec["id"]] = rec
        if lat is not None:
            grid.setdefault((round(lat, 3), round(lon, 3)), []).append(rec)
    filled = named = 0
    for p in out:
        hit = by_id.get(str(p.get("fid", "")).strip())
        if not hit:
            ky, kx = round(p["y"], 3), round(p["x"], 3)
            best = None
            for dy in (-0.001, 0, 0.001):
                for dx in (-0.001, 0, 0.001):
                    for r in grid.get((round(ky + dy, 3), round(kx + dx, 3)), []):
                        dm = math.hypot((r["lat"] - p["y"]) * 111000, (r["lon"] - p["x"]) * 69000)
                        if dm <= 80 and similar(p["n"], r["name"]) and (best is None or dm < best[0]):
                            best = (dm, r)
            if not best:
                # No name match: accept a single unambiguous establishment within 25 m (often the registered company name).
                close = [r for dy in (-0.001, 0, 0.001) for dx in (-0.001, 0, 0.001)
                         for r in grid.get((round(ky + dy, 3), round(kx + dx, 3)), [])
                         if math.hypot((r["lat"] - p["y"]) * 111000, (r["lon"] - p["x"]) * 69000) <= 25]
                if len(close) == 1:
                    best = (0, close[0])
            hit = best[1] if best else None
        if not hit:
            continue
        if not p.get("p") and hit["pc"]:
            p["p"] = hit["pc"]; filled += 1
        if hit["name"] and norm(hit["name"]) != norm(p["n"]):
            p["f"] = hit["name"]; named += 1
    print(f"FHRS: filled {filled} missing postcodes, recorded {named} registered names")
except Exception as e:
    print(f"FHRS step skipped: {e}", file=sys.stderr)

# ---- UK-wide count of premises sharing the name (informational only: common names collide, so the app doesn't use it) ----
def fhrs_uk_names():
    names = []
    for btype in (1, 7844):
        page, total = 1, 1
        while page <= total:
            d = fhrs(f"/Establishments?businessTypeId={btype}&pageSize=5000&pageNumber={page}")
            if not d:
                raise RuntimeError(f"UK page {page} for type {btype} failed")
            names += [e.get("BusinessName") or "" for e in d.get("establishments", [])]
            total = (d.get("meta") or {}).get("totalPages", 1)
            page += 1
    return names


try:
    t0 = time.time()
    ukc = {}
    for n in fhrs_uk_names():
        k = norm(n)
        if len(k) >= 4:
            ukc[k] = ukc.get(k, 0) + 1
    set_n = 0
    for p in out:
        keys = [norm(p["n"])] + ([norm(p["f"])] if p.get("f") else [])
        n = max([ukc.get(k, 0) for k in keys if len(k) >= 4] or [0])
        if n:
            p["uk"] = n; set_n += 1
    print(f"UK counts: {len(ukc)} names from FHRS in {time.time()-t0:.0f}s; set on {set_n} places; "
          f"{sum(1 for p in out if p.get('uk', 0) > 3 and p['c'] <= 3)} places look small in London but have 4+ UK sites")
except Exception as e:
    print(f"UK count step skipped: {e}", file=sys.stderr)

with open("data.json", "w", encoding="utf-8") as f:
    json.dump({"updated": time.strftime("%Y-%m-%d"), "bbox": BBOX, "places": out}, f, ensure_ascii=False, separators=(",", ":"))
print(f"Wrote {len(out)} places")
