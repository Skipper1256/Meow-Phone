#!/usr/bin/env python3
"""Meow Phone overclock collector: a tiny server that keeps the overclock results rigs submit (by hand, from the app),
and gives them back, averaged per GPU and settings, to every Meow Phone agent's GPU tuning tab.

No packages needed (Python 3.8+).

Files (in --data-dir, default ./data next to this script), easy to sort and open in a spreadsheet:
    data/MEWC/4070s.jsonl     every submission for one coin + GPU, one JSON line each, same column order every line
    data/summary.csv          averaged tunes, sorted by coin, GPU, then hashrate (best first)
    data/all.csv              every submission, sorted by coin, GPU, then date
The CSVs are rewritten after each submission. An old single results.jsonl is split into the folders on start.

    python3 meowphone_collector.py --port 8788 --submit-token SECRET          # only people with the token can submit
    python3 meowphone_collector.py --port 8788 --submit-token SECRET --read-token OTHER   # reading needs a token too

Endpoints
    POST /api/submit                 {"results": [...]}   Authorization: Bearer <submit token>
    GET  /api/results?gpu=4070s      averaged tunes (&coin=MEWC; Authorization: Bearer <read token> if set)
    GET  /api/search?q=...&view=all  search (view=summary for averaged tunes)
    GET  /summary.csv  /all.csv      the CSV files (add ?q=... to download only what a search finds)
    GET  /                           search and sort everything in a browser

Search (page, /api/search, the CSVs): a word matches any column; field:text contains; field=x exact; field>x, <, >=, <=
compare numbers or dates; -word excludes. Example: 4070 brand:asus hr>33 power<200 memtemp<90 miner:srb date>=2026-12-01
    GET  /api/raw                    every stored submission (submit token needed)

Put it behind your reverse proxy (Caddy) for https if you open it to the internet. It stores no IP addresses.
"""
import argparse, collections, csv, glob, html, io, json, os, re, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

SET_KEYS = ("power_limit", "core_offset", "mem_offset", "core_clock", "mem_clock", "fan")
NUM_KEYS = ("vram_mb", "minutes", "hashrate", "hashrate_max", "power", "efficiency_kh_w", "core_clock_avg", "mem_clock_avg",
            "temp_max", "accepted", "rejected", "crashes")
STR_KEYS = ("id", "gpu", "gpu_key", "coin", "algo", "miner", "offsets", "driver", "client")
# column order for the stored lines and all.csv: what you'd sort or filter on first comes first
COLUMNS = ("date", "received", "coin", "gpu_key", "gpu", "vendor", "brand", "vram_mb", "miner", "hashrate_mhs", "power", "efficiency_kh_w") + SET_KEYS + \
          ("offsets", "gpu_temp_avg", "gpu_temp_max", "mem_temp_avg", "mem_temp_max", "hotspot_max", "fan_avg", "util_avg",
           "core_clock_avg", "mem_clock_avg", "minutes", "hashrate_max_mhs", "accepted", "rejected", "crashes", "pl_default",
           "driver", "vbios", "os", "algo", "client", "id", "received_ts")
SUMMARY_COLUMNS = ("coin", "gpu_key", "gpu", "vendor", "brand", "vram_mb", "miner", "hashrate_mhs", "power", "efficiency_kh_w") + SET_KEYS + \
                  ("offsets", "rigs", "hours", "rejected_pct", "crashes", "gpu_temp_avg", "gpu_temp_max", "mem_temp_max", "hotspot_max",
                   "fan_avg", "util_avg", "core_clock_avg", "mem_clock_avg", "first_date", "last_date", "drivers", "os")
