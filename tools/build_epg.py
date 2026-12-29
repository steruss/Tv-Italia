"""Crea epg.json: per i canali nazionali della lista e per "I miei canali", i programmi delle prossime 24 ore.
Gira su GitHub Actions ogni 3 ore. Usa solo la libreria standard di Python."""
import gzip, json, os, re, sys, time, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
try:
    from zoneinfo import ZoneInfo
    ROMA = ZoneInfo("Europe/Rome")
except Exception:  # se manca il fuso orario sul server, basta l'ora solare italiana
    ROMA = timezone(timedelta(hours=1))

PLAYLIST = "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlists/playlist_italy.m3u8"
EPG = "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz"
HOURS = 24  # quante ore di programmi tenere (così se un aggiornamento salta, la guida resta piena)
MIEI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "miei-canali.json")

def get(url, tries=5):
    # il sito della guida a volte è sovraccarico (errore 503): riprova aspettando un po' di più ogni volta
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 tv-italia"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:
            if n == tries - 1:
                raise
            wait = 30 * (n + 1)
            print(f"Tentativo {n+1} fallito ({e}), riprovo tra {wait} secondi")
            time.sleep(wait)

def norm(s):
    s = s.lower().replace("+", "plus")
    s = re.sub(r"\(.*?\)", "", s)
    s = re.sub(r"\s{2,}\d{2,}\s*$", "", s.strip())   # "NOVE HD  149" -> "NOVE HD"
    s = re.sub(r"\b(hd|it|italia\b(?=.*\d))\b", "", s)
    s = re.sub(r"\.\.\d+", "", s)          # "Rai.1.HD..101.it" -> numero canale Sky
    s = re.sub(r"[^a-z0-9]", "", s)
    return s.replace("hd", "") if s not in ("hgtv",) else s

def ptime(t):
    return datetime.strptime(t[:20].strip(), "%Y%m%d%H%M%S %z")

def clean(name):
    return re.sub(r"[ⒼⓈⓎ]", "", name).strip()

# 1) canali da cercare: i nazionali (quelli col numero) + quelli di "I miei canali"
miei_lista, miei_extra = set(), []
try:
    cfg = json.load(open(MIEI, encoding="utf-8"))
    miei_lista = {n.lower() for n in cfg.get("dallaLista", [])}
    miei_extra = [c["name"] for c in cfg.get("extra", [])]
except Exception as e:
    print(f"miei-canali.json non letto ({e}): uso solo i canali nazionali")

wanted = []      # (nome come lo mostra la pagina, tvg-id della lista)
seen, national = set(), True
for line in get(PLAYLIST).decode("utf-8", "replace").splitlines():
    if not line.startswith("#EXTINF"):
        continue
    if "tvg-chno=" not in line:
        national = False
    m = re.search(r'tvg-name="([^"]*)"', line)
    name = clean(m.group(1) if m else line.split(",")[-1])
    if name in seen or not (national or name.lower() in miei_lista):
        continue
    t = re.search(r'tvg-id="([^"]*)"', line)
    wanted.append((name, t.group(1) if t else ""))
    seen.add(name)
for name in miei_extra:
    if name not in seen:
        wanted.append((name, ""))
        seen.add(name)

# 2) guida TV
try:
    root = ET.fromstring(gzip.decompress(get(EPG)))
except Exception as e:
    # sito della guida non raggiungibile: si tiene la guida di prima e si riprova al prossimo giro, senza errore
    print(f"Guida TV non scaricabile adesso ({e}): tengo quella di prima.")
    sys.exit(0)
ids = set()
idx = {}  # nome normalizzato -> tutti gli id canale EPG con quel nome
for ch in root.findall("channel"):
    cid = ch.get("id")
    ids.add(cid)
    for key in {norm(cid)} | {norm(d.text or "") for d in ch.findall("display-name")}:
        idx.setdefault(key, []).append(cid)

alias = {"la7": ["la7"], "tv8": ["tv8"], "20mediaset": ["20"], "27twentyseven": ["27twentyseven", "twentyseven"],
         "la7cinema": ["la7cinema", "la7d"], "cine34": ["cine34"], "boing": ["boing"], "tv2000": ["tv2000"],
         "giallo": ["giallotv"], "tgcom24": ["tgcom"], "hgtvhomegardentv": ["hgtv"],
         "sportitaliaplus": ["sportitalia"], "rairadio2visualradio": ["rairadio2"]}

# per ogni canale: prima l'identificativo scritto nella lista (il più preciso), poi il nome e i suoi alias
want = {}        # id EPG -> nomi dei canali che lo usano
by_tvgid = {}    # nome -> id EPG preso dalla lista
for name, tid in wanted:
    cids = []
    if tid and tid in ids:
        cids.append(tid)
        by_tvgid[name] = tid
    k = norm(name)
    for cand in [k] + alias.get(k, []):
        cids += idx.get(cand, [])
    for cid in cids:
        want.setdefault(cid, set()).add(name)

now = datetime.now(timezone.utc)
end = now + timedelta(hours=HOURS)
# si tengono anche i programmi già andati in onda da mezzanotte (per la "guida completa" del canale)
start = datetime.now(ROMA).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
byid = {}
for p in root.findall("programme"):
    cid = p.get("channel")
    names = want.get(cid)
    if not names:
        continue
    try:
        a, b = ptime(p.get("start")), ptime(p.get("stop"))
    except Exception:
        continue
    if b <= start or a >= end:
        continue
    title = (p.findtext("title") or "").strip()
    for name in names:
        byid.setdefault((name, cid), []).append([int(a.timestamp()), int(b.timestamp()), title])

# se un canale ha più fonti: vince quella indicata dalla lista (se ha abbastanza programmi), altrimenti la più completa
out = {}
for name, _ in wanted:
    fonti = {cid: progs for (n, cid), progs in byid.items() if n == name}
    if not fonti:
        continue
    tid = by_tvgid.get(name)
    if tid in fonti and len(fonti[tid]) >= 5:
        best = tid
    else:
        best = max(fonti, key=lambda c: len(fonti[c]))
    out[name] = sorted(fonti[best])

missing = [n for n, _ in wanted if n not in out]
json.dump({"updated": int(now.timestamp()), "channels": out}, open("epg.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print(f"canali con guida: {len(out)} su {len(wanted)}")
print("senza guida:", ", ".join(missing))
