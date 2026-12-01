#!/usr/bin/env python3
"""Cliente mínimo de Firestore por REST para las tareas de Cartera JM (Analista y GitHub Actions).
Entra con un usuario de correo y contraseña de Firebase (el usuario "analista", con permisos limitados
por las reglas de Firestore) y traduce entre JSON común y los valores tipados de Firestore.

Variables de entorno: FS_API_KEY (clave web pública de Firebase), FS_PROJECT, FS_EMAIL, FS_PASSWORD,
FS_ROOT (por defecto carteras/jm).

Uso:
  fsrest.py pending                      → pedidos pendientes (jobs con status "pending"), JSON en stdout
  fsrest.py list <colección>             → todos los documentos de una colección {id: datos}
  fsrest.py get <colección/id>           → un documento
  fsrest.py set <colección/id> <archivo> → crea o reemplaza
  fsrest.py patch <colección/id> <archivo> → actualiza solo los campos del archivo
"""
import json, os, sys, urllib.request, urllib.parse

def env(k, d=None):
    v = os.environ.get(k, d)
    if v is None:
        sys.exit(f"Falta la variable {k}")
    return v

def http(method, url, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"Firestore {method} {url.split('?')[0]} → HTTP {e.code}: {e.read().decode()[:400]}")

def login():
    r = http("POST", "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=" + env("FS_API_KEY"),
             {"email": env("FS_EMAIL"), "password": env("FS_PASSWORD"), "returnSecureToken": True})
    return r["idToken"]

def base():
    return f"https://firestore.googleapis.com/v1/projects/{env('FS_PROJECT')}/databases/(default)/documents"

def root():
    return os.environ.get("FS_ROOT", "carteras/jm").strip("/")

def to_fs(v):
    if v is None: return {"nullValue": None}
    if isinstance(v, bool): return {"booleanValue": v}
    if isinstance(v, int) and abs(v) < 2 ** 53: return {"integerValue": str(v)}
    if isinstance(v, (int, float)): return {"doubleValue": float(v)}
    if isinstance(v, str): return {"stringValue": v}
    if isinstance(v, list): return {"arrayValue": {"values": [to_fs(x) for x in v]}}
    if isinstance(v, dict): return {"mapValue": {"fields": {k: to_fs(x) for k, x in v.items()}}}
    return {"stringValue": str(v)}

def from_fs(v):
    if "nullValue" in v: return None
    if "booleanValue" in v: return v["booleanValue"]
    if "integerValue" in v: return int(v["integerValue"])
    if "doubleValue" in v: return v["doubleValue"]
    if "stringValue" in v: return v["stringValue"]
    if "timestampValue" in v: return v["timestampValue"]
    if "arrayValue" in v: return [from_fs(x) for x in v["arrayValue"].get("values", [])]
    if "mapValue" in v: return {k: from_fs(x) for k, x in v["mapValue"].get("fields", {}).items()}
    return None

def doc_json(d):
    return {k: from_fs(x) for k, x in d.get("fields", {}).items()}

def list_coll(tok, coll):
    out, page = {}, None
    while True:
        url = f"{base()}/{root()}/{coll}?pageSize=300" + (f"&pageToken={page}" if page else "")
        r = http("GET", url, token=tok)
        for d in r.get("documents", []):
            out[d["name"].rsplit("/", 1)[1]] = doc_json(d)
        page = r.get("nextPageToken")
        if not page:
            return out

def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    tok = login()
    cmd = a[0]
    if cmd == "pending":
        jobs = list_coll(tok, "jobs")
        print(json.dumps({k: v for k, v in sorted(jobs.items(), key=lambda kv: kv[1].get("requestedAt", "")) if v.get("status") == "pending"}, ensure_ascii=False, indent=1))
    elif cmd == "list":
        print(json.dumps(list_coll(tok, a[1]), ensure_ascii=False, indent=1))
    elif cmd == "get":
        print(json.dumps(doc_json(http("GET", f"{base()}/{root()}/{a[1]}", token=tok)), ensure_ascii=False, indent=1))
    elif cmd in ("set", "patch"):
        data = json.loads(open(a[2], encoding="utf-8").read())
        body = {"fields": {k: to_fs(v) for k, v in data.items()}}
        url = f"{base()}/{root()}/{a[1]}"
        if cmd == "patch":
            url += "?" + "&".join("updateMask.fieldPaths=" + urllib.parse.quote(k) for k in data)
        r = http("PATCH", url, body, token=tok)
        print("ok", r.get("name", "").rsplit("/", 2)[-2:])
    else:
        sys.exit(__doc__)

if __name__ == "__main__":
    main()
