"""Metricas del flujo de tickets (respuesta, reparacion, tecnicos). Todo sale de las marcas de tiempo
que el sistema pone solo: aviso (produccion), aceptar y cerrar (tecnico)."""
import datetime as dt
from collections import defaultdict
from db import conn, get_config
import kpi


def ahora():
    return dt.datetime.now().replace(microsecond=0)


def iso(d):
    return d.isoformat(timespec="seconds")


def ts(s):
    return dt.datetime.fromisoformat(s) if s else None


def med(v):
    v = sorted(v)
    n = len(v)
    if not n:
        return None
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def p90(v):
    v = sorted(v)
    return v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))] if v else None


def prom(v):
    return sum(v) / len(v) if v else None


def pct(a, b):
    return 100 * a / b if b else None


def presentes(c, cuando=None):
    """IDs de tecnicos de turno. Una entrada a turno vence sola despues de 'turno_horas'."""
    h = float(get_config().get("turno_horas", 13))
    lim = iso((cuando or ahora()) - dt.timedelta(hours=h))
    return {r["tecnico_id"] for r in c.execute("SELECT tecnico_id FROM presencia WHERE t_fin IS NULL AND t_ini>=?", (lim,))}


def _intervalos(c):
    h = dt.timedelta(hours=float(get_config().get("turno_horas", 13)))
    out = defaultdict(list)
    for r in c.execute("SELECT tecnico_id,t_ini,t_fin FROM presencia"):
        a = ts(r["t_ini"])
        b = ts(r["t_fin"]) if r["t_fin"] else min(ahora(), a + h)
        out[r["tecnico_id"]].append((a, b))
    return out


def tickets_periodo(ini, fin, c=None):
    """Tickets (con aceptar) cuyo aviso cae en la fecha operativa [ini, fin]."""
    cfg = get_config()
    own = c is None
    c = c or conn()
    rows = [dict(r) for r in c.execute("""SELECT k.*, t.nombre AS tecnico FROM tickets k LEFT JOIN tecnicos t ON t.id=k.tecnico_id
                                          WHERE k.estado<>'cancelado' ORDER BY k.t_aviso""")]
    if own:
        c.close()
    out = []
    for r in rows:
        r["turno"], r["fecha_op"] = kpi.turno_fecha(r["t_aviso"], cfg)
        if ini.isoformat() <= r["fecha_op"] <= fin.isoformat():
            a, b, f = ts(r["t_aviso"]), ts(r["t_acepta"]), ts(r["t_cierre"])
            r["resp"] = (b - a).total_seconds() / 60 if b else None
            r["rep"] = (f - b).total_seconds() / 60 if f and b else None
            r["paro"] = (f - a).total_seconds() / 60 if f else None
            out.append(r)
    return out


def respuesta(ini, fin):
    cfg = get_config()
    meta, mant_t = float(cfg["resp_meta"]), float(cfg["mant_t"])
    with conn() as c:
        tk = tickets_periodo(ini, fin, c)
        todos = [dict(r) for r in c.execute("SELECT id,tecnico_id,equipo,t_aviso,t_acepta,t_cierre,estado FROM tickets WHERE estado<>'cancelado'")]
        inter = _intervalos(c)
        nombres = {r["id"]: r["nombre"] for r in c.execute("SELECT id,nombre FROM tecnicos")}
    for k in tk:  # contexto al momento del aviso: habia tecnico libre?
        a = ts(k["t_aviso"])
        pres = {t for t, ivs in inter.items() if any(x <= a <= y for x, y in ivs)}
        ocup = {o["tecnico_id"] for o in todos if o["id"] != k["id"] and o["tecnico_id"] and ts(o["t_acepta"]) and ts(o["t_acepta"]) <= a
                and (not o["t_cierre"] or ts(o["t_cierre"]) > a)}
        k["ctx"] = None if not pres else ("libre" if pres - ocup else "ocupados")
        # reincidencia: mismo equipo vuelve a fallar en 72 h despues de cerrar
        k["reinc"] = False
        if k["estado"] == "cerrado" and k["equipo"]:
            f = ts(k["t_cierre"])
            k["reinc"] = any(o["equipo"] == k["equipo"] and o["id"] != k["id"] and f < ts(o["t_aviso"]) <= f + dt.timedelta(hours=72) for o in todos)

    def resumen(lst, nombre=None):
        con_r = [k for k in lst if k["resp"] is not None]
        cer = [k for k in lst if k["estado"] == "cerrado"]
        rs = [k["resp"] for k in con_r]
        rp = [k["rep"] for k in cer if k["rep"] is not None]
        libre = [k["resp"] for k in con_r if k["ctx"] == "libre"]
        ocu = [k["resp"] for k in con_r if k["ctx"] == "ocupados"]
        return dict(tecnico=nombre, n=len(lst), cerrados=len(cer), resp_med=med(rs), resp_p90=p90(rs), resp_prom=prom(rs),
                    pct_meta=pct(sum(1 for x in rs if x <= meta), len(rs)), rep_med=med(rp), rep_prom=prom(rp),
                    pct_mant=pct(sum(1 for x in rp if x <= mant_t), len(rp)), min_tarea=sum(rp),
                    reinc=pct(sum(1 for k in cer if k["reinc"]), len([k for k in cer if k["equipo"]])),
                    resp_libre=med(libre), n_libre=len(libre), resp_ocup=med(ocu), n_ocup=len(ocu),
                    paro_prom=prom([k["paro"] for k in cer if k["paro"] is not None]),
                    completos=pct(sum(1 for k in cer if k["actividad"] and k["actividad"] != "Sin dato" and (k["solucion"] or "").strip()), len(cer)))

    por = defaultdict(list)
    for k in tk:
        if k["tecnico_id"]:
            por[k["tecnico"]].append(k)
    # utilizacion = minutos en tarea / minutos de turno registrados en el periodo
    ini_d = dt.datetime.combine(ini, dt.time.min)
    fin_d = dt.datetime.combine(fin + dt.timedelta(days=1), dt.time.min)
    pres_min = {}
    for tid, ivs in inter.items():
        m = sum(max(0, (min(b, fin_d) - max(a, ini_d)).total_seconds() / 60) for a, b in ivs)
        if m:
            pres_min[nombres[tid]] = m
    tecs = []
    for n, lst in por.items():
        r = resumen(lst, n)
        r["min_turno"] = pres_min.get(n)
        r["util"] = pct(r["min_tarea"], r["min_turno"]) if r["min_turno"] else None
        tecs.append(r)
    tecs.sort(key=lambda r: -r["n"])
    # demanda por hora del dia
    hora = [0] * 24
    for k in tk:
        hora[ts(k["t_aviso"]).hour] += 1
    abiertos = [k for k in tk if k["estado"] != "cerrado"]
    return dict(global_=resumen(tk), tecnicos=tecs, hora=hora, abiertos=len(abiertos), meta=meta, tickets=tk)


def mmss(minutos):
    """Minutos (float) -> 'm:ss' o 'h:mm' legible."""
    if minutos is None:
        return "—"
    s = int(round(minutos * 60))
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60:02d} min"
    return f"{s // 60}:{s % 60:02d}"
