#!/usr/bin/env python3
"""Baja precios de mercado sin IA y los guarda como JSON en data/.

Fuentes (todas públicas, sin clave):
- data912.com: precios de BYMA en vivo (CEDEARs, acciones, bonos, letras, ONs) e historial diario por ticker.
- api.argentinadatos.com: dólar MEP (bolsa) y CCL, historial completo.
- Yahoo Finance (chart): acciones y ETF de EE.UU., incluidos los benchmarks.

Salida:
- data/last.json          último precio de TODOS los símbolos de BYMA {kind: {SYM: [precio, var%, volumen]}}
- data/hist/<SYM>.json    historial diario de los tickers de tickers.json {"YYYY-MM-DD": cierre}
- data/us/<SYM>.json      historial diario de EE.UU. {"YYYY-MM-DD": cierre}
- data/fx.json            {"mep": {...}, "ccl": {...}} valores de venta por fecha
- data/status.json        qué se bajó, qué falló y cuándo
"""
import json, os, sys, time, datetime, warnings, urllib.request, urllib.error, pathlib
warnings.filterwarnings('ignore', category=DeprecationWarning)

R = pathlib.Path(__file__).resolve().parent.parent
D = R / "data"
UA = {"User-Agent": "Mozilla/5.0 (cartera-datos; github actions)", "Accept": "application/json"}
status = {"startedAt": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z", "ok": [], "errors": [], "samples": {}}


T0 = time.time()
BUDGET = 9 * 60  # segundos para el historial de BYMA; lo que no entra queda para la próxima corrida


def get(url, tries=3, pause=1.0, timeout=30):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa
            last = e
            time.sleep(pause * (i + 1) * 2)
    raise RuntimeError(f"{url}: {last}")


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), sort_keys=True))
    tmp.replace(path)


