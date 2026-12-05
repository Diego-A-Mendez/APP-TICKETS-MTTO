"""Motor de metricas. Todas las reglas viven aqui y en la tabla config.

MODO 'area' (por defecto): CADA AREA SE MIDE COMO UN SOLO EQUIPO. Se ignora que equipo o linea fallo:
  dias        = dias laborables segun Configuracion (por defecto lun-dom, menos feriados), cortados a hoy
  programado  = dias * jornada_min                  (UN solo reloj por area, no n_equipos relojes)
  dt          = suma (t_fin - t_solicitud) de TODAS las OT del area, excepto Preventivo (config act_incluidas)
  n           = numero de OT (fallas) del area, con o sin serial
  MTTR (min)  = dt / n
  MTBF (h)    = (programado - dt) / 60 / n          (tiempo entre una falla del area y la siguiente)
  %Downtime   = dt / programado * 100               (= MTTR / (MTBF + MTTR) con MTBF y MTTR en las mismas unidades)
  Disp (%)    = 100 - %Downtime
  Mant (%)    = % de OT cerradas en <= mant_t minutos
  fallas/equipo = n / equipos activos del panel     (normaliza areas de distinto tamano)
La tabla por grupo del dashboard es solo diagnostico (cada grupo como 1 equipo).

MODOS anteriores (siguen disponibles en el selector, no borran nada):
  'flota'     programado = n_equipos_del_grupo * dias * jornada; panel = promedio simple de grupos (horas-maquina por falla)
  'categoria' 1 equipo por grupo ; panel = promedio simple de grupos; %Downtime = 100 - Disp panel
"""
import datetime as dt
from collections import defaultdict
from db import conn, get_config, PANEL, areas_kpi

FMT = "%Y-%m-%dT%H:%M"


def P(s):
    return dt.datetime.strptime(s[:16].replace(" ", "T"), FMT) if s else None


def minutos(a, b):
    return (P(b) - P(a)).total_seconds() / 60 if a and b else None


def dias_lab():
    """Dias de la semana que se laboran (0=lunes ... 6=domingo), de Configuracion."""
    try:
        v = {int(x) for x in str(get_config().get("dias_lab", "0,1,2,3,4,5,6")).split(",") if x.strip() != ""}
    except ValueError:
        v = set(range(7))
    return v or set(range(7))


def dias_habiles(ini, fin, feriados=()):
    d, n, lab = ini, 0, dias_lab()
    while d <= fin:
        if d.weekday() in lab and d.isoformat() not in feriados:
            n += 1
        d += dt.timedelta(days=1)
    return n


def turno_fecha(t_solicitud, cfg):
    """Turno (1 Día / 2 Noche) y fecha operativa. En turno 2 antes del inicio del turno 1 (madrugada),
    la fecha operativa es la del día anterior (el turno empezó ayer)."""
    d = P(t_solicitud)
    h1 = dt.datetime.strptime(cfg.get("turno1_ini", "07:00"), "%H:%M").time()
    h2 = dt.datetime.strptime(cfg.get("turno2_ini", "19:00"), "%H:%M").time()
    if h1 <= d.time() < h2:
        return "1 Día", d.date().isoformat()
    return "2 Noche", (d.date() - dt.timedelta(days=1) if d.time() < h1 else d.date()).isoformat()


def ordenes(ini, fin, area=None):
    q = """SELECT o.*, e.grupo, e.tipo, t.nombre AS tecnico FROM ordenes o
           LEFT JOIN equipos e ON e.serial=o.equipo LEFT JOIN tecnicos t ON t.id=o.tecnico_id
           WHERE COALESCE(o.fecha_op, date(o.t_solicitud)) BETWEEN ? AND ?"""
    a = [ini.isoformat(), fin.isoformat()]
    if area:
        q += " AND o.area=?"
        a.append(area)
    with conn() as c:
        rows = [dict(r) for r in c.execute(q + " ORDER BY o.t_solicitud", a)]
    for r in rows:
        r["tm"] = minutos(r["t_solicitud"], r["t_fin"])
        r["rep"] = minutos(r["t_inicio"] or r["t_solicitud"], r["t_fin"])
        r["resp"] = minutos(r["t_solicitud"], r["t_inicio"])
    return rows


