import datetime as dt, io, json, zipfile
from flask import Flask, render_template, request, redirect, url_for, flash, send_file, Response
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

import db, kpi, kpi_tk
from db import conn, get_config, log, ACTIVIDADES, CATEGORIAS, PRIORIDADES

app = Flask(__name__)
import os
app.secret_key = os.environ.get("MTTO_SECRET", "mtto-local")
db.init_db()
import tickets
app.register_blueprint(tickets.bp)
app.add_template_filter(kpi_tk.mmss, "mmss")


def periodo():
    hoy = dt.date.today()
    try:
        ini = dt.date.fromisoformat(request.args.get("ini", "")) if request.args.get("ini") else hoy.replace(day=1)
        fin = dt.date.fromisoformat(request.args.get("fin", "")) if request.args.get("fin") else hoy
    except ValueError:
        ini, fin = hoy.replace(day=1), hoy
    return ini, fin, request.args.get("modo", "area")


def metas():
    c = get_config()
    return dict(mtbf=float(c["meta_mtbf"]), mttr=float(c["meta_mttr"]), disp=float(c["meta_disp"]), mant=float(c["meta_mant"]), dt=float(c["meta_dt"]))


@app.template_filter("n")
def fmt(v, d=1):
    return "—" if v is None else f"{v:,.{d}f}"


@app.context_processor
def ctx():
    with conn() as c:
        ab = c.execute("SELECT COUNT(*) FROM tickets WHERE estado='abierto'").fetchone()[0]
    return dict(AREAS_PANEL=db.areas_kpi(), M=metas(), TK_AB=ab)


# ---------------- Dashboard ----------------
@app.route("/metricas")
def dashboard():
    ini, fin, modo = periodo()
    res = kpi.calcular(ini, fin, None, modo)
    par = {a: kpi.pareto(ini, fin, a) for a in db.areas_kpi()}
    with conn() as c:
        total = c.execute("SELECT COUNT(*) FROM ordenes").fetchone()[0]
        rev = c.execute("SELECT COUNT(*) FROM equipos WHERE revisar=1").fetchone()[0]
    return render_template("dashboard.html", ini=ini, fin=fin, modo=modo, res=res, par=par, total=total, rev=rev, inc=kpi.incompletas(ini, fin), lin={x: kpi.por_linea(ini, fin, x) for x in db.areas_kpi()}, top={x: kpi.top_equipos_linea(ini, fin, x) for x in db.areas_kpi()}, fuera=len(kpi.fuera_habiles(ini, fin)), rk=kpi_tk.respuesta(ini, fin), mm=kpi_tk.mmss, cfg=get_config())


# ---------------- Ordenes ----------------
def equipos_json():
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT serial,tipo,area,linea,grupo FROM equipos WHERE activo=1 ORDER BY area, CAST(linea AS INTEGER), tipo, serial")]


def lista_form(o=None):
    with conn() as c:
        tec = [r["nombre"] for r in c.execute("SELECT nombre FROM tecnicos WHERE activo=1 ORDER BY nombre")]
        areas = [r[0] for r in c.execute("SELECT DISTINCT area FROM equipos ORDER BY area")]
    return dict(o=o or {}, tecnicos=tec, areas=areas, equipos=json.dumps(equipos_json()), ACT=ACTIVIDADES, CAT=CATEGORIAS, PRI=PRIORIDADES)


CAMPOS = "prioridad,actividad,area,linea,equipo,equipo_texto,solicitante,tecnico_id,t_solicitud,t_inicio,t_fin,categoria_falla,descripcion,turno,fecha_op"


