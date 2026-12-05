"""Base de datos (SQLite) + importador de la matriz de equipos."""
import os, re, sqlite3
import openpyxl

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "data", "ordenes.db")
MATRIZ = os.path.join(BASE, "data", "matriz_equipos.xlsx")
if not os.path.exists(MATRIZ):   # sin la matriz real (no versionada) se usa la matriz DEMO del repo
    MATRIZ = os.path.join(BASE, "data", "matriz_demo.xlsx")

SCHEMA = """
CREATE TABLE IF NOT EXISTS equipos(
  serial TEXT PRIMARY KEY, tipo TEXT NOT NULL, area TEXT NOT NULL, linea TEXT,
  grupo TEXT, activo INTEGER DEFAULT 1, revisar INTEGER DEFAULT 0, nota TEXT);
CREATE TABLE IF NOT EXISTS grupos(area TEXT, grupo TEXT, en_panel INTEGER DEFAULT 1, PRIMARY KEY(area,grupo));
CREATE TABLE IF NOT EXISTS tecnicos(id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT UNIQUE NOT NULL, activo INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS ordenes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, folio TEXT UNIQUE NOT NULL, prioridad TEXT, actividad TEXT NOT NULL,
  area TEXT NOT NULL, linea TEXT, equipo TEXT REFERENCES equipos(serial), equipo_texto TEXT,
  solicitante TEXT, tecnico_id INTEGER REFERENCES tecnicos(id),
  t_solicitud TEXT NOT NULL, t_recibo_ot TEXT, t_inicio TEXT, t_fin TEXT NOT NULL, t_recibo_trabajo TEXT,
  tm_papel REAL, categoria_falla TEXT, descripcion TEXT, reporte TEXT, causa TEXT,
  creado TEXT DEFAULT CURRENT_TIMESTAMP, turno TEXT, fecha_op TEXT);
CREATE INDEX IF NOT EXISTS ix_ord_fecha ON ordenes(t_solicitud);
CREATE TABLE IF NOT EXISTS pm_plan(
  id INTEGER PRIMARY KEY AUTOINCREMENT, equipo TEXT NOT NULL REFERENCES equipos(serial),
  periodo TEXT NOT NULL, fecha_prog TEXT, fecha_real TEXT, folio TEXT);
CREATE TABLE IF NOT EXISTS feriados(fecha TEXT PRIMARY KEY, nota TEXT);
CREATE TABLE IF NOT EXISTS config(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS lideres(id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL, area TEXT NOT NULL, linea TEXT, activo INTEGER DEFAULT 1, UNIQUE(area,linea));
CREATE TABLE IF NOT EXISTS tickets(
  id INTEGER PRIMARY KEY AUTOINCREMENT, folio TEXT UNIQUE NOT NULL, estado TEXT NOT NULL DEFAULT 'abierto',
  area TEXT NOT NULL, linea TEXT, equipo TEXT, sintoma TEXT, descripcion TEXT, lider TEXT,
  t_aviso TEXT NOT NULL, t_acepta TEXT, t_cierre TEXT, tecnico_id INTEGER REFERENCES tecnicos(id),
  actividad TEXT, categoria_falla TEXT, solucion TEXT, orden_id INTEGER, motivo_cancel TEXT);
CREATE INDEX IF NOT EXISTS ix_tk_estado ON tickets(estado);
CREATE TABLE IF NOT EXISTS presencia(id INTEGER PRIMARY KEY AUTOINCREMENT, tecnico_id INTEGER NOT NULL REFERENCES tecnicos(id), t_ini TEXT NOT NULL, t_fin TEXT);
CREATE TABLE IF NOT EXISTS bitacora(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT DEFAULT CURRENT_TIMESTAMP, tabla TEXT, clave TEXT, accion TEXT, cambios TEXT);
"""

# Tecnicos de ejemplo (se editan en la pantalla Tecnicos)
TECNICOS = [f"Técnico {i}" for i in range(1, 15)]

SIN_DATO = "Sin dato"