def fecha_op(o):
    return o.get("fecha_op") or o["t_solicitud"][:10]


def habiles(rows, feriados):
    """Solo ordenes en dia laborable segun Configuracion (misma regla que el tiempo programado)."""
    lab = dias_lab()
    return [o for o in rows if dt.date.fromisoformat(fecha_op(o)).weekday() in lab and fecha_op(o) not in feriados]


def fuera_habiles(ini, fin):
    with conn() as c:
        fer = {r[0] for r in c.execute("SELECT fecha FROM feriados")}
    rows = ordenes(ini, fin)
    return [o for o in rows if o not in habiles(rows, fer)]


def calcular(ini, fin, area=None, modo="area"):
    cfg = get_config()
    jor, mant_t = float(cfg["jornada_min"]), float(cfg["mant_t"])
    incl = {x.strip() for x in cfg["act_incluidas"].split(",")} | {"Sin dato"}
    with conn() as c:
        fer = {r[0] for r in c.execute("SELECT fecha FROM feriados")}
        flota = defaultdict(int)
        for r in c.execute("SELECT area,grupo,COUNT(*) n FROM equipos WHERE activo=1 GROUP BY 1,2"):
            flota[(r["area"], r["grupo"])] = r["n"]
        panel = defaultdict(list)
        for r in c.execute("SELECT area,grupo FROM grupos WHERE en_panel=1"):
            panel[r["area"]].append(r["grupo"])
    dias = dias_habiles(ini, min(fin, dt.date.today()), fer)   # sin contar dias futuros (aun no hay datos)
    ords = [o for o in habiles(ordenes(ini, fin, area), fer) if o["actividad"] in incl and o["tm"] is not None]
    por = defaultdict(list)
    for o in ords:
        por[(o["area"], o["grupo"] or "Otro / sin serial")].append(o)
    areas = [area] if area else areas_kpi()
    res = {}
    for a in areas:
        grupos = list(dict.fromkeys(panel.get(a, []) + [g for (ar, g) in por if ar == a]))
        filas = []
        for g in grupos:
            lst = por.get((a, g), [])
            n = len(lst)
            d = sum(o["tm"] for o in lst)
            neq = flota.get((a, g), 0) if modo == "flota" else 1
            prog = neq * dias * jor
            f = dict(grupo=g, en_panel=g in panel.get(a, []), n=n, dt=d, neq=neq, prog=prog,
                     mttr=d / n if n else None,
                     mtbf=(prog - d) / 60 / n if n and prog else None,
                     disp=(prog - d) / prog * 100 if prog else None,
                     mant=100 * sum(1 for o in lst if o["tm"] <= mant_t) / n if n else None)
            filas.append(f)
        if modo == "area":
            lst_a = [o for (ar, _g), l in por.items() if ar == a for o in l]
            n_a, d_a, prog_a = len(lst_a), sum(o["tm"] for o in lst_a), dias * jor
            neq_a = sum(flota.get((a, g), 0) for g in panel.get(a, []))
            pan = dict(mtbf=(prog_a - d_a) / 60 / n_a if n_a and prog_a else None,
                       mttr=d_a / n_a if n_a else None,
                       pct_dt=100 * d_a / prog_a if prog_a else None,
                       disp=100 - 100 * d_a / prog_a if prog_a else None,
                       mant=100 * sum(1 for o in lst_a if o["tm"] <= mant_t) / n_a if n_a else None,
                       n=n_a, dt=d_a, neq=neq_a, f_eq=n_a / neq_a if neq_a else None)
            res[a] = dict(filas=filas, panel=pan, dias=dias)
            continue
        pf = [f for f in filas if f["en_panel"] and f["disp"] is not None]
        mean = lambda k: (sum(f[k] for f in pf if f[k] is not None) / len([f for f in pf if f[k] is not None])
                          if any(f[k] is not None for f in pf) else None)
        pan = {k: mean(k) for k in ("mtbf", "mttr", "disp", "mant")}
        pan["pct_dt"] = 100 - pan["disp"] if pan["disp"] is not None else None
        pan["n"] = sum(f["n"] for f in filas)
        pan["dt"] = sum(f["dt"] for f in filas)
        res[a] = dict(filas=filas, panel=pan, dias=dias)
    return res