def guardar_orden(oid=None):
    f = {k: (v.strip() if isinstance(v, str) else v) for k, v in request.form.items()}
    f["t_solicitud"], f["t_fin"] = f.get("t_solicitud") or None, f.get("t_fin") or None
    f["actividad"] = f.get("actividad") or db.SIN_DATO
    err, av = kpi.alertas_orden(f)
    if not f.get("area"):
        err.append("El área es obligatoria (sin ella la orden no cuenta en ninguna métrica).")
    if err:
        for e in err:
            flash(e, "err")
        return False, f
    tec = f.get("tecnico_nuevo") or f.get("tecnico")
    folio = None
    with conn() as c:
        tid = None
        if tec:
            c.execute("INSERT OR IGNORE INTO tecnicos(nombre) VALUES(?)", (tec,))
            tid = c.execute("SELECT id FROM tecnicos WHERE nombre=?", (tec,)).fetchone()[0]
        vals = (f.get("prioridad"), f["actividad"], f["area"], f.get("linea") or None, f.get("equipo") or None, f.get("equipo_texto") or None,
                f.get("solicitante"), tid, f["t_solicitud"], f["t_solicitud"], f["t_fin"], f.get("categoria_falla"), f.get("descripcion"), *kpi.turno_fecha(f["t_solicitud"], get_config()))
        cols = CAMPOS.split(",")
        if oid:
            old = c.execute("SELECT * FROM ordenes WHERE id=?", (oid,)).fetchone()
            c.execute(f"UPDATE ordenes SET {','.join(k + '=?' for k in cols)} WHERE id=?", vals + (oid,))
            folio = old["folio"]
            log(c, "orden", folio, "EDITAR", dict(old), dict(zip(cols, vals)))
        else:
            folio = db.siguiente_folio(c)
            c.execute(f"INSERT INTO ordenes(folio,{CAMPOS}) VALUES({','.join('?' * 16)})", (folio,) + vals)
            log(c, "orden", folio, "CREAR", None, dict(zip(cols, vals)))
    f["folio"] = folio
    miss = kpi.faltantes(dict(f))
    if miss:
        flash(f"Orden {folio} guardada con información incompleta (falta: {', '.join(miss)}). Cuenta en la métrica de órdenes incompletas.", "warn")
    for x in av:
        flash(x, "warn")
    return True, f


@app.route("/ordenes/nueva", methods=["GET", "POST"])
def orden_nueva():
    if request.method == "POST":
        ok, f = guardar_orden()
        if ok:
            flash(f"Orden guardada con folio {f['folio']}. Anótalo en la hoja de papel.", "ok")
            return redirect(url_for("orden_nueva", h_fecha=f["t_solicitud"][:10], h_tec=f.get("tecnico_nuevo") or f.get("tecnico") or "", h_area=f.get("area", "")))
        return render_template("orden_form.html", **lista_form(f), titulo="Nueva orden", tec_sel=f.get("tecnico"), cfg=get_config())
    h = dict(fecha=request.args.get("h_fecha", ""), tec=request.args.get("h_tec", ""), area=request.args.get("h_area", ""))
    o = {"area": h["area"], "t_solicitud": h["fecha"] + "T00:00" if h["fecha"] else ""} if h["area"] or h["fecha"] else None
    return render_template("orden_form.html", **lista_form(o), titulo="Nueva orden", tec_sel=h["tec"] or None, her=bool(h["fecha"]), cfg=get_config())


@app.route("/ordenes/<int:oid>/editar", methods=["GET", "POST"])
def orden_editar(oid):
    if request.method == "POST":
        ok, f = guardar_orden(oid)
        if ok:
            flash("Orden actualizada.", "ok")
            return redirect(url_for("ordenes"))
        return render_template("orden_form.html", **lista_form(f), titulo="Editar orden", tec_sel=f.get("tecnico"), oid=oid, cfg=get_config())
    with conn() as c:
        o = c.execute("SELECT o.*, t.nombre AS tecnico FROM ordenes o LEFT JOIN tecnicos t ON t.id=o.tecnico_id WHERE o.id=?", (oid,)).fetchone()
    if not o:
        flash("Esa orden ya no existe.", "err")
        return redirect(url_for("ordenes"))
    return render_template("orden_form.html", **lista_form(dict(o)), titulo=f"Editar orden {o['folio']}", tec_sel=o["tecnico"], oid=oid, cfg=get_config())


@app.route("/ordenes/<int:oid>/borrar", methods=["POST"])
def orden_borrar(oid):
    with conn() as c:
        old = c.execute("SELECT * FROM ordenes WHERE id=?", (oid,)).fetchone()
        if old:
            log(c, "orden", old["folio"], "BORRAR", dict(old))
            c.execute("DELETE FROM ordenes WHERE id=?", (oid,))
    flash(f"Orden {old['folio'] if old else ''} eliminada (queda registrada en la bitácora con todos sus datos).", "ok")
    return redirect(url_for("ordenes"))


@app.route("/ordenes")
def ordenes():
    ini, fin, _ = periodo()
    area = request.args.get("area") or None
    rows = kpi.ordenes(ini, fin, area)
    for r in rows:
        r["falta"] = kpi.faltantes(r)
    return render_template("ordenes.html", rows=rows[::-1], ini=ini, fin=fin, area=area)