DEFAULTS = {
    "turno1_ini": "07:00",     # inicio turno 1 (Dia) 7:00-19:00
    "turno2_ini": "19:00",     # inicio turno 2 (Noche) 19:00-7:00
    "dias_lab": "0,1,2,3,4,5,6",  # dias que se laboran (0=lun ... 6=dom)
    "resp_meta": "5",          # respuesta "inmediata": aviso -> aceptar, en minutos (verde hasta aqui)
    "resp_rojo": "15",         # a partir de aqui el aviso se marca en rojo en el panel
    "un_ticket": "1",          # 1 = un tecnico atiende un ticket a la vez
    "turno_horas": "13",       # una entrada a turno vence sola despues de estas horas
    "folio_sig": "1",          # contador de folios del sistema
    "jornada_min": "1300",     # minutos programados por dia (1300 min en todas las areas)
    "mant_t": "15",            # mantenibilidad = % de reparaciones cerradas en <= t minutos
    "meta_mtbf": "5", "meta_mttr": "15", "meta_disp": "98", "meta_mant": "95", "meta_dt": "1.5",
    "act_incluidas": "Mtto. Correctivo,Set-Up,Ajuste,Servicio General,Otra",  # cuentan como tiempo muerto
}
ACTIVIDADES = ["Mtto. Correctivo", "Mtto. Preventivo", "Set-Up", "Ajuste", "Servicio General", "Otra"]
CATEGORIAS = ["", "Ajuste-Calibracion", "Setup", "Mecanica", "Electrica", "Desgaste", "Neumatica", "Otra"]
PRIORIDADES = ["Alta", "Media", "Baja"]

# (area, tipo) -> (grupo KPI, en_panel). Categorias de equipos para el KPI.
GRUPO_MAP = {
    ("Ensamble Final", "Crimpadora"): "Crimpadora", ("Ensamble Final", "Pot"): "Pot",
    ("Ensamble Final", "Prueba eléctrica (óhmetros)"): "Probador Eléctrico",
    ("Arnés", "Prueba eléctrica (Dynalab)"): "Probador Eléctrico",
    ("Arnés", "Encintadora"): "Máquina TESA", ("Arnés", "Cautín eléctrico"): "Cautín Elec.",
    ("Preparativos", "Crimpadora"): "Crimping Machine",
    ("Preparativos", "Cortadora de cintas"): "Cortadora de Cintas",
    ("Preparativos", "Cortador de tubo corrugado"): "Cortadora de Tubos", ("Preparativos", "Cortador de tubo PVC"): "Cortadora de Tubos",
    ("Preparativos", "Laminadora"): "Laminadora de Cintas", ("Preparativos", "Cautín eléctrico"): "Cautín Elec.",
}
PANEL = {
    "Ensamble Final": ["Crimpadora", "Pot", "Probador Eléctrico"],
    "Arnés": ["Probador Eléctrico", "Máquina TESA", "Cautín Elec."],
    "Preparativos": ["Crimping Machine", "Cortadora de Cintas", "Cortadora de Tubos", "Laminadora de Cintas", "Cautín Elec."],
    # areas independientes (la matriz las separa)
    "Cortadoras": ["Tablero de ensamble", "Máquina cortadora"],
    "Crimpadoras Automáticas": ["Crimpadora automática"],
    "Bordadoras": ["Bobina", "Embobinadora", "Presión de aire", "Cámara láser de inspección"],
}
PANEL_AREAS = list(PANEL)


def areas_kpi():
    """Areas que se miden: primero las del panel original, luego cualquier otra que exista en equipos u ordenes."""
    out = list(PANEL)
    with conn() as c:
        for q in ("SELECT DISTINCT area FROM grupos", "SELECT DISTINCT area FROM equipos", "SELECT DISTINCT area FROM ordenes"):
            for r in c.execute(q + " ORDER BY 1"):
                if r[0] and r[0] not in out:
                    out.append(r[0])
    return out

