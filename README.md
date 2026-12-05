# APP TICKETS MTTO

Piloto de tickets de mantenimiento: Producción avisa una falla, Mantenimiento la acepta y la cierra, el sistema crea la orden de trabajo y calcula los KPI por área (%Downtime, MTBF, MTTR, Disponibilidad, Mantenibilidad).

Estado: **piloto en pruebas**. Sin autenticación ni roles. Pensado para red local.

## Requisitos
Python 3.10+ (probado con Flask 3, openpyxl, matplotlib).

## Instalar y correr
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    |  Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```
Abre http://127.0.0.1:5000. La base SQLite se crea sola en `data/ordenes.db`.
En Windows también puedes usar `iniciar.bat`.

## Datos
- `data/ordenes.db` no está en el repositorio: se crea sola al arrancar.
- Si no existe `data/matriz_equipos.xlsx`, la app carga `data/matriz_demo.xlsx` (equipos de ejemplo). También puedes agregar equipos en la pantalla *Equipos*.
- Variable opcional `MTTO_SECRET` para la clave de sesión de Flask.

## Estructura
| Archivo | Función |
|---|---|
| `app.py` | Órdenes manuales, equipos, preventivos, métricas, exportación |
| `tickets.py` | Flujo de tickets (avisar, aceptar, cerrar, cancelar, turnos) |
| `kpi.py`, `kpi_tk.py` | Cálculo de KPI y métricas de respuesta |
| `db.py` | Esquema SQLite, catálogos, configuración |

## Reglas de cálculo
Cada área se mide como un solo equipo. Tiempo programado = días × jornada (1300 min); tiempo muerto = suma de aviso→cierre de todas las órdenes excepto preventivo.
MTTR = DT ÷ N · MTBF = (Programado − DT) ÷ N · %Downtime = DT ÷ Programado.