# ---------------- Equipos / tecnicos / PM / config ----------------
@app.route("/equipos/exportar")
def equipos_exportar():
    rows = conn().execute("SELECT * FROM equipos ORDER BY area, CAST(linea AS INTEGER), linea, tipo, serial").fetchall()
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Matriz"
    H = ["Área", "Línea", "Tipo", "Serial", "Grupo KPI", "Activo", "Revisar", "Nota"]
    ws.append(H)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="3D4E69")
    for e in rows:
        ws.append([e["area"], e["linea"], e["tipo"], e["serial"], e["grupo"], "Sí" if e["activo"] else "No", "Sí" if e["revisar"] else "", e["nota"] or ""])
    # resumen por área/línea/tipo
    rs = wb.create_sheet("Resumen")
    rs.append(["Área", "Línea", "Tipo", "Cantidad activos"])
    for c in rs[1]:
        c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="3D4E69")
    cnt = {}
    for e in rows:
        if e["activo"]:
            k = (e["area"], e["linea"], e["tipo"]); cnt[k] = cnt.get(k, 0) + 1
    for k, v in cnt.items(): rs.append(list(k) + [v])
    for w in (ws, rs):
        for i in range(1, w.max_column + 1): w.column_dimensions[get_column_letter(i)].width = 24
        w.freeze_panes = "A2"; w.auto_filter.ref = w.dimensions
    b = io.BytesIO(); wb.save(b); b.seek(0)
    return send_file(b, as_attachment=True, download_name=f"matriz_equipos_{dt.date.today()}.xlsx")


@app.route("/equipos", methods=["GET", "POST"])
def equipos():
    if request.method == "POST":
        f = request.form
        with conn() as c:
            if f.get("accion") == "nuevo":
                try:
                    c.execute("INSERT INTO equipos(serial,tipo,area,linea,grupo) VALUES(?,?,?,?,?)",
                              (f["serial"].strip(), f["tipo"].strip(), f["area"].strip(), f["linea"].strip(), (f["grupo"] or f["tipo"]).strip()))
                    log(c, "equipo", f["serial"].strip(), "CREAR", None, dict(tipo=f["tipo"], area=f["area"], linea=f["linea"]))
                    flash("Equipo agregado.", "ok")
                except Exception as e:
                    flash("Ese serial ya existe." if "UNIQUE" in str(e) else str(e), "err")
            else:
                old = c.execute("SELECT * FROM equipos WHERE serial=?", (f["serial"],)).fetchone()
                new = dict(tipo=f["tipo"], area=f["area"], linea=f["linea"], grupo=f["grupo"], activo=1 if f.get("activo") else 0, revisar=1 if f.get("revisar") else 0, nota=f.get("nota"))
                log(c, "equipo", f["serial"], "EDITAR", dict(old), new)
                c.execute("UPDATE equipos SET tipo=?,area=?,linea=?,grupo=?,activo=?,revisar=?,nota=? WHERE serial=?",
                          (f["tipo"], f["area"], f["linea"], f["grupo"], 1 if f.get("activo") else 0, 1 if f.get("revisar") else 0, f.get("nota"), f["serial"]))
                flash(f"{f['serial']} actualizado.", "ok")
        return redirect(url_for("equipos", **{k: v for k, v in request.args.items()}))
    area, solo_rev = request.args.get("area"), request.args.get("rev")
    q, a = "SELECT * FROM equipos WHERE 1=1", []
    if area:
        q += " AND area=?"; a.append(area)
    if solo_rev:
        q += " AND revisar=1"
    with conn() as c:
        rows = c.execute(q + " ORDER BY area, CAST(linea AS INTEGER), tipo, serial", a).fetchall()
        areas = [r[0] for r in c.execute("SELECT DISTINCT area FROM equipos ORDER BY 1")]
        grupos = [dict(r) for r in c.execute("SELECT * FROM grupos ORDER BY area, grupo")]
    return render_template("equipos.html", rows=rows, areas=areas, area=area, rev=solo_rev, grupos=grupos)


@app.route("/panel", methods=["POST"])
def panel_toggle():
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO grupos VALUES(?,?,?)", (request.form["area"], request.form["grupo"], 1 if request.form.get("en_panel") else 0))
    return redirect(url_for("equipos"))