# search words -> columns (any column name works too)
ALIASES = {"model": "gpu", "card": "gpu", "maker": "brand", "make": "vendor", "hr": "hashrate_mhs", "hashrate": "hashrate_mhs", "mhs": "hashrate_mhs",
           "watts": "power", "w": "power", "eff": "efficiency_kh_w", "efficiency": "efficiency_kh_w", "temp": "gpu_temp_max", "gputemp": "gpu_temp_max",
           "memtemp": "mem_temp_max", "memorytemp": "mem_temp_max", "hotspot": "hotspot_max", "junction": "hotspot_max", "fan": "fan_avg",
           "util": "util_avg", "load": "util_avg", "pl": "power_limit", "core": "core_offset", "coreoffset": "core_offset", "mem": "mem_offset",
           "memoffset": "mem_offset", "corelock": "core_clock", "coreclock": "core_clock", "memlock": "mem_clock", "memclock": "mem_clock",
           "vram": "vram_mb", "rejected": "rejected_pct", "rej": "rejected_pct", "day": "date", "from": "date", "driverversion": "driver"}
LOCK = threading.Lock()
RATE = collections.defaultdict(list)          # per-connection submit times (memory only, never written)


def num(v):
    try:
        f = float(v)
        return f if f == f and abs(f) < 1e18 else None
    except (TypeError, ValueError):
        return None


def slug(s, n=30):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())[:n]


def clean(r):
    """A submitted result -> one flat row with a fixed column order. None if it's unusable."""
    if not isinstance(r, dict): return None
    st = r.get("settings") if isinstance(r.get("settings"), dict) else {}
    hr, hmax = num(r.get("hashrate")), num(r.get("hashrate_max"))
    text = lambda k, n=80: str(r.get(k) or "")[:n]
    row = {"date": text("date", 10) if re.match(r"^\d{4}-\d\d-\d\d$", text("date", 10)) else "",
           "coin": (slug(r.get("coin"), 10) or "mewc").upper(), "gpu_key": slug(r.get("gpu_key")), "gpu": text("gpu"),
           "vendor": slug(r.get("vendor"), 10) or ("amd" if re.search(r"radeon|amd", text("gpu"), re.I) else "nvidia"), "brand": text("brand", 40),
           "vram_mb": num(r.get("vram_mb")), "miner": text("miner", 40), "hashrate_mhs": round(hr / 1e6, 3) if hr else None,
           "power": num(r.get("power")), "efficiency_kh_w": num(r.get("efficiency_kh_w"))}
    row.update({k: num(st.get(k)) for k in SET_KEYS})
    row["offsets"] = text("offsets", 60)
    row.update({k: num(r.get(k)) for k in ("gpu_temp_avg", "gpu_temp_max", "mem_temp_avg", "mem_temp_max", "hotspot_max", "fan_avg", "util_avg",
                                            "core_clock_avg", "mem_clock_avg", "minutes")})
    if row["gpu_temp_max"] is None: row["gpu_temp_max"] = num(r.get("temp_max"))         # first version's name
    row["hashrate_max_mhs"] = round(hmax / 1e6, 3) if hmax else None
    row.update({k: num(r.get(k)) for k in ("accepted", "rejected", "crashes", "pl_default")})
    row.update({k: text(k, 60) for k in ("driver", "vbios", "os", "algo", "client", "id")})
    if row["efficiency_kh_w"] is None and row["power"] and row["hashrate_mhs"]: row["efficiency_kh_w"] = round(row["hashrate_mhs"] * 1000 / row["power"], 2)
    if not row["gpu_key"] or not row["hashrate_mhs"] or (row["minutes"] or 0) < 5: return None
    return row


def parse_query(q):
    """'brand:asus hr>30 temp<70 -srbminer date>=2026-12-01 4070' -> list of (negate, field, op, value).
    field:value contains, field=value exact, > >= < <= compare (numbers, or dates as text); a bare word matches any column."""
    out = []
    for tok in re.findall(r'-?"[^"]*"|-?\S+', q or ""):
        neg = tok.startswith("-") and len(tok) > 1
        tok = tok[1:] if neg else tok
        m = re.match(r'^([A-Za-z_]+)(>=|<=|>|<|=|:)(.+)$', tok)
        if m:
            f = m.group(1).lower(); f = ALIASES.get(f, f)
            out.append((neg, f, m.group(2), m.group(3).strip('"').lower()))
        else: out.append((neg, None, ":", tok.strip('"').lower()))
    return out


