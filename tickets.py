"""Tickets Mtto: produccion avisa, mantenimiento acepta y cierra. Al cerrar, el ticket se convierte en una
orden de trabajo (tabla ordenes) y entra al motor de KPI de siempre: aviso -> cierre = tiempo muerto."""
import datetime as dt, json
from flask import Blueprint, render_template, request, redirect, url_for, flash
import db, kpi, kpi_tk
from db import conn, get_config, log, ACTIVIDADES, CATEGORIAS

bp = Blueprint("tk", __name__)


def periodo():
    hoy = dt.date.today()
    try:
        ini = dt.date.fromisoformat(request.args["ini"]) if request.args.get("ini") else hoy.replace(day=1)
        fin = dt.date.fromisoformat(request.args["fin"]) if request.args.get("fin") else hoy
    except ValueError:
        ini, fin = hoy.replace(day=1), hoy
    return ini, fin, request.args.get("modo", "area")


def folio_unico(c):
    """Siguiente folio del contador que no exista ya en ordenes ni en tickets (blindaje ante folios capturados por fuera del contador)."""
    while True:
        f = db.siguiente_folio(c)
        if not c.execute("SELECT 1 FROM ordenes WHERE folio=? UNION SELECT 1 FROM tickets WHERE folio=?", (f, f)).fetchone():
            return f


def equipos_tk():
    with conn() as c:
        rows = [dict(r) for r in c.execute("SELECT serial,tipo,area,linea,grupo FROM equipos WHERE activo=1 ORDER BY area, CAST(linea AS INTEGER), tipo, serial")]
    for r in rows:
        r["sint"] = db.sintomas_para(r["tipo"])
    return rows


def areas_con_equipos():
    with conn() as c:
        have = {r[0] for r in c.execute("SELECT DISTINCT area FROM equipos WHERE activo=1")}
    return [a for a in db.areas_kpi() if a in have]


def conteos():
    with conn() as c:
        r = c.execute("SELECT estado, COUNT(*) n FROM tickets GROUP BY estado").fetchall()
    d = {x["estado"]: x["n"] for x in r}
    return d.get("abierto", 0), d.get("atencion", 0)


# ---------------- Inicio ----------------
@bp.route("/")
def inicio():
    ab, at = conteos()
    hoy = dt.date.today()
    rk = kpi_tk.respuesta(hoy, hoy)["global_"]
    return render_template("inicio.html", ab=ab, at=at, hoy=rk, M=db.get_config())


# ---------------- Produccion: avisar ----------------
@bp.route("/avisar", methods=["GET", "POST"])
def avisar():
    if request.method == "POST":
        f = {k: v.strip() for k, v in request.form.items()}
        lider = f.get("lider_otro") or f.get("lider")
        err = []
        if not f.get("area") or not f.get("linea"):
            err.append("Elige área y línea.")
        if not f.get("sintoma") and len(f.get("descripcion", "")) < 3:
            err.append("Elige un síntoma o describe la falla.")
        if not lider:
            err.append("Indica quién avisa.")
        if err:
            for e in err:
                flash(e, "err")
            return redirect(url_for("tk.avisar"))
        with conn() as c:
            folio = folio_unico(c)
            now = kpi_tk.iso(kpi_tk.ahora())
            c.execute("""INSERT INTO tickets(folio,estado,area,linea,equipo,sintoma,descripcion,lider,t_aviso) VALUES(?,?,?,?,?,?,?,?,?)""",
                      (folio, "abierto", f["area"], f["linea"], f.get("equipo") or None, f.get("sintoma") or None, f.get("descripcion") or None, lider, now))
            log(c, "ticket", folio, "CREAR", None, dict(area=f["area"], linea=f["linea"], equipo=f.get("equipo"), lider=lider))
        flash(f"Aviso enviado · folio {folio}. Mantenimiento ya lo ve en su panel.", "ok")
        return redirect(url_for("tk.avisar"))
    with conn() as c:
        lid = [dict(r) for r in c.execute("SELECT nombre,area,linea FROM lideres WHERE activo=1 ORDER BY area, CAST(linea AS INTEGER)")]
        ult = [dict(r) for r in c.execute("""SELECT k.*, t.nombre AS tecnico FROM tickets k LEFT JOIN tecnicos t ON t.id=k.tecnico_id
                                            ORDER BY k.id DESC LIMIT 8""")]
    for k in ult:
        k["seg"] = _seg(k)
    return render_template("avisar.html", areas=areas_con_equipos(), equipos=json.dumps(equipos_tk()), lideres=json.dumps(lid), general=db.GENERAL, ult=ult)