SECCION_AREA = {"ARNES": "Arnés", "ENSAMBLE": "Ensamble Final", "PREPARATIVOS": "Preparativos",
                "BORDADORAS": "Bordadoras", "CORTADORAS": "Cortadoras", "CRIMPADORAS AUTOMATICAS": "Crimpadoras Automáticas"}
# etiqueta de la matriz -> tipo limpio
TIPO_FIX = [("crimpadoras automaticas", "Crimpadora automática"), ("crimpadora", "Crimpadora"), ("aplicador", "Aplicador"),
            ("caut", "Cautín eléctrico"), ("pistola", "Pistola de calor"), ("encintadora", "Encintadora"),
            ("dynalab", "Prueba eléctrica (Dynalab)"), ("ohom", "Prueba eléctrica (óhmetros)"), ("pot", "Pot"),
            ("remachadora", "Remachadora"), ("corrugado", "Cortador de tubo corrugado"), ("pvc", "Cortador de tubo PVC"),
            ("colocador", "Colocador de cinta aislante"), ("cortadora de cintas", "Cortadora de cintas"),
            ("desforre", "Máquina de desforre"), ("laminadora", "Laminadora"), ("embobinadora", "Embobinadora"), ("bobina", "Bobina"),
            ("presion", "Presión de aire"), ("camara", "Cámara láser de inspección"),
            ("tablero", "Tablero de ensamble"), ("maquina cortadora", "Máquina cortadora")]
# prefijo del serial -> palabra que debe contener la etiqueta del tipo (deteccion de seriales copiados de otro equipo)
PREFIJO_OK = {"CRM": "crimpadora", "APL": "aplicador", "CAU": "caut", "PIC": "pistola", "MET": "encintadora", "PVD": "dynalab",
              "POT": "pot", "FPE": "ohom", "REM": "remachadora", "CK": "corrugado", "KOD": "pvc", "CS": "colocador",
              "CDC": "cortadora de cintas", "DE": "desforre", "LM": "laminadora", "BOB": "bobina", "EMB": "embobinadora",
              "ELB": "camara", "TRI": "tablero", "CT": "maquina cortadora", "CAT": "crimpadora"}

# Equipos que NO existen fisicamente: serial -> motivo. Se dan de baja de la base.
BAJAS = {}
# Reasignacion de ordenes ya capturadas cuando un serial repetido se separo en dos equipos:
# (serial viejo, area, linea de la orden) -> serial nuevo. Cada orden guarda su linea, por eso se puede separar sola.
REASIGNAR = []


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    first = not os.path.exists(DB_PATH)
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(ordenes)")}
        for col in ("turno", "fecha_op"):
            if col not in cols:
                c.execute(f"ALTER TABLE ordenes ADD COLUMN {col} TEXT")
        if "ticket_id" not in cols:
            c.execute("ALTER TABLE ordenes ADD COLUMN ticket_id INTEGER")
        for k, v in DEFAULTS.items():
            c.execute("INSERT OR IGNORE INTO config VALUES(?,?)", (k, v))
        for t in TECNICOS:
            c.execute("INSERT OR IGNORE INTO tecnicos(nombre) VALUES(?)", (t,))
        for a, gs in PANEL.items():
            for g in gs:
                c.execute("INSERT OR IGNORE INTO grupos VALUES(?,?,1)", (a, g))
    with conn() as c:
        # migracion: las crimpadoras automaticas eran parte de Preparativos; ahora son un area independiente
        c.execute("UPDATE ordenes SET area='Crimpadoras Automáticas' WHERE equipo IN (SELECT serial FROM equipos WHERE tipo='Crimpadora automática')")
        c.execute("UPDATE equipos SET area='Crimpadoras Automáticas', grupo='Crimpadora automática' WHERE tipo='Crimpadora automática' AND area='Preparativos'")
    sincronizar_matriz()
    sembrar_lideres()