def matches(row, terms):
    def one(f, op, v):
        vals = [row.get(f)] if f else list(row.values())
        for x in vals:
            if x is None: continue
            if isinstance(x, list): x = " ".join(map(str, x))
            if op == ":" and v in str(x).lower(): return True
            if op == "=" and str(x).lower() == v: return True
            if op == "=" and num(x) is not None and num(v) is not None and num(x) == num(v): return True
            if op in (">", ">=", "<", "<="):
                a, b = (num(x), num(v)) if num(x) is not None and num(v) is not None else (str(x).lower(), v)
                if not isinstance(a, float) and isinstance(b, float): continue
                if (op == ">" and a > b) or (op == ">=" and a >= b) or (op == "<" and a < b) or (op == "<=" and a <= b): return True
        return False
    return all(one(f, op, v) != neg for neg, f, op, v in terms)


class Store:
    def __init__(self, data_dir):
        self.dir = data_dir
        os.makedirs(self.dir, exist_ok=True)

    def file(self, coin, gpu_key):
        d = os.path.join(self.dir, slug(coin, 10).upper() or "MEWC")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, slug(gpu_key) + ".jsonl")

    def add(self, rows):
        now = time.time()
        for r in rows:
            r = dict(r, received=time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)), received_ts=round(now))
            r["date"] = r.get("date") or r["received"][:10]
            with open(self.file(r["coin"], r["gpu_key"]), "a", encoding="utf-8") as f:
                f.write(json.dumps({c: r.get(c) for c in COLUMNS}) + "\n")
        self.write_csvs()

    def rows(self, coin=None, gpu=None):
        pat = os.path.join(self.dir, (slug(coin, 10).upper() if coin else "*"), (slug(gpu) if gpu else "*") + ".jsonl")
        out = []
        for path in sorted(glob.glob(pat)):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try: r = json.loads(line)
                    except ValueError: continue
                    if not r.get("date"): r["date"] = (r.get("received") or "")[:10]      # lines from the first version
                    if r.get("efficiency_kh_w") is None and r.get("power") and r.get("hashrate_mhs"): r["efficiency_kh_w"] = round(r["hashrate_mhs"] * 1000 / r["power"], 2)
                    out.append(r)
        return out

    def write_csvs(self):
        rows = sorted(self.rows(), key=lambda r: (r["coin"], r["gpu_key"], r.get("received_ts") or 0))
        self._csv("all.csv", COLUMNS, rows)
        self._csv("summary.csv", SUMMARY_COLUMNS, aggregate(rows))

    def _csv(self, name, cols, rows):
        tmp = os.path.join(self.dir, name + ".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as f: f.write(csv_text(cols, rows))
        os.replace(tmp, os.path.join(self.dir, name))


    def migrate(self, old):
        """Split an old single results.jsonl (from the first version) into the per-coin/GPU files."""
        if not os.path.exists(old): return
        n = 0
        with open(old, encoding="utf-8") as f:
            for line in f:
                try: r = json.loads(line)
                except ValueError: continue
                c = clean(r) if "settings" in r else None
                if not c: continue
                ts = r.get("received") or time.time()
                c.update(received=time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts)), received_ts=round(ts))
                c["date"] = c.get("date") or c["received"][:10]
                with open(self.file(c["coin"], c["gpu_key"]), "a", encoding="utf-8") as g:
                    g.write(json.dumps({k: c.get(k) for k in COLUMNS}) + "\n")
                n += 1
        os.replace(old, old + ".migrated")
        print("Moved %d results from %s into %s" % (n, old, self.dir))