def _seg(k):
    """Segundos transcurridos segun el estado (para cronometros)."""
    a = kpi_tk.ts(k["t_aviso"])
    if k["estado"] == "abierto":
        return int((kpi_tk.ahora() - a).total_seconds())
    if k["estado"] == "atencion":
        return int((kpi_tk.ahora() - kpi_tk.ts(k["t_acepta"])).total_seconds())
    if k["estado"] == "cerrado":
        return int((kpi_tk.ts(k["t_cierre"]) - a).total_seconds())
    return 0


# ---------------- Mantenimiento: panel ----------------
def panel_data():
    hoy = dt.date.today().isoformat()
    with conn() as c:
        base = """SELECT k.*, t.nombre AS tecnico, e.tipo FROM tickets k LEFT JOIN tecnicos t ON t.id=k.tecnico_id
                  LEFT JOIN equipos e ON e.serial=k.equipo WHERE """
        ab = [dict(r) for r in c.execute(base + "k.estado='abierto' ORDER BY k.t_aviso")]
        at = [dict(r) for r in c.execute(base + "k.estado='atencion' ORDER BY k.t_acepta")]
        ce = [dict(r) for r in c.execute(base + "k.estado='cerrado' AND date(k.t_cierre)=? ORDER BY k.t_cierre DESC LIMIT 15", (hoy,))]
        tec = [dict(r) for r in c.execute("SELECT id,nombre FROM tecnicos WHERE activo=1 ORDER BY nombre")]
        pres = kpi_tk.presentes(c)
    for k in ab + at + ce:
        k["seg"] = _seg(k)
        if k["estado"] == "abierto":
            k["espera"] = k["seg"]
        if k["estado"] == "atencion":
            k["espera_resp"] = (kpi_tk.ts(k["t_acepta"]) - kpi_tk.ts(k["t_aviso"])).total_seconds()
        if k["estado"] == "cerrado":
            k["rep_s"] = (kpi_tk.ts(k["t_cierre"]) - kpi_tk.ts(k["t_acepta"])).total_seconds()
            k["resp_s"] = (kpi_tk.ts(k["t_acepta"]) - kpi_tk.ts(k["t_aviso"])).total_seconds()
    for t in tec:
        t["presente"] = t["id"] in pres
    return dict(ab=ab, at=at, ce=ce, tec=tec, cfg=get_config())


@bp.route("/mtto")
def mtto():
    return render_template("mtto.html", **panel_data())


@bp.route("/mtto/fragmento")
def mtto_fragmento():
    return render_template("_mtto_cols.html", **panel_data())


def _tecnicos_para(c, k):
    pres = kpi_tk.presentes(c)
    todos = [dict(r) for r in c.execute("SELECT id,nombre FROM tecnicos WHERE activo=1 ORDER BY nombre")]
    lista = [t for t in todos if t["id"] in pres] if (pres and not request.args.get("todos")) else todos
    ocup = {r["tecnico_id"]: r["folio"] for r in c.execute("SELECT tecnico_id,folio FROM tickets WHERE estado='atencion'")}
    for t in lista:
        t["ocupado"] = ocup.get(t["id"])
    return lista, bool(pres) and not request.args.get("todos")


