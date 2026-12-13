import sys, json, time, urllib.request
port = int(sys.argv[1]); H = f"http://127.0.0.1:{port}"
def req(method, path, body=None):
    r = urllib.request.Request(H + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=180) as f: return f.status, f.read(), f.headers.get("Content-Type")
    except urllib.error.HTTPError as e: return e.code, e.read(), e.headers.get("Content-Type")
J = lambda m, p, b=None: json.loads(req(m, p, b)[1])
time.sleep(8)
for page in ("/", "/aim", "/aim/review", "/towers", "/analysis", "/report", "/static/leaflet/leaflet.js", "/api/export.csv"):
    st, body, ct = req("GET", page); assert st == 200, (page, st); 
print("pages ok")
s = J("GET", "/api/state"); print("state:", s["status"], "| anchor", s["router"].get("anchor_band"), "| cell", s["router"].get("cell"))
for p in ("/api/history?minutes=15", "/api/signal", "/api/outages", "/api/events", "/api/analysis", "/api/towers", "/api/aim", "/api/aim/jobs", "/api/aim/sessions"):
    st, _, _ = req("GET", p); assert st == 200, (p, st)
print("apis ok")
assert req("GET", "/api/nope")[0] == 404
# compare: mock moves to B3 on the 1st reconnect when FISH_AFTER=1
r = J("POST", "/api/aim/compare"); assert r["ok"], r
while True:
    j = J("GET", "/api/aim")["job"]
    if j["done"]: break
    time.sleep(3)
res = j["result"]; print("compare:", res["verdict"], "-", res["headline"], "|", res["reasons"][:2])
hist = J("GET", "/api/aim/jobs")["history"]; print("job history:", [(h["kind"], h["verdict"]) for h in hist])
b = J("GET", "/api/export/bundle"); print("export tables:", {k: len(v) for k, v in b["tables"].items() if v})
json.dump(b, open(f"/tmp/bundle_{port}.json", "w"))
print("SYSTEM OK")