def csv_text(cols, rows):
    b = io.StringIO(); w = csv.writer(b); w.writerow(cols)
    for r in rows: w.writerow(["; ".join(map(str, r[c])) if isinstance(r.get(c), list) else ("" if r.get(c) is None else r[c]) for c in cols])
    return b.getvalue()


def aggregate(rows):
    """Latest submission per rig result id, then averaged per coin + GPU + maker + miner + settings, weighted by minutes mined."""
    latest = {}
    for r in rows: latest[r.get("id") or id(r)] = r
    groups = collections.defaultdict(list)
    for r in latest.values():
        groups[(r["coin"], r["gpu_key"], r.get("brand") or "", r["miner"], tuple(r.get(k) for k in SET_KEYS), r.get("offsets") or "")].append(r)
    out = []
    for (coin, gk, brand, miner, st, offs), rs in groups.items():
        def avg(k):
            pts = [(r[k], r.get("minutes") or 0) for r in rs if r.get(k) is not None]
            w = sum(m for _, m in pts)
            return sum(v * m for v, m in pts) / w if w else None
        top = lambda k: max((r[k] for r in rs if r.get(k) is not None), default=None)
        acc = sum(r.get("accepted") or 0 for r in rs); rej = sum(r.get("rejected") or 0 for r in rs)
        rnd = lambda v, d=0: None if v is None else round(v, d) if d else round(v)
        dates = sorted(r.get("date") or (r.get("received") or "")[:10] for r in rs)
        out.append(dict({"coin": coin, "gpu_key": gk, "gpu": rs[-1]["gpu"], "vendor": rs[-1].get("vendor") or "", "brand": brand,
                         "vram_mb": top("vram_mb"), "miner": miner, "hashrate_mhs": rnd(avg("hashrate_mhs"), 3),
                         "power": rnd(avg("power"), 1), "efficiency_kh_w": rnd(avg("efficiency_kh_w"), 2), "offsets": offs, "rigs": len(rs),
                         "hours": round(sum(r.get("minutes") or 0 for r in rs) / 60, 2),
                         "rejected_pct": round(rej / (acc + rej) * 100, 2) if acc + rej else None, "crashes": sum(r.get("crashes") or 0 for r in rs),
                         "gpu_temp_avg": rnd(avg("gpu_temp_avg"), 1), "gpu_temp_max": top("gpu_temp_max"), "mem_temp_max": top("mem_temp_max"),
                         "hotspot_max": top("hotspot_max"), "fan_avg": rnd(avg("fan_avg"), 1), "util_avg": rnd(avg("util_avg"), 1),
                         "core_clock_avg": rnd(avg("core_clock_avg")), "mem_clock_avg": rnd(avg("mem_clock_avg")),
                         "first_date": dates[0] if dates else "", "last_date": dates[-1] if dates else "",
                         "drivers": sorted({r.get("driver") for r in rs if r.get("driver")}), "os": sorted({r.get("os") for r in rs if r.get("os")})},
                        **dict(zip(SET_KEYS, st))))
    return sorted(out, key=lambda x: (x["coin"], x["gpu_key"], -(x["hashrate_mhs"] or 0)))


def api_results(rows):
    """Shape for the Meow Phone agent (hashrate in H/s, settings as a dict)."""
    return [{"coin": x["coin"], "algo": "MeowPow" if x["coin"] == "MEWC" else "", "gpu_key": x["gpu_key"], "gpu": x["gpu"], "miner": x["miner"],
             "settings": {k: x[k] for k in SET_KEYS}, "offsets": x["offsets"], "rigs": x["rigs"], "minutes": round(x["hours"] * 60, 1),
             "hashrate": round((x["hashrate_mhs"] or 0) * 1e6), "power": x["power"], "efficiency_kh_w": x["efficiency_kh_w"],
             "core_clock_avg": x["core_clock_avg"], "mem_clock_avg": x["mem_clock_avg"], "temp_max": x["gpu_temp_max"],
             "mem_temp_max": x["mem_temp_max"], "hotspot_max": x["hotspot_max"], "brand": x["brand"], "vendor": x["vendor"],
             "crashes": x["crashes"], "rejected_pct": x["rejected_pct"], "drivers": x["drivers"]} for x in aggregate(rows)]