# ---- Tickets: sintomas rapidos por tipo de equipo y lideres de ejemplo ----
GENERAL = ["No arranca", "Atoro de material", "Falla de calidad", "Sensor no detecta", "Presión de aire baja", "Ruido anormal"]
SINTOMAS = [
    ("crimpadora", ["No arranca", "Crimpado fuera de altura", "Terminal atorada", "Aplicador desgastado", "Cuchilla desgastada", "Sensor no detecta"]),
    ("aplicador", ["Terminal atorada", "Aplicador desgastado", "Crimpado fuera de altura", "Ajuste de altura"]),
    ("caut", ["No calienta", "Punta dañada", "Temperatura inestable", "Cable dañado"]),
    ("pistola", ["No calienta", "No sopla aire", "Se apaga sola", "Cable dañado"]),
    ("prueba", ["Falla en prueba eléctrica", "Falso contacto", "Pantalla sin respuesta", "Fixture dañado", "No arranca"]),
    ("remachadora", ["No arranca", "Atoro de remaches", "Remache mal formado", "Presión de aire baja", "Sensor no detecta"]),
    ("encintadora", ["No arranca", "Se rompe la cinta", "Cinta mal alineada", "Motor no gira", "Sensor no detecta"]),
    ("cortador", ["No corta", "Corte fuera de medida", "Cuchilla desgastada", "Atoro de material", "No arranca"]),
    ("cortadora", ["No corta", "Corte fuera de medida", "Cuchilla desgastada", "Atoro de material", "No arranca"]),
    ("bobina", ["No arranca", "Se rompe el hilo", "Atoro", "Sensor no detecta"]),
    ("embobinadora", ["No arranca", "Se rompe el hilo", "Atoro", "Sensor no detecta"]),
    ("desforre", ["No pela bien", "Cuchilla desgastada", "Atoro de cable", "No arranca"]),
]


def sintomas_para(tipo):
    t = (tipo or "").lower().replace("í", "i").replace("é", "e").replace("á", "a").replace("ó", "o")
    for k, v in SINTOMAS:
        if k.replace("í", "i") in t:
            return v
    return GENERAL


_NOM = ["Carlos", "Luis", "Jorge", "Miguel", "Ricardo", "Fernando", "Roberto", "Alejandro", "Daniel", "Sergio", "Héctor", "Raúl", "Oscar", "Andrés", "Mario",
        "María", "Laura", "Patricia", "Claudia", "Verónica", "Gabriela", "Alicia", "Sandra", "Lorena", "Karla", "Diana", "Silvia", "Rocío", "Elena", "Norma"]
_APE = ["Ramírez", "Hernández", "García", "Martínez", "López", "González", "Rodríguez", "Pérez", "Sánchez", "Flores", "Treviño", "Garza", "Cavazos", "Salinas",
        "Villarreal", "Guerra", "Cantú", "Montemayor", "Elizondo", "Leal", "Ibarra", "Medina", "Castillo", "Rangel", "Zúñiga"]


def sembrar_lideres():
    """Un lider por linea (nombres de ejemplo al azar; se sustituyen en la pantalla Lideres). Solo si la tabla esta vacia."""
    import random
    with conn() as c:
        if c.execute("SELECT 1 FROM lideres LIMIT 1").fetchone():
            return
        lineas = c.execute("SELECT DISTINCT area, linea FROM equipos WHERE linea IS NOT NULL AND linea<>'' ORDER BY area, CAST(linea AS INTEGER)").fetchall()
        rnd = random.Random(2026)
        usados = set()
        for r in lineas:
            while True:
                n = f"{rnd.choice(_NOM)} {rnd.choice(_APE)}"
                if n not in usados:
                    usados.add(n)
                    break
            c.execute("INSERT OR IGNORE INTO lideres(nombre,area,linea) VALUES(?,?,?)", (n, r["area"], r["linea"]))


def log(c, tabla, clave, accion, antes=None, despues=None):
    """Registra cambios. En UPDATE guarda solo los campos que cambiaron (antes -> despues)."""
    import json
    if accion == "EDITAR" and antes is not None and despues is not None:
        cam = {k: [antes.get(k), despues.get(k)] for k in despues if str(antes.get(k) or "") != str(despues.get(k) or "")}
        if not cam:
            return
    else:
        cam = antes or despues or {}
    c.execute("INSERT INTO bitacora(tabla,clave,accion,cambios) VALUES(?,?,?,?)",
              (tabla, str(clave), accion, json.dumps(cam, ensure_ascii=False, default=str)))