@bp.route("/tickets/<int:tid>/aceptar", methods=["GET", "POST"])
def aceptar(tid):
    with conn() as c:
        k = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if not k or k["estado"] != "abierto":
            flash("Ese aviso ya fue tomado por otro técnico o ya no está abierto.", "warn")
            return redirect(url_for("tk.mtto"))
        if request.method == "POST":
            tec = int(request.form["tecnico_id"])
            cfg = get_config()
            if cfg.get("un_ticket") == "1":
                ya = c.execute("SELECT folio FROM tickets WHERE estado='atencion' AND tecnico_id=?", (tec,)).fetchone()
                if ya:
                    flash(f"Ese técnico tiene abierto el ticket {ya['folio']}. Ciérralo antes de aceptar otro.", "err")
                    return redirect(url_for("tk.aceptar", tid=tid))
            now = kpi_tk.iso(kpi_tk.ahora())
            c.execute("UPDATE tickets SET estado='atencion', t_acepta=?, tecnico_id=? WHERE id=? AND estado='abierto'", (now, tec, tid))
            if tec not in kpi_tk.presentes(c):  # aceptar tambien registra que esta de turno
                c.execute("INSERT INTO presencia(tecnico_id,t_ini) VALUES(?,?)", (tec, now))
            nombre = c.execute("SELECT nombre FROM tecnicos WHERE id=?", (tec,)).fetchone()[0]
            log(c, "ticket", k["folio"], "ACEPTAR", None, dict(tecnico=nombre))
            flash(f"Ticket {k['folio']} aceptado por {nombre}. Corre el tiempo de reparación.", "ok")
            return redirect(url_for("tk.mtto"))
        lista, filtrado = _tecnicos_para(c, k)
        k = dict(k)
        k["seg"] = _seg(k)
    return render_template("aceptar.html", k=k, tecs=lista, filtrado=filtrado)