PAGE = r"""<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>MEWC overclocks</title>
<style>body{font:14px system-ui;margin:16px;background:#f6f1ed;color:#1f140d}table{border-collapse:collapse;width:100%%}
td,th{padding:6px;border-bottom:1px solid #e8ddd5;text-align:left;white-space:nowrap}th{color:#6e5e54;cursor:pointer;user-select:none;position:sticky;top:0;background:#f6f1ed}
th[aria-sort]::after{content:" \25B4"}th[aria-sort=descending]::after{content:" \25BE"}td.n{text-align:right}h1{font-size:20px;margin:0 0 8px}
input,select,button{font:inherit;padding:6px 8px;border:1px solid #d9cabd;border-radius:8px;background:#fff}#q{flex:1;min-width:240px}
.bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0}.help{color:#6e5e54;font-size:13px}code{background:#fff;padding:0 4px;border-radius:4px}
.wrap{overflow:auto;max-height:75vh;border:1px solid #e8ddd5;border-radius:10px;background:#fffaf6}</style>
<h1>MEWC overclock results</h1>
<div class=bar><input id=q placeholder="Search: 4070 brand:asus hr>33 power<200 temp<70 memtemp<90 miner:srb date>=2026-12-01 -crash" autofocus>
<select id=view><option value=summary>Tunes (averaged)</option><option value=all>Every submission</option></select>
<select id=cols><option value=main>Main columns</option><option value=every>Every column</option></select>
<a id=csv href=#>Download these as CSV</a></div>
<div class=help><span id=count></span> &nbsp;Search any column: a word matches anywhere; <code>field:text</code> contains, <code>field=x</code> exact,
<code>field&gt;x</code> <code>&lt;</code> <code>&gt;=</code> <code>&lt;=</code> compare numbers or dates, <code>-word</code> excludes. Fields: %(fields)s. Click a column name to sort.</div>
<div class=wrap><table id=t><thead></thead><tbody></tbody></table></div>
<script>
const DATA=%(data)s,ALIASES=%(aliases)s,MAIN={summary:%(main_s)s,all:%(main_a)s},EVERY={summary:%(cols_s)s,all:%(cols_a)s},TOK=%(tok)s;
const $=id=>document.getElementById(id),t=$("t");let sortK=null,sortDown=true;
const numv=v=>{const f=parseFloat(v);return isNaN(f)||String(v).trim()===""||!/^[-+]?[0-9.]+$/.test(String(v).trim())?null:f};
function parse(q){return(q.match(/-?"[^"]*"|-?\S+/g)||[]).map(tok=>{let neg=tok.length>1&&tok[0]==="-";if(neg)tok=tok.slice(1);
  const m=tok.match(/^([A-Za-z_]+)(>=|<=|>|<|=|:)(.+)$/);if(m){let f=m[1].toLowerCase();f=ALIASES[f]||f;return{neg,f,op:m[2],v:m[3].replace(/"/g,"").toLowerCase()}}
  return{neg,f:null,op:":",v:tok.replace(/"/g,"").toLowerCase()}})}
function hit(r,{f,op,v}){const vals=f?[r[f]]:Object.values(r);for(let x of vals){if(x==null)continue;if(Array.isArray(x))x=x.join(" ");const s=String(x).toLowerCase();
  if(op===":"&&s.includes(v))return true;if(op==="="&&(s===v||(numv(x)!=null&&numv(v)!=null&&numv(x)===numv(v))))return true;
  if(">=<=".includes(op)&&op!=="="){let a=numv(x),b=numv(v);if(a==null||b==null){if(b!=null)continue;a=s;b=v}
    if((op===">"&&a>b)||(op===">="&&a>=b)||(op==="<"&&a<b)||(op==="<="&&a<=b))return true}}return false}
function draw(){const view=$("view").value,cols=($("cols").value==="every"?EVERY:MAIN)[view],terms=parse($("q").value);
  let rows=DATA[view].filter(r=>terms.every(tm=>hit(r,tm)!==tm.neg));
  if(sortK&&cols.includes(sortK))rows.sort((a,b)=>{const x=a[sortK],y=b[sortK],nx=numv(x),ny=numv(y);
    const c=nx!=null&&ny!=null?nx-ny:x==null?1:y==null?-1:String(x).localeCompare(String(y));return sortDown?-c:c});
  t.tHead.innerHTML="<tr>"+cols.map(c=>`<th data-k="${c}"${c===sortK?` aria-sort="${sortDown?"descending":"ascending"}"`:""}>${c.replace(/_/g," ")}</th>`).join("")+"</tr>";
  const esc=s=>String(s).replace(/[&<>"]/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[ch]));
  t.tBodies[0].innerHTML=rows.map(r=>"<tr>"+cols.map(c=>{let v=r[c];if(Array.isArray(v))v=v.join(", ");return`<td${numv(v)!=null?" class=n":""}>${v==null||v===""?"–":esc(v)}</td>`}).join("")+"</tr>").join("");
  $("count").textContent=`${rows.length} of ${DATA[view].length} ${view==="all"?"submissions":"tunes"}.`;
  $("csv").href=(view==="all"?"all.csv":"summary.csv")+"?q="+encodeURIComponent($("q").value)+(TOK?"&token="+encodeURIComponent(TOK):"");
  history.replaceState(null,"","?q="+encodeURIComponent($("q").value)+"&view="+view+(TOK?"&token="+encodeURIComponent(TOK):""))}
t.tHead.onclick=e=>{const th=e.target.closest("th");if(!th)return;if(sortK===th.dataset.k)sortDown=!sortDown;else{sortK=th.dataset.k;sortDown=true}draw()};
const P=new URLSearchParams(location.search);$("q").value=P.get("q")||"";if(P.get("view"))$("view").value=P.get("view");
$("q").oninput=draw;$("view").onchange=draw;$("cols").onchange=draw;sortK="hashrate_mhs";draw();
</script>"""