def siguiente_folio(c):
    """Folio consecutivo del sistema (no se reutiliza aunque se borre una orden)."""
    n = int(c.execute("SELECT v FROM config WHERE k='folio_sig'").fetchone()[0])
    c.execute("UPDATE config SET v=? WHERE k='folio_sig'", (str(n + 1),))
    return f"{n:05d}"


def get_config():
    with conn() as c:
        return {r["k"]: r["v"] for r in c.execute("SELECT k,v FROM config")}


def _tipo(label):
    l = (label or "").lower().replace("é", "e").replace("á", "a").replace("ó", "o").replace("í", "i")
    for k, t in TIPO_FIX:
        if k in l:
            return t, k
    return (label or "").strip(), l


def sincronizar_matriz():
    """Carga la matriz al crear la base y cada vez que el archivo de la matriz cambia.
    Agrega equipos nuevos y corrige area/linea/tipo de los existentes segun la matriz; reasigna ordenes de seriales separados y da de baja los que no existen. Todo queda en la Bitacora."""
    import hashlib
    if not os.path.exists(MATRIZ):
        return
    h = hashlib.md5(open(MATRIZ, "rb").read()).hexdigest()
    with conn() as c:
        r = c.execute("SELECT v FROM config WHERE k='matriz_hash'").fetchone()
        if r and r[0] == h:
            return
    importar_matriz()
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO config VALUES('matriz_hash',?)", (h,))