def load(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def num(x):
    try:
        v = float(x)
        return v if v == v else None
    except Exception:
        return None


def pick(row, *keys):
    for k in keys:
        if isinstance(row, dict) and k in row and row[k] not in (None, ""):
            return row[k]
    return None


def norm_date(s):
    s = str(s)[:10]
    if len(s) == 10 and s[4] == "-":
        return s
    if len(s) == 10 and s[2] == "/":  # dd/mm/aaaa
        return f"{s[6:10]}-{s[3:5]}-{s[0:2]}"
    return None


cfg = json.loads((R / "tickers.json").read_text())
DESDE = cfg.get("desde", "2023-06-01")

# Activos de la cartera leídos de Firebase (versión web): así un activo nuevo tiene historial sin tocar tickers.json.
# Usa el usuario "analista" (solo lectura de activos) con los secretos FS_* del repositorio; si no están, se saltea.
cfg_extra = {"byma": {}, "usa": []}
_assets = {}
if os.environ.get("FS_EMAIL") and os.environ.get("FS_PASSWORD"):
    try:
        sys.path.insert(0, str(R / "scripts"))
        import fsrest
        _assets = fsrest.list_coll(fsrest.login(), "assets")
        listed = {x for v in cfg.get("byma", {}).values() for x in v} | set(cfg.get("usa", []))
        for aid, a in _assets.items():
            typ, ccy = a.get("type", ""), a.get("priceCurrency", "ARS")
            if typ == "accion_usa" or aid.endswith(".E"):
                u = a.get("underlying") or (aid[:-2] if aid.endswith(".E") else aid)
                if u not in listed: cfg_extra["usa"].append(u)
                continue
            sym = aid + ("D" if ccy == "USD_MEP" and not aid.endswith("D") else "C" if ccy == "USD_CABLE" and not aid.endswith("C") else "")
            kind = {"bono": "bonds", "letra": "notes", "on": "corp", "accion_ar": "stocks"}.get(typ, "cedears")
            for t in {sym, aid}:
                if t not in listed:
                    cfg_extra["byma"].setdefault(kind, []).append(t)
        n = sum(len(v) for v in cfg_extra["byma"].values()) + len(cfg_extra["usa"])
        status["ok"].append(f"firebase: {len(_assets)} activos, {n} tickers fuera de tickers.json")
    except BaseException as e:  # fsrest usa sys.exit ante errores
        status["errors"].append(f"firebase: {str(e)[:200]}")
for k, v in cfg_extra["byma"].items():
    cfg.setdefault("byma", {}).setdefault(k, [])
    cfg["byma"][k] = sorted(set(cfg["byma"][k]) | set(v))
cfg["usa"] = sorted(set(cfg.get("usa", [])) | set(cfg_extra["usa"]))
today = datetime.datetime.utcnow() - datetime.timedelta(hours=3)  # hora de Buenos Aires
TODAY = today.strftime("%Y-%m-%d")


def prev_weekday(d):
    d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d


# Fecha del precio "en vivo": en un día hábil desde las 11 (apertura de BYMA) es la rueda de hoy; antes de las 11
# o en fin de semana, el panel muestra el cierre de la rueda anterior (las corridas atrasadas de GitHub caen de noche).
if today.weekday() < 5 and today.hour >= 11:
    LIVE_DATE, LIVE_OVERWRITE = TODAY, True
else:
    LIVE_DATE, LIVE_OVERWRITE = prev_weekday(today).strftime("%Y-%m-%d"), False

# ---------- 1. BYMA en vivo: todos los símbolos ----------
LIVE = {"cedears": "arg_cedears", "stocks": "arg_stocks", "bonds": "arg_bonds", "notes": "arg_notes", "corp": "arg_corp"}
last = {"asOf": TODAY, "updatedAt": None, "src": "data912 live", "byma": {}}
for kind, ep in LIVE.items():
    try:
        rows = get(f"https://data912.com/live/{ep}")
        status["samples"]["live_" + kind] = rows[:2] if isinstance(rows, list) else str(rows)[:300]
        out = {}
        for r in rows if isinstance(rows, list) else []:
            sym = pick(r, "symbol", "ticker", "simbolo")
            c = num(pick(r, "c", "close", "last", "px_last"))
            if not sym or c is None or c <= 0:
                continue
            out[str(sym).upper()] = [c, num(pick(r, "pct_change", "pct")), num(pick(r, "v", "volume"))]
        last["byma"][kind] = out
        status["ok"].append(f"live {kind}: {len(out)}")
    except Exception as e:
        status["errors"].append(f"live {kind}: {e}")
    time.sleep(0.6)
for ep in ("mep", "ccl"):
    try:
        rows = get(f"https://data912.com/live/{ep}")
        status["samples"]["live_" + ep] = rows[:2] if isinstance(rows, list) else rows
        last[ep + "_raw_n"] = len(rows) if isinstance(rows, list) else None
    except Exception as e:
        status["errors"].append(f"live {ep}: {e}")
last["updatedAt"] = datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"
if any(last["byma"].values()):
    save(D / "last.json", last)


def yahoo(sym, p1, p2, total=False):
    # total=True: cierre ajustado por dividendos (rendimiento total, para benchmarks y acciones de EE.UU.)
    j = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d&events=split", tries=2, timeout=25)
    res = (j.get("chart") or {}).get("result") or []
    if not res:
        raise RuntimeError("sin datos: " + str((j.get("chart") or {}).get("error"))[:200])
    ts = res[0].get("timestamp") or []
    ind = res[0].get("indicators") or {}
    closes = (ind.get("quote") or [{}])[0].get("close") or []
    adj = (ind.get("adjclose") or [{}])[0].get("adjclose") if total else None
    tz = (res[0].get("meta") or {}).get("gmtoffset") or -18000
    out = {}
    for i, t in enumerate(ts):
        c = adj[i] if adj and i < len(adj) and adj[i] is not None else (closes[i] if i < len(closes) else None)
        if c is None:
            continue
        out[datetime.datetime.utcfromtimestamp(t + tz).strftime("%Y-%m-%d")] = round(float(c), 4)
    return out


P1 = int(datetime.datetime.strptime(DESDE, "%Y-%m-%d").timestamp())
P2 = int(time.time()) + 86400

# ---------- 2. Historial diario BYMA de los tickers de la lista ----------
alllive = {}
for kind, m in last["byma"].items():
    for sym, v in m.items():
        alllive.setdefault(sym, v)
HIST_KINDS = {"cedears", "stocks", "bonds"}
for kind, syms in cfg.get("byma", {}).items():
    for sym in syms:
        path = D / "hist" / f"{sym}.json"
        cur = load(path, {})
        n0 = len(cur)
        rows = None
        if kind in HIST_KINDS:
            if time.time() - T0 < BUDGET:
                try:
                    rows = get(f"https://data912.com/historical/{kind}/{sym}", tries=2, timeout=25)
                except Exception as e:
                    rows = e
            else:
                rows = "sin tiempo en esta corrida"
            if isinstance(rows, list) and rows:
                for r in rows:
                    d = norm_date(pick(r, "date", "fecha", "d"))
                    c = num(pick(r, "c", "close", "cierre"))
                    if d and c and c > 0 and d >= DESDE:
                        cur[d] = c
                fechas = sorted(norm_date(pick(r, "date")) or "" for r in rows)
                status["ok"].append(f"hist {sym}: {len(rows)} ruedas en la fuente ({fechas[0]} a {fechas[-1]}), {len(cur)} guardadas (+{len(cur) - n0})")
            else:
                status["errors"].append(f"hist {sym}: data912 no tiene historial ({str(rows)[:80]})")
        if True:
            # respaldo: Yahoo Finance tiene los CEDEARs y bonos de BYMA como <TICKER>.BA (completa lo que falte, no pisa data912)
            if not (isinstance(rows, list) and len(rows) > 300) and time.time() - T0 < BUDGET:
                try:
                    yb = yahoo(sym + ".BA", P1, P2)
                    n1 = len(cur)
                    for d, c in yb.items():
                        if d >= DESDE and d not in cur and c > 0:
                            cur[d] = c
                    status["ok"].append(f"hist {sym}: Yahoo {sym}.BA {len(yb)} ruedas (+{len(cur) - n1})")
                except Exception as e:
                    status["errors"].append(f"hist {sym}: Yahoo {sym}.BA tampoco ({str(e)[:120]})")
        # el último precio en vivo también suma al historial (así crece aunque no haya endpoint histórico)
        lv = alllive.get(sym)
        if lv and (LIVE_OVERWRITE or LIVE_DATE not in cur):
            cur[LIVE_DATE] = lv[0]
        elif not lv:
            status["errors"].append(f"live {sym}: no figura en los paneles de BYMA de data912")
        if cur:
            save(path, cur)
        time.sleep(0.7)

# ---------- 2b. Alias: tickers anteriores del mismo activo ----------
for sym, olds in (cfg.get("alias") or {}).items():
    path = D / "hist" / f"{sym}.json"
    cur = load(path, {})
    n0 = len(cur)
    for old in olds:
        try:
            rows = get(f"https://data912.com/historical/cedears/{old}", tries=2, timeout=25)
            got = {norm_date(pick(r, "date")): num(pick(r, "c", "close")) for r in rows} if isinstance(rows, list) else {}
        except Exception:
            got = {}
        if not got:
            try:
                got = yahoo(old + ".BA", P1, P2)
            except Exception as e:
                status["errors"].append(f"alias {old}: {str(e)[:120]}")
        first_new = min(cur) if cur else "9999"
        for d, c in got.items():
            if d and c and c > 0 and d >= DESDE and d < first_new:
                cur[d] = c
    if cur:
        save(path, cur)
    status["ok"].append(f"alias {sym}: +{len(cur) - n0} ruedas de {', '.join(olds)}")

# ---------- 3. EE.UU. (Yahoo Finance) ----------
for sym in cfg.get("usa", []):
    path = D / "us" / f"{sym}.json"
    cur = load(path, {})
    try:
        n0 = len(cur)
        tot = sym in ("SPY", "ACWI", "AGG", "GLD")  # benchmarks: rendimiento total (dividendos reinvertidos); el resto, cierre real
        cur = yahoo(sym, P1, P2, total=tot) if tot else dict(cur, **yahoo(sym, P1, P2))
        save(path, cur)
        status["ok"].append(f"us {sym}: {len(cur)} (+{len(cur) - n0})")
    except Exception as e:
        status["errors"].append(f"us {sym}: {e}")
    time.sleep(0.5)

# ---------- 3b. Activo de origen de cada CEDEAR (Yahoo, cierre ajustado por splits, sin dividendos) ----------
# La app muestra los precios de los CEDEARs como el precio del activo de origen en US$ (para comparar con cualquier
# gráfico de EE.UU.); el valor y el resultado siguen saliendo del precio del CEDEAR en pesos.
def yahoo_sym(u):
    return str(u).strip().upper().replace(".", "-").replace("/", "-")


ced_list = list(cfg.get("byma", {}).get("cedears", []))
ced_set = set(ced_list)
omap = dict(cfg.get("origen") or {})
for aid, a in _assets.items():  # el subyacente cargado en la app manda
    if a.get("type") in ("cedear", "cedear_etf") and a.get("underlying") and not a.get("mergeInto"):
        omap[aid] = a["underlying"]
ORIGEN = {}  # símbolo de BYMA -> símbolo de Yahoo
for sym in ced_list:
    base = sym[:-1] if sym[-1:] in ("D", "C") and sym[:-1] in ced_set else None
    if base:  # especie en dólares del mismo CEDEAR (RIOD, QQQC): mismo origen
        ORIGEN[sym] = yahoo_sym(omap.get(base, base))
    else:
        ORIGEN[sym] = yahoo_sym(omap.get(sym, sym))
for usym in sorted(set(ORIGEN.values())):
    path = D / "origen" / f"{usym}.json"
    cur = load(path, {})
    try:
        n0 = len(cur)
        got = yahoo(usym, P1, P2)  # cierre ajustado por splits: se reemplaza entero (un split nuevo cambia el pasado)
        if got:
            cur = got
            save(path, cur)
        status["ok"].append(f"origen {usym}: {len(cur)} ({len(cur) - n0:+d})")
    except Exception as e:
        status["errors"].append(f"origen {usym}: {str(e)[:160]}")
    time.sleep(0.4)

# ---------- 4. Dólar MEP y CCL (argentinadatos) ----------
fx = load(D / "fx.json", {"mep": {}, "ccl": {}})
for key, casa in (("mep", "bolsa"), ("ccl", "contadoconliqui")):
    try:
        rows = get(f"https://api.argentinadatos.com/v1/cotizaciones/dolares/{casa}")
        status["samples"]["fx_" + key] = rows[-2:] if isinstance(rows, list) else str(rows)[:300]
        n0 = len(fx[key])
        for r in rows:
            d = norm_date(pick(r, "fecha", "date"))
            v = num(pick(r, "venta", "sell"))
            if d and v and d >= DESDE:
                fx[key][d] = v
        status["ok"].append(f"fx {key}: {len(fx[key])} (+{len(fx[key]) - n0})")
    except Exception as e:
        status["errors"].append(f"fx {key}: {e}")
fx["src"] = "argentinadatos (venta)"
save(D / "fx.json", fx)

# ---------- 4b. Cambios de ratio de los CEDEARs (ver scripts/ratios.py) ----------
sys.path.insert(0, str(R / "scripts"))
import ratios  # noqa: E402
ADJ = {}
for sym, usym in ORIGEN.items():
    ced = load(D / "hist" / f"{sym}.json", {})
    us = load(D / "origen" / f"{usym}.json", {})
    if not ced or not us:
        continue
    if sym.endswith("C") and sym[:-1] in ced_set:
        fxf = lambda d: 1.0  # noqa: E731  (cable: ya está en dólares)
    elif sym.endswith("D") and sym[:-1] in ced_set:
        fxf = lambda d: (lambda c, m: c / m if c and m else None)(ratios.nearest_fx(fx["ccl"], d), ratios.nearest_fx(fx["mep"], d))  # noqa: E731
    else:
        fxf = lambda d: ratios.nearest_fx(fx["ccl"], d)  # noqa: E731
    found = ratios.detect(ratios.implied(ced, us, fxf))
    if found:
        ADJ[sym] = found
        status["ok"].append(f"ratio {sym}: " + ", ".join(f"{d} ÷{k}" for d, k in found))

status["finishedAt"] = datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"
save(D / "status.json", status)

# ---------- 5. Paquete único para la app web (una sola descarga) ----------
try:
    last_now = load(D / "last.json", {})
    live = {}
    for kind, m in (last_now.get("byma") or {}).items():
        for sym, v in m.items():
            live.setdefault(sym, v)
    bundle = {
        "asOf": last_now.get("asOf"), "updatedAt": status["finishedAt"], "src": "data912 / Yahoo Finance / argentinadatos",
        "live": live,
        "hist": {f.stem: load(f, {}) for f in sorted((D / "hist").glob("*.json"))},
        "us": {f.stem: load(f, {}) for f in sorted((D / "us").glob("*.json"))},
        "liveDate": LIVE_DATE,
        "origen": ORIGEN,
        "px": {f.stem: load(f, {}) for f in sorted((D / "origen").glob("*.json")) if f.stem in set(ORIGEN.values())},
        "adj": ADJ,
        "fx": {"mep": fx.get("mep", {}), "ccl": fx.get("ccl", {})},
        "errors": status["errors"][:50],
    }
    save(D / "bundle.json", bundle)
except Exception as e:
    print("bundle:", e)
print(json.dumps({"ok": len(status["ok"]), "errors": status["errors"]}, ensure_ascii=False, indent=1))