@app.route("/bitacora")
def bitacora():
    with conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM bitacora ORDER BY id DESC LIMIT 500")]
    for r in rows:
        r["cambios"] = json.loads(r["cambios"] or "{}")
    return render_template("bitacora.html", rows=rows)


@app.route("/pm", methods=["GET", "POST"])
def pm():
    if request.method == "POST":
        f = request.form
        with conn() as c:
            if f["accion"] == "generar":
                eq = c.execute("SELECT serial FROM equipos WHERE activo=1 AND area=?" + (" AND tipo=?" if f.get("tipo") else ""),
                               (f["area"], f["tipo"]) if f.get("tipo") else (f["area"],)).fetchall()
                n = 0
                for e in eq:
                    if not c.execute("SELECT 1 FROM pm_plan WHERE equipo=? AND periodo=?", (e["serial"], f["periodo"])).fetchone():
                        c.execute("INSERT INTO pm_plan(equipo,periodo) VALUES(?,?)", (e["serial"], f["periodo"])); n += 1
                flash(f"{n} PM programados para {f['periodo']}.", "ok")
            elif f["accion"] == "cumplir":
                c.execute("UPDATE pm_plan SET fecha_real=?, folio=? WHERE id=?", (f.get("fecha_real") or dt.date.today().isoformat(), f.get("folio"), f["id"]))
            elif f["accion"] == "deshacer":
                c.execute("UPDATE pm_plan SET fecha_real=NULL, folio=NULL WHERE id=?", (f["id"],))
        return redirect(url_for("pm", periodo=f.get("periodo_ver", f.get("periodo", ""))))
    per = request.args.get("periodo") or dt.date.today().strftime("%Y-%m")
    with conn() as c:
        rows = c.execute("SELECT p.*, e.area, e.tipo, e.linea FROM pm_plan p JOIN equipos e ON e.serial=p.equipo WHERE p.periodo=? ORDER BY e.area, CAST(e.linea AS INTEGER), p.equipo", (per,)).fetchall()
        areas = [r[0] for r in c.execute("SELECT DISTINCT area FROM equipos ORDER BY 1")]
        tipos = [r[0] for r in c.execute("SELECT DISTINCT tipo FROM equipos ORDER BY 1")]
    return render_template("pm.html", rows=rows, per=per, areas=areas, tipos=tipos)


@app.route("/config", methods=["GET", "POST"])
def config():
    if request.method == "POST":
        with conn() as c:
            for k, v in request.form.items():
                if k == "feriado_nuevo":
                    if v:
                        c.execute("INSERT OR REPLACE INTO feriados VALUES(?,?)", (v, request.form.get("feriado_nota")))
                elif k.startswith("meta_") or k in ("jornada_min", "mant_t", "turno1_ini", "turno2_ini", "resp_meta", "resp_rojo", "un_ticket", "turno_horas"):
                    c.execute("UPDATE config SET v=? WHERE k=?", (v, k))
            if "dia_form" in request.form:
                c.execute("INSERT OR REPLACE INTO config VALUES('dias_lab',?)", (",".join(request.form.getlist("dia")),))
            c.execute("UPDATE config SET v=? WHERE k='act_incluidas'", (",".join(request.form.getlist("act")),))
        flash("Configuración guardada.", "ok")
        return redirect(url_for("config"))
    with conn() as c:
        fer = c.execute("SELECT * FROM feriados ORDER BY fecha").fetchall()
    return render_template("config.html", cfg=get_config(), fer=fer, ACT=ACTIVIDADES)


# ---------------- Graficas (PNG) ----------------
def png(fig):
    b = io.BytesIO(); fig.savefig(b, format="png", dpi=150, bbox_inches="tight"); plt.close(fig); b.seek(0); return b


def fig_pareto(ini, fin, area):
    d = kpi.pareto(ini, fin, area)[:10]
    fig, ax = plt.subplots(figsize=(6, 3.4))
    if not d:
        ax.text(.5, .5, "Sin órdenes en el periodo", ha="center"); ax.axis("off"); return fig
    ax.bar([x["nombre"] for x in d], [x["min"] for x in d], color="#2F72B1")
    for i, x in enumerate(d):
        ax.text(i, x["min"], f"{x['min']:.0f}", ha="center", va="bottom", fontsize=8)
    ax.set_ylabel("Minutos de tiempo muerto"); plt.setp(ax.get_xticklabels(), rotation=25, ha="right", fontsize=8)
    ax2 = ax.twinx(); ax2.plot(range(len(d)), [x["acum"] for x in d], color="#E67E22", marker="o"); ax2.set_ylim(0, 105); ax2.set_ylabel("% acumulado")
    ax.set_title(f"Pareto {area}  {ini:%d-%b-%y} → {fin:%d-%b-%y}", fontsize=10)
    for s in ("top",):
        ax.spines[s].set_visible(False)
    return fig


