"""Download London cafés and restaurants from OpenStreetMap and write data.json for the app.

Each place gets a branch count: how many places across Greater London share its name.
"""
import json, re, sys, time, urllib.parse, urllib.request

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
                                    ("addr:street", "s"), ("addr:postcode", "p"), ("addr:city", "z")] if k1 in t},
    })

with open("data.json", "w", encoding="utf-8") as f:
    json.dump({"updated": time.strftime("%Y-%m-%d"), "bbox": BBOX, "places": out}, f, ensure_ascii=False, separators=(",", ":"))
print(f"Wrote {len(out)} places")