@bp.route("/tickets/<int:tid>/cerrar", methods=["GET", "POST"])
def cerrar(tid):
    with conn() as c:
        k = c.execute("SELECT k.*, t.nombre AS tecnico FROM tickets k LEFT JOIN tecnicos t ON t.id=k.tecnico_id WHERE k.id=?", (tid,)).fetchone()
        if not k or k["estado"] != "atencion":
            flash("Ese ticket ya no está en atención.", "warn")
            return redirect(url_for("tk.mtto"))
        if request.method == "POST":
            f = {a: b.strip() for a, b in request.form.items()}
            if not f.get("actividad") or f["actividad"] == db.SIN_DATO:
                flash("Elige la actividad realizada.", "err")
                return redirect(url_for("tk.cerrar", tid=tid))
            if len(f.get("solucion", "")) < 3:
                flash("Describe qué se hizo.", "err")
                return redirect(url_for("tk.cerrar", tid=tid))
            now = kpi_tk.iso(kpi_tk.ahora())
            equipo = f.get("equipo") or None
            cfg = get_config()
            turno, fop = kpi.turno_fecha(k["t_aviso"], cfg)
            desc = ". ".join(x for x in (k["sintoma"], k["descripcion"]) if x)
            cur = c.execute("""INSERT INTO ordenes(folio,prioridad,actividad,area,linea,equipo,solicitante,tecnico_id,t_solicitud,t_inicio,t_fin,
                                 categoria_falla,descripcion,reporte,turno,fecha_op,ticket_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (k["folio"], "Media", f["actividad"], k["area"], k["linea"], equipo, k["lider"], k["tecnico_id"], k["t_aviso"], k["t_acepta"], now,
                             f.get("categoria_falla") or None, desc, f["solucion"], turno, fop, k["id"]))
            c.execute("""UPDATE tickets SET estado='cerrado', t_cierre=?, actividad=?, categoria_falla=?, solucion=?, equipo=?, orden_id=? WHERE id=?""",
                      (now, f["actividad"], f.get("categoria_falla") or None, f["solucion"], equipo, cur.lastrowid, tid))
            log(c, "ticket", k["folio"], "CERRAR", None, dict(actividad=f["actividad"], tecnico=k["tecnico"]))
            flash(f"Ticket {k['folio']} cerrado. Ya cuenta en las métricas.", "ok")
            return redirect(url_for("tk.mtto"))
        eq = [dict(r) for r in c.execute("SELECT serial,tipo FROM equipos WHERE activo=1 AND area=? AND linea=? ORDER BY tipo, serial", (k["area"], k["linea"]))]
        k = dict(k)
        k["seg"] = _seg(k)
        k["resp_s"] = (kpi_tk.ts(k["t_acepta"]) - kpi_tk.ts(k["t_aviso"])).total_seconds()
        k["rep_s"] = (kpi_tk.ahora() - kpi_tk.ts(k["t_acepta"])).total_seconds()
    return render_template("cerrar.html", k=k, eq=eq, ACT=ACTIVIDADES, CAT=CATEGORIAS)


@bp.route("/tickets/<int:tid>/cancelar", methods=["POST"])
def cancelar(tid):
    motivo = request.form.get("motivo", "").strip()
    if not motivo:
        flash("Indica el motivo para cancelar.", "err")
        return redirect(url_for("tk.mtto"))
    with conn() as c:
        k = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if k and k["estado"] in ("abierto", "atencion"):
            c.execute("UPDATE tickets SET estado='cancelado', motivo_cancel=? WHERE id=?", (motivo, tid))
            log(c, "ticket", k["folio"], "CANCELAR", None, dict(motivo=motivo))
            flash(f"Ticket {k['folio']} cancelado ({motivo}). Queda en la bitácora y no cuenta en las métricas.", "ok")
    return redirect(url_for("tk.mtto"))


@bp.route("/turno/<int:tid>", methods=["POST"])
def turno(tid):
    now = kpi_tk.iso(kpi_tk.ahora())
    with conn() as c:
        if tid in kpi_tk.presentes(c):
            c.execute("UPDATE presencia SET t_fin=? WHERE tecnico_id=? AND t_fin IS NULL", (now, tid))
        else:
            c.execute("INSERT INTO presencia(tecnico_id,t_ini) VALUES(?,?)", (tid, now))
    return redirect(url_for("tk.mtto"))


# ---------------- Lideres ----------------
@bp.route("/lideres", methods=["GET", "POST"])
def lideres():
    if request.method == "POST":
        with conn() as c:
            n = 0
            for k, v in request.form.items():
                if k.startswith("n_") and v.strip():
                    old = c.execute("SELECT nombre FROM lideres WHERE id=?", (int(k[2:]),)).fetchone()
                    if old and old["nombre"] != v.strip():
                        c.execute("UPDATE lideres SET nombre=? WHERE id=?", (v.strip(), int(k[2:])))
                        log(c, "lider", k[2:], "EDITAR", {"nombre": old["nombre"]}, {"nombre": v.strip()})
                        n += 1
        flash(f"{n} líder(es) actualizado(s). Los tickets ya creados conservan el nombre con el que se avisó.", "ok")
        return redirect(url_for("tk.lideres"))
    with conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM lideres ORDER BY area, CAST(linea AS INTEGER)")]
    areas = {}
    for r in rows:
        areas.setdefault(r["area"], []).append(r)
    return render_template("lideres.html", areas=areas)


# ---------------- Tecnicos ----------------
@bp.route("/tecnicos", methods=["GET", "POST"])
def tecnicos():
    if request.method == "POST":
        f = request.form
        with conn() as c:
            if f.get("accion") == "nuevo" and f.get("nombre", "").strip():
                c.execute("INSERT OR IGNORE INTO tecnicos(nombre) VALUES(?)", (f["nombre"].strip(),))
                log(c, "tecnico", f["nombre"].strip(), "CREAR")
            elif f.get("accion") == "toggle":
                c.execute("UPDATE tecnicos SET activo=1-activo WHERE id=?", (int(f["id"]),))
        return redirect(url_for("tk.tecnicos", ini=request.args.get("ini"), fin=request.args.get("fin")))
    ini, fin, _ = periodo()
    r = kpi_tk.respuesta(ini, fin)
    with conn() as c:
        lista = [dict(x) for x in c.execute("SELECT * FROM tecnicos ORDER BY activo DESC, nombre")]
    return render_template("tecnicos.html", r=r, ini=ini, fin=fin, rows=kpi.horas_tecnico(ini, fin), lista=lista, mm=kpi_tk.mmss, cfg=get_config())