def fig_trend(ini, fin, area, modo):
    m = kpi.mensual(ini, fin, area, modo)
    fig, ax = plt.subplots(figsize=(6, 3.2))
    xs = [k for k, _ in m]; ys = [p["pct_dt"] if p["pct_dt"] is not None else 0 for _, p in m]
    ax.bar(xs, ys, color="#E67E22")
    for i, y in enumerate(ys):
        ax.text(i, y, f"{y:.2f}%", ha="center", va="bottom", fontsize=8)
    ax.axhline(metas()["dt"], color="gray", lw=2); ax.set_title(f"%Downtime {area} vs meta {metas()['dt']}%", fontsize=10); ax.set_ylabel("%")
    return fig


@app.route("/chart/<tipo>.png")
def chart(tipo):
    ini, fin, modo = periodo(); area = request.args.get("area", "Ensamble Final")
    fig = fig_pareto(ini, fin, area) if tipo == "pareto" else fig_trend(ini, fin, area, modo)
    return Response(png(fig).read(), mimetype="image/png")


# ---------------- Exportar ----------------
def hoja(wb, nombre, cab, filas, anchos=None):
    ws = wb.create_sheet(nombre[:31])
    ws.append(cab)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="2F72B1"); c.alignment = Alignment(wrap_text=True, vertical="center")
    for r in filas:
        ws.append(r)
    for i, _ in enumerate(cab, 1):
        ws.column_dimensions[get_column_letter(i)].width = (anchos or {}).get(i, 16)
    ws.freeze_panes = "A2"
    return ws