def importar_matriz(path=None):
    """Lee la matriz y carga equipos. Devuelve lista de avisos (seriales repetidos / sospechosos)."""
    wb = openpyxl.load_workbook(path or MATRIZ, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    area, hdr, vistos, avisos, auto = None, None, {}, [], False
    out, cambios = {}, []
    for r in rows:
        a = (str(r[0]) if r[0] else "").strip()
        if a.upper().startswith("MTTO. REVISION DE EQUIPOS"):
            sec = a.upper().replace("MTTO. REVISION DE EQUIPOS", "").strip()
            area, hdr, auto = SECCION_AREA.get(sec, sec.title()), None, sec.startswith("CRIMPADORAS AUTOM")
            continue
        if a.upper() == "EQUIPOS":
            hdr = r
            continue
        if not a or hdr is None or area is None:
            continue
        tipo, clave = _tipo(a)
        if auto:
            tipo, clave = "Crimpadora automática", "crimpadora"
        for j in range(1, len(r)):
            cel = r[j]
            if not cel or str(cel).strip().upper() == "N/A":
                continue
            lin = re.sub(r"[^0-9]", "", str(hdr[j] or "")) or str(hdr[j] or "").strip()
            for s in re.findall(r"EHD-[A-Z]*-?\d+", str(cel)):
                nota = ""
                m = re.match(r"^EHD-([A-Z]+)-\d+$", s)
                if m and m.group(1) in PREFIJO_OK and PREFIJO_OK[m.group(1)] not in clave:
                    nota = f"Serial {m.group(1)} no corresponde al tipo '{tipo}' (revisar)"
                if s in out:
                    prev = out[s]
                    avisos.append(f"{s}: ya cargado como {prev['tipo']} / {prev['area']} L{prev['linea']}; repetido en {tipo} / {area} L{lin}")
                    prev["nota"] = (prev["nota"] + "; " if prev["nota"] else "") + f"Repetido en {area} L{lin} ({tipo})"
                    prev["revisar"] = 1
                    continue
                if nota:
                    avisos.append(f"{s}: {nota} — en {area} L{lin}")
                out[s] = dict(serial=s, tipo=tipo, area=area, linea=lin, nota=nota, revisar=1 if nota else 0)
    prov = {}   # serial provisional -> nota (hoja 'Cambios' de la matriz corregida)
    if "Cambios" in wb.sheetnames:
        for r in wb["Cambios"].iter_rows(min_row=2, values_only=True):
            if r and r[4]:
                prov[str(r[4]).strip()] = f"PROVISIONAL: antes {r[3]} ({r[5]}). Pegar etiqueta física y quitar 'Revisar'."
    with conn() as c:
        for e in out.values():
            g = GRUPO_MAP.get((e["area"], e["tipo"]), e["tipo"])
            if e["serial"] in prov:
                e["nota"], e["revisar"] = prov[e["serial"]], 1
            c.execute("INSERT OR IGNORE INTO equipos(serial,tipo,area,linea,grupo,revisar,nota) VALUES(?,?,?,?,?,?,?)",
                      (e["serial"], e["tipo"], e["area"], e["linea"], g, e["revisar"], e["nota"]))
            # la matriz manda: si el equipo ya existia con otra area/linea/tipo, se corrige
            ex = c.execute("SELECT area,linea,tipo FROM equipos WHERE serial=?", (e["serial"],)).fetchone()
            if ex and (ex["area"] != e["area"] or str(ex["linea"] or "") != e["linea"] or ex["tipo"] != e["tipo"]):
                c.execute("UPDATE equipos SET area=?,linea=?,tipo=?,grupo=? WHERE serial=?",
                          (e["area"], e["linea"], e["tipo"], g, e["serial"]))
                cambios.append({"equipo": e["serial"], "antes": f'{ex["area"]} L{ex["linea"]} {ex["tipo"]}',
                                "despues": f'{e["area"]} L{e["linea"]} {e["tipo"]}'})
            # limpia avisos automaticos que ya no aplican (no toca notas escritas a mano)
            if e["serial"] not in prov and not e["nota"]:
                c.execute("UPDATE equipos SET revisar=0, nota='' WHERE serial=? AND (nota LIKE 'Repetido%' OR nota LIKE 'Serial %')", (e["serial"],))
        # equipos erroneos de una matriz anterior (serial de otro tipo) que ya no estan en la matriz corregida
        for r in c.execute("SELECT serial FROM equipos WHERE nota LIKE 'Serial %no corresponde%' OR nota LIKE 'PROVISIONAL:%'").fetchall():
            if r["serial"] not in out:
                if c.execute("SELECT 1 FROM ordenes WHERE equipo=?", (r["serial"],)).fetchone():
                    c.execute("UPDATE equipos SET activo=0 WHERE serial=?", (r["serial"],))
                else:
                    c.execute("DELETE FROM equipos WHERE serial=?", (r["serial"],))
        # reasignar ordenes de seriales que se separaron (cada orden guarda su linea)
        for viejo, area_o, lin_o, nuevo in REASIGNAR:
            if nuevo not in out:
                continue
            for o in c.execute("SELECT id,folio FROM ordenes WHERE equipo=? AND area=? AND TRIM(COALESCE(linea,''))=?",
                               (viejo, area_o, lin_o)).fetchall():
                c.execute("UPDATE ordenes SET equipo=? WHERE id=?", (nuevo, o["id"]))
                log(c, "ordenes", o["folio"], "EDITAR", {"equipo": viejo}, {"equipo": nuevo})
                cambios.append({"orden": o["folio"], "antes": viejo, "despues": nuevo})
        # bajas confirmadas
        for s, motivo in BAJAS.items():
            if s in out:
                continue
            if c.execute("SELECT 1 FROM equipos WHERE serial=?", (s,)).fetchone():
                if c.execute("SELECT 1 FROM ordenes WHERE equipo=?", (s,)).fetchone():
                    c.execute("UPDATE equipos SET activo=0, nota=? WHERE serial=?", ("BAJA: " + motivo, s))
                    cambios.append({"equipo": s, "baja": "desactivado (tiene ordenes)"})
                else:
                    c.execute("DELETE FROM equipos WHERE serial=?", (s,))
                    cambios.append({"equipo": s, "baja": "eliminado"})
        if cambios:
            log(c, "equipos", "matriz", "SYNC", None, {"cambios": cambios})
    return avisos