MAIN_SUMMARY = ["gpu", "brand", "miner", "hashrate_mhs", "power", "efficiency_kh_w", "power_limit", "core_offset", "mem_offset", "core_clock",
                "mem_clock", "gpu_temp_max", "mem_temp_max", "rigs", "hours", "rejected_pct", "crashes", "last_date"]
MAIN_ALL = ["date", "gpu", "brand", "miner", "hashrate_mhs", "power", "efficiency_kh_w", "power_limit", "core_offset", "mem_offset", "core_clock",
            "mem_clock", "gpu_temp_max", "mem_temp_max", "hotspot_max", "minutes", "crashes", "driver"]


def make_handler(a, store):
    class H(BaseHTTPRequestHandler):
        server_version = "meowphone-collector"

        def log_message(self, fmt, *args):            # no IPs in the log
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
            self.send_response(code); self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

        def _tok(self, q):
            h = self.headers.get("Authorization", "")
            return h[7:].strip() if h.lower().startswith("bearer ") else q.get("token", [""])[0]

        def do_GET(self):
            u = urlparse(self.path); q = parse_qs(u.query)
            if u.path != "/api/raw" and a.read_token and self._tok(q) != a.read_token:
                return self._send(401, {"error": "read token needed"})
            with LOCK:
                qt = parse_query((q.get("q") or [""])[0])
                if u.path == "/api/results":
                    res = [x for x in api_results(store.rows((q.get("coin") or [None])[0], (q.get("gpu") or [None])[0]))]
                    return self._send(200, {"results": [x for x, f in ((x, dict(x, **x["settings"])) for x in res) if matches(f, qt)]})
                if u.path == "/api/search":           # ?q=...&view=all|summary
                    rows = store.rows(); data = rows if (q.get("view") or ["summary"])[0] == "all" else aggregate(rows)
                    return self._send(200, {"results": [r for r in data if matches(r, qt)]})
                if u.path in ("/summary.csv", "/all.csv"):
                    rows = store.rows()
                    if u.path == "/all.csv": data, cols = sorted(rows, key=lambda r: (r["coin"], r["gpu_key"], r.get("received_ts") or 0)), COLUMNS
                    else: data, cols = aggregate(rows), SUMMARY_COLUMNS
                    return self._send(200, csv_text(cols, [r for r in data if matches(r, qt)]), "text/csv")
                if u.path == "/api/raw":
                    if not a.submit_token or self._tok(q) != a.submit_token: return self._send(401, {"error": "submit token needed"})
                    return self._send(200, store.rows())
                if u.path == "/":
                    rows = sorted(store.rows(), key=lambda r: -(r.get("received_ts") or 0))
                    js = lambda o: json.dumps(o).replace("</", "<\\/")
                    page = PAGE % {"data": js({"summary": aggregate(rows), "all": rows}), "aliases": js(ALIASES),
                                   "main_s": js(MAIN_SUMMARY), "main_a": js(MAIN_ALL), "cols_s": js(list(SUMMARY_COLUMNS)),
                                   "cols_a": js([c for c in COLUMNS if c not in ("received_ts", "id", "client")]),
                                   "tok": js(q.get("token", [""])[0] if a.read_token else ""),
                                   "fields": html.escape(", ".join(sorted(set(ALIASES) | {"gpu", "brand", "vendor", "miner", "date", "driver", "os", "offsets"})))}
                    return self._send(200, page, "text/html")
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            q = parse_qs(urlparse(self.path).query)
            if urlparse(self.path).path != "/api/submit": return self._send(404, {"error": "not found"})
            if a.submit_token and self._tok(q) != a.submit_token: return self._send(401, {"error": "wrong or missing submit token"})
            key = self.client_address[0]; now = time.time()
            RATE[key] = [t for t in RATE[key] if now - t < 3600]
            if len(RATE[key]) >= a.max_per_hour: return self._send(429, {"error": "too many submissions, try later"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > 200000: return self._send(413, {"error": "too big"})
            try: body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError: return self._send(400, {"error": "bad JSON"})
            rows = [c for c in (clean(r) for r in (body.get("results") or [])[:50]) if c]
            if not rows: return self._send(400, {"error": "no usable results (need the GPU, a hashrate and 5+ minutes of mining)"})
            RATE[key].append(now)
            with LOCK: store.add(rows)
            return self._send(200, {"ok": True, "stored": len(rows)})
    return H


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="0.0.0.0"); ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--data-dir", default=os.path.join(here, "data"))
    ap.add_argument("--submit-token", default=os.environ.get("MEOWPHONE_SUBMIT_TOKEN", ""), help="needed to submit (strongly recommended)")
    ap.add_argument("--read-token", default=os.environ.get("MEOWPHONE_READ_TOKEN", ""), help="needed to read (empty = anyone can read)")
    ap.add_argument("--max-per-hour", type=int, default=30)
    a = ap.parse_args()
    store = Store(a.data_dir)
    store.migrate(os.path.join(here, "results.jsonl"))
    with LOCK: store.write_csvs()
    if not a.submit_token: print("WARNING: no --submit-token: anyone who can reach this server can submit results.")
    print("MEWC overclock collector on http://%s:%d  (data: %s)" % (a.host, a.port, a.data_dir))
    ThreadingHTTPServer((a.host, a.port), make_handler(a, store)).serve_forever()


if __name__ == "__main__":
    main()