def pareto(ini, fin, area, nivel="grupo"):
    """Pareto por grupo (o por serial). Cuenta minutos de tiempo muerto."""
    cfg = get_config()
    incl = {x.strip() for x in cfg["act_incluidas"].split(",")} | {"Sin dato"}
    acc = defaultdict(float)
    cnt = defaultdict(int)
    with conn() as c:
        fer = {r[0] for r in c.execute("SELECT fecha FROM feriados")}
    for o in habiles(ordenes(ini, fin, area), fer):
        if o["actividad"] not in incl or o["tm"] is None:
            continue
        k = (o["equipo"] if nivel == "equipo" and o["equipo"] else (o["grupo"] or o.get("equipo_texto") or "Otro / sin serial"))
        acc[k] += o["tm"]
        cnt[k] += 1
    tot = sum(acc.values()) or 1
    out, cum = [], 0
    for k, v in sorted(acc.items(), key=lambda kv: -kv[1]):
        cum += v
        out.append(dict(nombre=k, min=v, n=cnt[k], pct=v / tot * 100, acum=cum / tot * 100))
    return out


def top_equipos_linea(ini, fin, area, n=3):
    """Top n equipos (serial) por linea: minutos y ordenes. Ordenes sin serial no entran (se cuentan aparte)."""
    cfg = get_config()
    incl = {x.strip() for x in cfg["act_incluidas"].split(",")} | {"Sin dato"}
    with conn() as c:
        fer = {r[0] for r in c.execute("SELECT fecha FROM feriados")}
    por, tot, sin_serial = defaultdict(lambda: defaultdict(lambda: [0.0, 0, ""])), defaultdict(float), defaultdict(int)
    for o in habiles(ordenes(ini, fin, area), fer):
        if o["actividad"] not in incl or o["tm"] is None:
            continue
        ln = str(o["linea"]) if o["linea"] else "Sin línea"
        tot[ln] += o["tm"]
        if not o["equipo"]:
            sin_serial[ln] += 1
            continue
        e = por[ln][o["equipo"]]
        e[0] += o["tm"]; e[1] += 1; e[2] = o["tipo"] or ""
    out = []
    for ln in sorted(tot, key=lambda x: -tot[x]):
        tops = sorted(por[ln].items(), key=lambda kv: -kv[1][0])[:n]
        out.append(dict(linea=ln, total=tot[ln], sin_serial=sin_serial[ln],
                        top=[dict(serial=s, tipo=v[2], min=v[0], n=v[1], pct=v[0] / tot[ln] * 100 if tot[ln] else 0) for s, v in tops]))
    return out


def por_linea(ini, fin, area):
    """Que linea de cada area falla mas (minutos de tiempo muerto, dias habiles)."""
    cfg = get_config()
    incl = {x.strip() for x in cfg["act_incluidas"].split(",")} | {"Sin dato"}
    with conn() as c:
        fer = {r[0] for r in c.execute("SELECT fecha FROM feriados")}
        nl = {str(r["linea"]): r["n"] for r in c.execute("SELECT linea,COUNT(*) n FROM equipos WHERE area=? AND activo=1 GROUP BY linea", (area,))}
    acc, cnt = defaultdict(float), defaultdict(int)
    for o in habiles(ordenes(ini, fin, area), fer):
        if o["actividad"] not in incl or o["tm"] is None:
            continue
        k = str(o["linea"]) if o["linea"] else "Sin línea"
        acc[k] += o["tm"]; cnt[k] += 1
    tot = sum(acc.values()) or 1
    out, cum = [], 0
    for k, v in sorted(acc.items(), key=lambda kv: -kv[1]):
        cum += v
        out.append(dict(linea=k, n=cnt[k], min=v, pct=v / tot * 100, acum=cum / tot * 100, equipos=nl.get(k)))
    return out