@app.route("/exportar")
def exportar():
    ini, fin, modo = periodo()
    formato = request.args.get("fmt", "xlsx")
    cfg = get_config(); M = metas()
    res = kpi.calcular(ini, fin, None, modo)
    if formato == "zip":
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as zf:
            for a in db.areas_kpi():
                zf.writestr(f"{a}_pareto.png", png(fig_pareto(ini, fin, a)).read())
                zf.writestr(f"{a}_tendencia_downtime.png", png(fig_trend(ini, fin, a, modo)).read())
        z.seek(0)
        return send_file(z, as_attachment=True, download_name=f"graficas_{ini}_{fin}.zip")
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    resumen = []
    for a in db.areas_kpi():
        p = res[a]["panel"]
        resumen.append([a, p["n"], round(p["dt"], 1), p["pct_dt"], p["mtbf"], p["mttr"], p["disp"], p["mant"], p.get("f_eq")])
    ws = hoja(wb, "Resumen", ["Área", "# OT", "Min tiempo muerto", f"%Downtime (meta ≤{M['dt']})", f"MTBF h (≥{M['mtbf']})", f"MTTR min (≤{M['mttr']})", f"Disp % (≥{M['disp']})", f"Mant % (≥{M['mant']})", "Fallas por equipo"],
              [[x if not isinstance(x, float) else round(x, 2) for x in r] for r in resumen], {1: 20})
    ws.append([]); ws.append([f"Periodo {ini} a {fin} · {res[next(iter(res))]['dias']} días laborables · modo {dict(area='área = 1 equipo (MTBF entre fallas del área)', flota='flota (todos los equipos del tipo)', categoria='categoría (1 equipo por categoría)').get(modo, modo)} · actividades incluidas: {cfg['act_incluidas']}"])
    filas = []
    for a in db.areas_kpi():
        for f in res[a]["filas"]:
            filas.append([a, f["grupo"], "Sí" if f["en_panel"] else "No", f["neq"], f["n"], round(f["dt"], 1), f["mttr"], f["mtbf"], f["disp"], f["mant"]])
    hoja(wb, "KPI por grupo", ["Área", "Grupo", "En panel", "# equipos", "# OT", "Min TM", "MTTR min", "MTBF h", "Disp %", "Mant %"],
         [[round(x, 2) if isinstance(x, float) else x for x in r] for r in filas], {1: 18, 2: 22})
    pf = []
    for a in db.areas_kpi():
        for x in kpi.pareto(ini, fin, a):
            pf.append([a, x["nombre"], x["n"], round(x["min"], 1), round(x["pct"], 1), round(x["acum"], 1)])
    hoja(wb, "Pareto por grupo", ["Área", "Grupo", "# OT", "Minutos", "% del área", "% acumulado"], pf, {1: 18, 2: 24})
    pe = []
    for a in db.areas_kpi():
        for x in kpi.pareto(ini, fin, a, "equipo")[:15]:
            pe.append([a, x["nombre"], x["n"], round(x["min"], 1), round(x["pct"], 1)])
    pl = [[x, r["linea"], r["equipos"], r["n"], round(r["min"], 1), round(r["pct"], 1), round(r["acum"], 1)] for x in db.areas_kpi() for r in kpi.por_linea(ini, fin, x)]
    hoja(wb, "Fallas por línea", ["Área", "Línea", "# equipos", "# OT", "Minutos TM", "% del área", "% acumulado"], pl, {1: 18})
    tl = [[x, r["linea"], i + 1, t["serial"], t["tipo"], t["n"], round(t["min"], 1), round(t["pct"], 1)]
          for x in db.areas_kpi() for r in kpi.top_equipos_linea(ini, fin, x) for i, t in enumerate(r["top"])]
    hoja(wb, "Top 3 equipos por línea", ["Área", "Línea", "Lugar", "Serial", "Tipo", "# OT", "Minutos", "% de la línea"], tl, {1: 18, 4: 18, 5: 24})
    hoja(wb, "Peores equipos (serial)", ["Área", "Serial", "# OT", "Minutos", "% del área"], pe, {1: 18, 2: 20})
    mm = []
    for a in db.areas_kpi():
        for per, p in kpi.mensual(ini, fin, a, modo):
            mm.append([per, a, p["n"], p["pct_dt"], p["mtbf"], p["mttr"], p["disp"], p["mant"]])
    hoja(wb, "Mensual", ["Mes", "Área", "# OT", "%Downtime", "MTBF h", "MTTR min", "Disp %", "Mant %"],
         [[round(x, 2) if isinstance(x, float) else x for x in r] for r in mm], {2: 18})
    hoja(wb, "Horas técnico", ["Técnico", "# OT", "Horas (inicio→fin)", "Horas por actividad"],
         [[t["tecnico"], t["n"], round(t["horas"], 2),
           "; ".join(f"{k}: {v:.1f}" for k, v in t["por_act"].items())] for t in kpi.horas_tecnico(ini, fin)], {1: 24, 4: 50})
    hoja(wb, "Info incompleta", ["Área", "# OT", "# incompletas", "% incompletas", "Sin línea", "Sin equipo", "Sin actividad", "Min TM de incompletas"],
         [[ar, v["total"], v["incompletas"], round(v["pct"], 1), v["sin_linea"], v["sin_equipo"], v["sin_actividad"], round(v["min_tm"], 1)] for ar, v in kpi.incompletas(ini, fin).items()], {1: 20})
    hoja(wb, "PM cumplimiento", ["Periodo", "Área", "Programados", "Cumplidos", "% cumplimiento"],
         [[p["periodo"], p["area"], p["prog"], p["cumplidos"], round(p["pct"], 1)] for p in kpi.pm_cumplimiento(ini, fin)])
    det = kpi.ordenes(ini, fin)
    hoja(wb, "Órdenes (detalle)", ["Folio", "Actividad", "Área", "Línea", "Serial", "Tipo", "Grupo", "Técnico", "Inicio", "Fin", "TM min (inicio→fin)", "Turno", "Fecha operativa", "Categoría", "Descripción", "Falta información"],
         [[o["folio"], o["actividad"], o["area"], o["linea"], o["equipo"] or o["equipo_texto"], o["tipo"], o["grupo"], o["tecnico"], o["t_solicitud"], o["t_fin"],
           o["tm"], o["turno"], o["fecha_op"], o["categoria_falla"], o["descripcion"], ", ".join(kpi.faltantes(o))] for o in det], {15: 50, 16: 24})
    b = io.BytesIO(); wb.save(b); b.seek(0)
    return send_file(b, as_attachment=True, download_name=f"KPIs_mtto_{ini}_{fin}.xlsx")


if __name__ == "__main__":
    import sys
    # py app.py            -> puerto 5000
    # py app.py 5001       -> otro puerto (para correr el piloto junto a tu app actual)
    app.run(host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 5000, debug=False)