def mensual(ini, fin, area, modo="area"):
    """%Downtime y KPIs por mes calendario dentro del periodo."""
    out, d = [], dt.date(ini.year, ini.month, 1)
    while d <= fin:
        nxt = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        a, b = max(d, ini), min(nxt - dt.timedelta(days=1), fin)
        out.append((d.strftime("%Y-%m"), calcular(a, b, area, modo)[area]["panel"]))
        d = nxt
    return out


def faltantes(o):
    """Campos que la orden no trae. Equipo fuera de matriz (con texto) cuenta como identificado."""
    f = []
    if not o.get("linea"):
        f.append("línea")
    if not o.get("equipo") and not (o.get("equipo_texto") or "").strip():
        f.append("equipo")
    if not o.get("actividad") or o["actividad"] == "Sin dato":
        f.append("actividad")
    return f


def incompletas(ini, fin):
    """Metrica de calidad de captura: ordenes recibidas sin informacion completa, por area."""
    acc = defaultdict(lambda: dict(total=0, incompletas=0, sin_linea=0, sin_equipo=0, sin_actividad=0, min_tm=0.0))
    for o in ordenes(ini, fin):
        a = acc[o["area"]]
        a["total"] += 1
        fl = faltantes(o)
        if fl:
            a["incompletas"] += 1
            a["sin_linea"] += "línea" in fl
            a["sin_equipo"] += "equipo" in fl
            a["sin_actividad"] += "actividad" in fl
            a["min_tm"] += o["tm"] or 0
    return {a: dict(v, pct=100 * v["incompletas"] / v["total"] if v["total"] else 0) for a, v in sorted(acc.items())}


def horas_tecnico(ini, fin):
    acc = defaultdict(lambda: dict(n=0, h=0.0, resp=[], por_act=defaultdict(float)))
    for o in ordenes(ini, fin):
        t = o["tecnico"] or "(sin técnico)"
        a = acc[t]
        a["n"] += 1
        if o["rep"] is not None:
            a["h"] += o["rep"] / 60
            a["por_act"][o["actividad"]] += o["rep"] / 60
        if o["resp"] is not None:
            a["resp"].append(o["resp"])
    return [dict(tecnico=t, n=v["n"], horas=v["h"], resp=sum(v["resp"]) / len(v["resp"]) if v["resp"] else None,
                 por_act=dict(v["por_act"])) for t, v in sorted(acc.items(), key=lambda kv: -kv[1]["h"])]


def pm_cumplimiento(ini, fin):
    with conn() as c:
        rows = c.execute("""SELECT p.*, e.area, e.tipo FROM pm_plan p JOIN equipos e ON e.serial=p.equipo
                            WHERE p.periodo BETWEEN ? AND ?""", (ini.strftime("%Y-%m"), fin.strftime("%Y-%m"))).fetchall()
    res = defaultdict(lambda: [0, 0])
    for r in rows:
        k = (r["periodo"], r["area"])
        res[k][0] += 1
        res[k][1] += 1 if r["fecha_real"] else 0
    return [dict(periodo=p, area=a, prog=v[0], cumplidos=v[1], pct=100 * v[1] / v[0]) for (p, a), v in sorted(res.items())]


def alertas_orden(f):
    """Validaciones de captura: devuelve (errores, avisos)."""
    err, av = [], []
    try:
        ini, fin = P(f["t_solicitud"]), P(f["t_fin"])
    except Exception:
        return ["Inicio y fin son obligatorios y deben ser fecha/hora válidas."], []
    if fin < ini:
        err.append(f"El fin ({f['t_fin']}) es anterior al inicio ({f['t_solicitud']}).")
    else:
        m = (fin - ini).total_seconds() / 60
        if m > 480:
            av.append(f"Duración de {m:.0f} min ({m / 60:.1f} h): revisa que la fecha del fin sea correcta.")
    return err, av
