# ========================================
# Archivo Único: app.py
# Guarda todo este código en un solo archivo llamado app.py
# y corre el comando: streamlit run app.py
# ========================================

import hashlib
import hmac
import io
import re
import time

import streamlit as st
import pandas as pd
import plotly.graph_objects as go
from datetime import date, datetime
from st_aggrid import AgGrid, DataReturnMode, GridOptionsBuilder
try:
    from supabase import create_client, Client
except ImportError:
    pass

ESTILOS_CATALOGO = [
    '50 Libre', '100 Libre', '200 Libre', '400 Libre', '800 Libre', '1500 Libre',
    '50 Espalda', '100 Espalda', '200 Espalda',
    '50 Pecho', '100 Pecho', '200 Pecho',
    '50 Mariposa', '100 Mariposa', '200 Mariposa',
    '100 IM', '200 IM', '400 IM',
]
ORIGENES_TIEMPO = ["Todos", "Competencia", "Entrenamiento"]

def convertir_tiempo_a_segundos(tiempo_str):
    """Convierte formato MM:SS,MS a float de segundos totales."""
    try:
        # Reemplazamos la coma por punto para que Python lo entienda como decimal
        tiempo_limpio = tiempo_str.replace(',', '.')
        if ':' in tiempo_limpio:
            minutos, resto = tiempo_limpio.split(':')
            return float(int(minutos) * 60 + float(resto))
        return float(tiempo_limpio)
    except Exception:
        return 0.0


def formatear_tiempo_con_icono(row):
    """Devuelve el tiempo formateado con un ícono según el tipo de piscina."""
    tiempo = row.get('tiempo_formateado', row.get('tiempo', ''))
    tipo = str(row.get('tipo_piscina', ''))
    if 'Corta' in tipo:
        return f"🏊 {tiempo}"
    elif 'Larga' in tipo:
        return f"🌊 {tiempo}"
    return str(tiempo)


def segundos_a_tiempo(secs):
    """Convierte segundos (float) al formato MM:SS,MS para mostrar al usuario."""
    try:
        secs = float(secs)
        minutos = int(secs // 60)
        resto = secs - minutos * 60
        return f"{minutos:02d}:{resto:05.2f}".replace('.', ',')
    except:
        return str(secs)


def torneo_corto(valor, max_len=28):
    """Recorta el nombre del torneo para el hover, sin ocupar toda la gráfica."""
    texto = _texto_limpio(valor)
    if not texto:
        return "Sin torneo"
    if len(texto) <= max_len:
        return texto
    return texto[: max_len - 1].rstrip() + "…"


# (edad desde, edad hasta, categoría). La edad es la cumplida al 31 de diciembre.
# Juvenil A1 = 14 y Juvenil A2 = 15.
TRAMOS_CATEGORIA = [
    (8, 8, "Infantil E"),
    (9, 9, "Infantil D"),
    (10, 10, "Infantil C"),
    (11, 11, "Infantil A"),
    (12, 12, "Infantil B1"),
    (13, 13, "Infantil B2"),
    (14, 14, "Juvenil A1"),
    (15, 15, "Juvenil A2"),
    (16, 18, "Juvenil B"),
    (19, 120, "Mayores"),
]


def _anio_entero(valor):
    """Devuelve un año como int, o None si el valor está vacío."""
    if valor is None:
        return None
    try:
        if pd.isna(valor):
            return None
    except TypeError:
        pass
    try:
        return int(float(valor))
    except (TypeError, ValueError):
        return None


def fichas_por_id(nadadores):
    """Nombre de la ficha según su id. Los vacíos no entran."""
    if nadadores is None or getattr(nadadores, "empty", True):
        return {}
    if "id_nadador" not in nadadores.columns or "nombre" not in nadadores.columns:
        return {}
    return {
        clave: nombre
        for clave, nombre in (
            (_anio_entero(i), n) for i, n in zip(nadadores["id_nadador"], nadadores["nombre"])
        )
        if clave is not None
    }


def anio_temporada_actual():
    """Año cuyos 31 de diciembre definen la categoría vigente."""
    return datetime.now().year


def categoria_por_anio_nacimiento(anio_nacimiento, anio_temporada=None):
    """Categoría FECHIDA a partir del año de nacimiento."""
    anio = _anio_entero(anio_nacimiento)
    if anio is None:
        return None
    temporada = int(anio_temporada or anio_temporada_actual())
    edad = temporada - anio
    for desde, hasta, nombre in TRAMOS_CATEGORIA:
        if desde <= edad <= hasta:
            return nombre
    return None


def aplicar_categoria_en_memoria(df):
    """Ajusta la categoría de la copia local solo cuando la fecha de nacimiento ya está guardada."""
    if df is None or df.empty or "fecha_nacimiento" not in df.columns:
        return df
    df = df.copy()
    for i, row in df.iterrows():
        fecha = parse_fecha_nacimiento(row.get("fecha_nacimiento"))
        if not fecha or fecha == "invalid":
            continue
        cat = categoria_por_anio_nacimiento(fecha.year)
        df.at[i, "categoria"] = cat if cat else None
    return df


_ALIAS_COLUMNAS_MARCA = {
    "categoria": "categoria",
    "categoría": "categoria",
    "estilo": "estilo",
    "prueba": "estilo",
    "sexo": "sexo",
    "tiempo_objetivo": "tiempo_objetivo",
    "tiempo": "tiempo_objetivo",
    "tiempo_formateado": "tiempo_objetivo",
    "marca": "tiempo_objetivo",
}
_SEXOS_MARCA = {"masculino": "Masculino", "femenino": "Femenino", "ambos": "Ambos"}


def _estilo_canonico(texto, estilos):
    """Acepta '50 Libre' y también '50m Libre', sin distinguir mayúsculas."""
    bruto = " ".join(str(texto or "").strip().split())
    if not bruto:
        return None
    por_nombre = {e.lower(): e for e in estilos}
    if bruto.lower() in por_nombre:
        return por_nombre[bruto.lower()]
    token = bruto.lower()
    for dist in ("1500", "800", "400", "200", "100", "50"):
        token = token.replace(f"{dist}m", dist)
    token = " ".join(token.split())
    return por_nombre.get(token)


def preparar_carga_marcas(df, categorias, estilos):
    """Valida un CSV o Excel de marcas mínimas.

    Devuelve registros listos para guardar, errores que impiden la carga
    y avisos. Las filas sin tiempo se omiten. No borra marcas existentes.
    """
    trabajo = df.copy()
    trabajo.columns = [str(c).strip().lower() for c in trabajo.columns]
    trabajo = trabajo.rename(columns={c: _ALIAS_COLUMNAS_MARCA[c] for c in trabajo.columns if c in _ALIAS_COLUMNAS_MARCA})
    faltan = [c for c in ("categoria", "estilo", "sexo", "tiempo_objetivo") if c not in trabajo.columns]
    if faltan:
        return [], [f"Faltan columnas: {', '.join(faltan)}. Usa categoria, estilo, sexo y tiempo_objetivo."], []

    cats = {c.lower(): c for c in categorias}
    errores = []
    avisos = []
    vistos = {}
    for pos, (_, row) in enumerate(trabajo.iterrows()):
        fila = pos + 2
        tiempo_raw = row.get("tiempo_objetivo")
        if pd.isna(tiempo_raw) or not str(tiempo_raw).strip():
            continue
        cat_in = str(row.get("categoria") or "").strip()
        est_in = str(row.get("estilo") or "").strip()
        sexo_in = str(row.get("sexo") or "").strip()
        cat = cats.get(cat_in.lower())
        est = _estilo_canonico(est_in, estilos)
        sexo = _SEXOS_MARCA.get(sexo_in.lower())
        problemas = []
        if not cat:
            problemas.append(f"categoría '{cat_in}'")
        if not est:
            problemas.append(f"estilo '{est_in}'")
        if not sexo:
            problemas.append(f"sexo '{sexo_in}'")
        secs = convertir_tiempo_a_segundos(str(tiempo_raw).strip())
        if secs <= 0:
            problemas.append(f"tiempo '{tiempo_raw}'")
        if problemas:
            errores.append(f"Fila {fila}: " + ", ".join(problemas) + ".")
            continue
        clave = (cat, est, sexo)
        if clave in vistos:
            avisos.append(f"Fila {fila}: {cat} / {est} / {sexo} está repetida. Se usa este tiempo.")
        vistos[clave] = {
            "categoria": cat,
            "estilo": est,
            "sexo": sexo,
            "tiempo_objetivo": str(tiempo_raw).strip(),
            "segundos_objetivo": secs,
        }
    return list(vistos.values()), errores, avisos


GRUPOS_INICIALES = ["Competitivo", "Precompetitivo", "Formativo", "Elite", "Master"]


def _texto_limpio(valor):
    if valor is None:
        return ""
    try:
        if pd.isna(valor):
            return ""
    except TypeError:
        pass
    texto = str(valor).strip()
    return "" if texto.lower() in ("none", "nan") else texto


def texto_observacion_guardado(motivo, detalle):
    """La nota libre manda. Si solo había un motivo antiguo, se muestra ese texto."""
    detalle = _texto_limpio(detalle)
    if detalle:
        return detalle
    motivo = _texto_limpio(motivo)
    if motivo in ("", "—", "Otro"):
        return ""
    return motivo


def marca_inicial(estado, motivo, detalle):
    """Una fila ya guardada vuelve como completa, parcial o ausencia, y su nota."""
    texto = texto_observacion_guardado(motivo, detalle)
    estado = str(estado or "").strip()
    if estado == "Parcial" or (estado in ("Presente", "Completa") and texto):
        return "parcial", texto
    if estado in ("Presente", "Completa"):
        return "completa", ""
    if estado == "Ausente":
        return "ausente", ""
    return "", ""


def marcar_asistencia_exclusiva(prefijo, elegida):
    """Si se marca una casilla, las otras dos de esa fila quedan vacías."""
    if not st.session_state.get(f"{prefijo}_{elegida}"):
        return
    for marca in ("completa", "parcial", "ausente"):
        if marca != elegida:
            st.session_state[f"{prefijo}_{marca}"] = False
    if elegida != "parcial":
        st.session_state[f"{prefijo}_nota"] = ""


def filas_asistencia_para_guardar(df, fecha):
    """Arma las filas a guardar. Si hay errores, no devuelve registros."""
    errores = []
    recs = []
    for _, row in df.iterrows():
        nombre = _texto_limpio(row.get("nombre")) or "Nadador"
        marcas = [
            etiqueta
            for campo, etiqueta in (
                ("completa", "Completa"),
                ("parcial", "Parcial"),
                ("ausente", "Ausente"),
            )
            if bool(row.get(campo))
        ]
        if len(marcas) != 1:
            errores.append(f"{nombre}: marca una sola opción, completa, parcial o ausencia.")
            continue
        estado = marcas[0]
        nota = _texto_limpio(row.get("observacion"))
        if estado != "Parcial":
            nota = ""
        elif not nota:
            errores.append(f"{nombre}: escribe la observación de la asistencia parcial.")
            continue
        id_nad = _anio_entero(row.get("id_nadador"))
        if id_nad is None:
            continue
        recs.append({
            "id_nadador": id_nad,
            "fecha": fecha,
            "estado": estado,
            "motivo": None,
            "observacion": nota or None,
        })
    if errores:
        return [], errores
    return recs, []


def _resumen_asistencia(recs, fecha):
    completas = sum(1 for r in recs if r["estado"] == "Completa")
    parciales = sum(1 for r in recs if r["estado"] == "Parcial")
    ausentes = sum(1 for r in recs if r["estado"] == "Ausente")
    return (
        f"Asistencia del {fecha.strftime('%d-%m-%Y')}: "
        f"{completas} completa(s), {parciales} parcial(es), {ausentes} ausente(s)."
    )


def mover_asistencia_grupo(fecha_origen, fecha_destino, ids_nadador, grupo=None):
    """Mueve la lista de un grupo de una fecha a otra sin perder marcas.

    Devuelve (ok, mensaje). Si hay conflicto en la fecha destino, no cambia nada.
    """
    origen = _texto_limpio(fecha_origen)
    destino = _texto_limpio(fecha_destino)
    ids = sorted({i for i in (_anio_entero(x) for x in (ids_nadador or [])) if i is not None})
    if not origen or not destino:
        return False, "Falta la fecha de origen o la nueva fecha."
    if origen == destino:
        return False, "La nueva fecha es la misma que la actual."
    if not ids:
        return False, "No hay nadadores del grupo para mover en esa fecha."

    supabase = init_connection()
    if supabase is None:
        return False, "Sin conexión a la base de datos."

    try:
        filas = (
            supabase.table("asistencias")
            .select("id,id_nadador,fecha,estado,motivo,observacion")
            .eq("fecha", origen)
            .in_("id_nadador", ids)
            .execute()
            .data
            or []
        )
    except Exception as e:
        return False, f"No se pudo leer la asistencia del día: {e}"

    if not filas:
        return False, "No hay asistencia guardada de este grupo en la fecha actual."

    try:
        conflictos = (
            supabase.table("asistencias")
            .select("id_nadador")
            .eq("fecha", destino)
            .in_("id_nadador", [r["id_nadador"] for r in filas])
            .execute()
            .data
            or []
        )
    except Exception as e:
        return False, f"No se pudo revisar la fecha destino: {e}"

    if conflictos:
        return (
            False,
            "No se movió la lista: en la nueva fecha ya hay asistencia de alguien de este grupo. "
            "Abre ese día, corrige o borra esas marcas, y vuelve a intentar.",
        )

    try:
        for fila in filas:
            rid = _anio_entero(fila.get("id"))
            if rid is None:
                continue
            supabase.table("asistencias").update({"fecha": destino}).eq("id", rid).execute()
    except Exception as e:
        return False, f"Error al mover la asistencia: {e}"

    if grupo:
        try:
            notas = (
                supabase.table("incidencias_clase")
                .select("id")
                .eq("fecha", origen)
                .eq("grupo", str(grupo))
                .execute()
                .data
                or []
            )
            for nota in notas:
                nid = _anio_entero(nota.get("id"))
                if nid is None:
                    continue
                supabase.table("incidencias_clase").update({"fecha": destino}).eq("id", nid).execute()
            fresco = supabase.table("incidencias_clase").select("*").execute().data
            st.session_state.incidencias_df = (
                pd.DataFrame(fresco)
                if fresco
                else pd.DataFrame(columns=["id", "fecha", "grupo", "tipo", "id_nadador", "descripcion"])
            )
        except Exception:
            # La lista ya se movió; la incidencia se puede reescribir a mano si falla.
            pass

    return (
        True,
        f"Lista movida: {len(filas)} marca(s) del {origen} pasaron al {destino}.",
    )


def borrar_asistencia_grupo(fecha, ids_nadador, grupo=None):
    """Elimina la lista del grupo en esa fecha (día sin clase / tomada por error).

    Devuelve (ok, mensaje). Solo borra nadadores del grupo indicado.
    """
    fecha_str = _texto_limpio(fecha)
    ids = sorted({i for i in (_anio_entero(x) for x in (ids_nadador or [])) if i is not None})
    if not fecha_str:
        return False, "Falta la fecha a limpiar."
    if not ids:
        return False, "No hay nadadores del grupo para borrar en esa fecha."

    supabase = init_connection()
    if supabase is None:
        return False, "Sin conexión a la base de datos."

    try:
        filas = (
            supabase.table("asistencias")
            .select("id")
            .eq("fecha", fecha_str)
            .in_("id_nadador", ids)
            .execute()
            .data
            or []
        )
    except Exception as e:
        return False, f"No se pudo leer la asistencia del día: {e}"

    if not filas:
        return False, "No hay asistencia guardada de este grupo en esa fecha."

    try:
        for fila in filas:
            rid = _anio_entero(fila.get("id"))
            if rid is None:
                continue
            supabase.table("asistencias").delete().eq("id", rid).execute()
    except Exception as e:
        return False, f"Error al borrar la asistencia: {e}"

    if grupo:
        try:
            notas = (
                supabase.table("incidencias_clase")
                .select("id")
                .eq("fecha", fecha_str)
                .eq("grupo", str(grupo))
                .execute()
                .data
                or []
            )
            for nota in notas:
                nid = _anio_entero(nota.get("id"))
                if nid is None:
                    continue
                supabase.table("incidencias_clase").delete().eq("id", nid).execute()
            fresco = supabase.table("incidencias_clase").select("*").execute().data
            st.session_state.incidencias_df = (
                pd.DataFrame(fresco)
                if fresco
                else pd.DataFrame(columns=["id", "fecha", "grupo", "tipo", "id_nadador", "descripcion"])
            )
        except Exception:
            pass

    return True, f"Lista borrada: {len(filas)} marca(s) del {fecha_str} se quitaron del grupo."


MESES = [
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
]


def _estado_asistencia(valor):
    """Une el nombre viejo Presente con Completa."""
    texto = _texto_limpio(valor)
    if texto in ("Presente", "Completa"):
        return "Completa"
    if texto == "Parcial":
        return "Parcial"
    if texto == "Ausente":
        return "Ausente"
    return ""


def _fecha_corta(valor):
    fecha = parse_fecha_nacimiento(valor)
    if not fecha or fecha == "invalid":
        return _texto_limpio(valor)
    return fecha.strftime("%d/%m/%Y")


def leer_asistencias_entre(inicio, fin):
    """Listas guardadas desde inicio inclusive hasta fin exclusive."""
    vacio = pd.DataFrame(columns=["id_nadador", "fecha", "estado", "observacion"])
    supabase = init_connection()
    if supabase is None:
        return vacio
    try:
        data = (
            supabase.table("asistencias")
            .select("id_nadador,fecha,estado,observacion")
            .gte("fecha", inicio.isoformat())
            .lt("fecha", fin.isoformat())
            .execute()
            .data
            or []
        )
        return pd.DataFrame(data) if data else vacio
    except Exception as e:
        st.warning(f"No se pudo leer la asistencia del mes: {e}")
        return vacio


def resumen_asistencia_mes(asistencias, nadadores):
    """Porcentaje de cada nadador sobre las listas en las que él aparece."""
    columnas = ["Nadador", "Grupo", "Tomas", "Completa", "Parcial", "Ausencia", "Asistencia %"]
    detalle_cols = ["Fecha", "Nadador", "Grupo", "Estado", "Observación"]
    if nadadores is None or nadadores.empty or "id_nadador" not in nadadores.columns:
        return pd.DataFrame(columns=columnas), pd.DataFrame(columns=detalle_cols)
    fichas = nadadores.copy()
    fichas["id_nadador"] = fichas["id_nadador"].map(_anio_entero)
    fichas = fichas[fichas["id_nadador"].notna()]
    nombres = dict(zip(fichas["id_nadador"], fichas["nombre"].map(_texto_limpio)))
    grupos = {
        i: _texto_limpio(g)
        for i, g in zip(fichas["id_nadador"], fichas.get("grupo", pd.Series(dtype=str)))
    }
    marcas = asistencias.copy() if isinstance(asistencias, pd.DataFrame) else pd.DataFrame()
    if not marcas.empty and "id_nadador" in marcas.columns:
        marcas["id_nadador"] = marcas["id_nadador"].map(_anio_entero)
        marcas = marcas[marcas["id_nadador"].isin(nombres)]
        marcas["estado_norm"] = marcas["estado"].map(_estado_asistencia) if "estado" in marcas.columns else ""
        marcas = marcas[marcas["estado_norm"] != ""]
    else:
        marcas = pd.DataFrame(columns=["id_nadador", "fecha", "estado_norm", "observacion"])
    filas = []
    for id_nad, nombre in sorted(nombres.items(), key=lambda par: par[1].lower()):
        propias = marcas[marcas["id_nadador"] == id_nad] if not marcas.empty else marcas
        tomas = int(propias["fecha"].nunique()) if not propias.empty else 0
        completas = int((propias["estado_norm"] == "Completa").sum()) if tomas else 0
        parciales = int((propias["estado_norm"] == "Parcial").sum()) if tomas else 0
        ausencias = int((propias["estado_norm"] == "Ausente").sum()) if tomas else 0
        porcentaje = round(100 * (completas + parciales) / tomas, 1) if tomas else None
        filas.append({
            "Nadador": nombre,
            "Grupo": grupos.get(id_nad, ""),
            "Tomas": tomas,
            "Completa": completas,
            "Parcial": parciales,
            "Ausencia": ausencias,
            "Asistencia %": porcentaje,
        })
    resumen = pd.DataFrame(filas, columns=columnas)
    if not resumen.empty:
        resumen = resumen.sort_values(
            by=["Asistencia %", "Nadador"], ascending=[True, True], na_position="last"
        ).reset_index(drop=True)
    if marcas.empty:
        detalle = pd.DataFrame(columns=detalle_cols)
    else:
        detalle = pd.DataFrame({
            "Fecha": marcas["fecha"].map(_fecha_corta),
            "Nadador": marcas["id_nadador"].map(nombres),
            "Grupo": marcas["id_nadador"].map(grupos),
            "Estado": marcas["estado_norm"],
            "Observación": marcas["observacion"].map(_texto_limpio) if "observacion" in marcas.columns else "",
            "_orden": marcas["fecha"].map(parse_fecha_nacimiento),
        })
        detalle = detalle.sort_values(by=["_orden", "Nadador"], na_position="last").drop(columns=["_orden"])
        detalle = detalle.reset_index(drop=True)
    return resumen, detalle


def excel_asistencia_mes(resumen, detalle):
    """Libro con el resumen del mes y el detalle de cada lista."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        resumen.to_excel(writer, index=False, sheet_name="Resumen")
        detalle.to_excel(writer, index=False, sheet_name="Detalle")
    return buffer.getvalue()


def parse_fecha_nacimiento(valor):
    """Acepta DD/MM/AAAA. Devuelve date, None si está vacío, o 'invalid'."""
    texto = _texto_limpio(valor)
    if not texto:
        return None
    if hasattr(valor, "year") and hasattr(valor, "month") and hasattr(valor, "day"):
        try:
            return datetime(valor.year, valor.month, valor.day).date()
        except (TypeError, ValueError):
            return "invalid"
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(texto[:10], fmt).date()
        except ValueError:
            continue
    return "invalid"


def valores_calculados_de_nacimiento(valor, anio_temporada=None):
    """Edad al 31 de diciembre y categoría FECHIDA. None si la fecha no está completa."""
    fecha = parse_fecha_nacimiento(valor)
    if not fecha or fecha == "invalid":
        return None, None
    temporada = int(anio_temporada or anio_temporada_actual())
    edad = temporada - fecha.year
    if edad < 0:
        return None, None
    return edad, categoria_por_anio_nacimiento(fecha.year, temporada)


def con_edad_y_categoria(df):
    """Completa edad y categoría a partir de la fecha. Sin fecha válida, ambas quedan vacías."""
    df = df.copy()
    edades = []
    categorias = []
    for _, row in df.iterrows():
        fecha = parse_fecha_nacimiento(row.get("fecha_nacimiento"))
        if fecha and fecha != "invalid":
            edad, cat = valores_calculados_de_nacimiento(fecha)
            edades.append("" if edad is None else str(int(edad)))
            categorias.append(cat or "")
        else:
            edades.append("")
            categorias.append("")
    df["edad"] = edades
    df["categoria"] = categorias
    return df


COLOR_CELDA_EDITABLE = "#ffffff"
COLOR_CELDA_BLOQUEADA = "#d9dde3"


def presentacion_perfiles(df, solo_lectura):
    """Fondo blanco en lo editable y gris en edad, categoría y el resto bloqueado."""
    bloqueadas = set(df.columns) if solo_lectura else {"edad", "categoria"}

    def pintar(columna):
        color = COLOR_CELDA_BLOQUEADA if columna.name in bloqueadas else COLOR_CELDA_EDITABLE
        return [f"background-color: {color}"] * len(columna)

    return df.style.apply(pintar, axis=0)


TEXTO_TABLA_PERFILES = {
    "filterOoo": "Filtrar...",
    "contains": "Contiene",
    "notContains": "No contiene",
    "equals": "Igual a",
    "notEqual": "Distinto de",
    "startsWith": "Empieza con",
    "endsWith": "Termina con",
    "blank": "Vacío",
    "notBlank": "Con dato",
    "andCondition": "Y",
    "orCondition": "O",
    "applyFilter": "Aplicar",
    "resetFilter": "Restablecer",
    "clearFilter": "Limpiar",
    "cancelFilter": "Cancelar",
    "sortAscending": "Ordenar A → Z",
    "sortDescending": "Ordenar Z → A",
    "sortUnSort": "Quitar orden",
    "empty": "Elegir",
}


def grilla_perfiles(df, opciones_grupo, puede_editar, clave):
    """Tabla con filtro y orden en cada encabezado. No borra las filas ocultas."""
    trabajo = df.copy()
    trabajo["id_nadador"] = trabajo["id_nadador"].map(
        lambda v: "" if _anio_entero(v) is None else str(_anio_entero(v))
    )
    for col in ("nombre", "fecha_nacimiento", "edad", "categoria", "grupo", "sexo"):
        trabajo[col] = trabajo[col].map(lambda v: "" if not _texto_limpio(v) else _texto_limpio(v))
    trabajo["activo"] = trabajo["activo"].map(lambda v: bool(es_nadador_activo(v)))
    color_editable = COLOR_CELDA_EDITABLE if puede_editar else COLOR_CELDA_BLOQUEADA
    gb = GridOptionsBuilder.from_dataframe(trabajo)
    gb.configure_default_column(
        filter=True,
        sortable=True,
        resizable=True,
        editable=puede_editar,
        suppressMenuHide=True,
        floatingFilter=False,
        minWidth=88,
        flex=1,
    )
    gb.configure_column("nombre", header_name="Nombre", flex=2, minWidth=160, cellStyle={"backgroundColor": color_editable})
    gb.configure_column("fecha_nacimiento", header_name="Fecha de nacimiento", minWidth=130, cellStyle={"backgroundColor": color_editable})
    gb.configure_column("edad", header_name="Edad", editable=False, minWidth=72, cellStyle={"backgroundColor": COLOR_CELDA_BLOQUEADA})
    gb.configure_column("categoria", header_name="Categoría", editable=False, minWidth=120, cellStyle={"backgroundColor": COLOR_CELDA_BLOQUEADA})
    gb.configure_column(
        "grupo",
        header_name="Grupo",
        editable=puede_editar,
        cellEditor="agSelectCellEditor",
        cellEditorParams={"values": [g for g in opciones_grupo if g]},
        cellStyle={"backgroundColor": color_editable},
    )
    gb.configure_column(
        "sexo",
        header_name="Sexo",
        editable=puede_editar,
        cellEditor="agSelectCellEditor",
        cellEditorParams={"values": ["Femenino", "Masculino"]},
        cellStyle={"backgroundColor": color_editable},
    )
    gb.configure_column(
        "activo",
        header_name="Activo",
        editable=puede_editar,
        cellRenderer="agCheckboxCellRenderer",
        cellEditor="agCheckboxCellEditor",
        cellStyle={"backgroundColor": color_editable},
        minWidth=110,
    )
    gb.configure_column("id_nadador", hide=True)
    gb.configure_grid_options(
        localeText=TEXTO_TABLA_PERFILES,
        stopEditingWhenCellsLoseFocus=True,
        singleClickEdit=True,
        accentedSort=True,
        animateRows=False,
        headerHeight=42,
        rowHeight=36,
        autoSizeStrategy={"type": "fitGridWidth"},
    )
    alto = min(680, 110 + 36 * max(len(trabajo), 6))
    respuesta = AgGrid(
        trabajo,
        gridOptions=gb.build(),
        height=alto,
        data_return_mode=DataReturnMode.AS_INPUT,
        update_on=["cellValueChanged"],
        server_sync_strategy="client_wins",
        theme="streamlit",
        show_toolbar=False,
        show_search=False,
        show_download_button=False,
        enable_enterprise_modules=False,
        key=clave,
    )
    datos = getattr(respuesta, "data", None)
    if not isinstance(datos, pd.DataFrame):
        return trabajo
    return datos


def es_cumpleanos(fecha_nacimiento, fecha_clase):
    """El día y el mes de la clase coinciden con el nacimiento. El año no importa."""
    fecha = parse_fecha_nacimiento(fecha_nacimiento)
    if not fecha or fecha == "invalid" or fecha_clase is None:
        return False
    return fecha.month == fecha_clase.month and fecha.day == fecha_clase.day


def nombre_en_lista(nombre, fecha_nacimiento, fecha_clase):
    nombre = _texto_limpio(nombre) or "Nadador"
    if es_cumpleanos(fecha_nacimiento, fecha_clase):
        return f"{nombre} 🎂🥳"
    return nombre


def formatear_fecha_nacimiento(valor):
    fecha = parse_fecha_nacimiento(valor)
    if not fecha or fecha == "invalid":
        return ""
    return fecha.strftime("%d/%m/%Y")


def catalogo_grupos(grupos_df, nadadores_df):
    """La tabla de grupos manda. Si todavía no existe, se usan los grupos iniciales y los de las fichas."""
    nombres = []
    tiene_catalogo = False
    if grupos_df is not None and not getattr(grupos_df, "empty", True) and "nombre" in grupos_df.columns:
        for nombre in grupos_df["nombre"].tolist():
            nombre = _texto_limpio(nombre)
            if nombre and nombre not in nombres:
                nombres.append(nombre)
                tiene_catalogo = True
    if not tiene_catalogo:
        nombres.extend(GRUPOS_INICIALES)
    if nadadores_df is not None and not getattr(nadadores_df, "empty", True) and "grupo" in nadadores_df.columns:
        for nombre in nadadores_df["grupo"].dropna().tolist():
            nombre = _texto_limpio(nombre)
            if nombre and nombre not in nombres:
                nombres.append(nombre)
    return nombres


def cambios_de_grupos(filas):
    """Separa renombres y grupos nuevos. Un nombre vacío o repetido detiene el guardado."""
    errores = []
    renombres = []
    agregados = []
    vistos = []
    for fila in filas:
        anterior = _texto_limpio(fila.get("anterior"))
        nombre = _texto_limpio(fila.get("nombre"))
        if not nombre:
            if anterior:
                errores.append(f"El grupo «{anterior}» no puede quedar sin nombre.")
            continue
        if nombre in vistos:
            errores.append(f"El nombre «{nombre}» está repetido.")
            continue
        vistos.append(nombre)
        if not anterior:
            agregados.append(nombre)
        elif nombre != anterior:
            renombres.append((anterior, nombre))
    if errores:
        return [], [], errores
    return renombres, agregados, errores


def lista_grupos():
    return catalogo_grupos(
        st.session_state.get("grupos_df"),
        st.session_state.get("nadadores_df"),
    )


def es_nadador_activo(valor):
    """Sin la columna, o con el valor vacío, el nadador sigue visible."""
    if valor is None:
        return True
    try:
        if pd.isna(valor):
            return True
    except TypeError:
        pass
    if isinstance(valor, str):
        return valor.strip().lower() not in ("false", "0", "no", "inactivo")
    return bool(valor)


def filtrar_nadadores_activos(df):
    if df is None or df.empty or "activo" not in df.columns:
        return df
    return df.loc[df["activo"].map(es_nadador_activo)].copy()


def _secreto_sesion():
    """La firma usa la llave del servidor. No va en el repositorio ni en la cookie."""
    try:
        if "supabase" in st.secrets:
            key = st.secrets["supabase"].get("SUPABASE_KEY", "")
        else:
            key = st.secrets.get("SUPABASE_KEY", "")
        if key:
            return str(key)
    except Exception:
        pass
    return "acuatico-local-demo"


def firmar_sesion(id_usuario, secreto, ahora=None, dias=14):
    expira = int((ahora if ahora is not None else time.time()) + dias * 86400)
    mensaje = f"{int(id_usuario)}.{expira}"
    firma = hmac.new(secreto.encode(), mensaje.encode(), hashlib.sha256).hexdigest()
    return f"{mensaje}.{firma}"


def leer_sesion(token, secreto, ahora=None):
    partes = str(token or "").split(".")
    if len(partes) != 3:
        return None
    mensaje = f"{partes[0]}.{partes[1]}"
    firma = hmac.new(secreto.encode(), mensaje.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(firma, partes[2]):
        return None
    try:
        expira = int(partes[1])
        uid = int(partes[0])
    except ValueError:
        return None
    if expira < int(ahora if ahora is not None else time.time()):
        return None
    return uid


def _token_de_url():
    try:
        valor = st.query_params.get("sesion", "")
    except Exception:
        return ""
    if isinstance(valor, (list, tuple)):
        valor = valor[-1] if valor else ""
    return str(valor or "")


def _token_de_cookie():
    try:
        return str(st.context.cookies.get("acuatico_sesion", "") or "")
    except Exception:
        return ""


def sincronizar_cookie_sesion(token="", borrar=False):
    try:
        import streamlit.components.v1 as components
    except Exception:
        return
    max_age = 0 if borrar else 14 * 24 * 3600
    valor = "" if borrar else str(token)
    try:
        components.html(
            f"""<script>
            (function () {{
              var valor = "acuatico_sesion=" + encodeURIComponent({valor!r});
              var extra = "; path=/; max-age={max_age}; SameSite=Lax";
              var proto = "http:";
              try {{ proto = window.parent.location.protocol; }} catch (e) {{
                try {{ proto = location.protocol; }} catch (e2) {{}}
              }}
              if (proto === "https:") extra += "; Secure";
              var cookie = valor + extra;
              try {{ document.cookie = cookie; }} catch (e) {{}}
              try {{ window.parent.document.cookie = cookie; }} catch (e) {{}}
            }})();
            </script>""",
            height=0,
            width=0,
        )
    except Exception:
        return


def anclar_sesion(id_usuario):
    """Deja el ingreso en la dirección de la página para que recargar no cierre la sesión."""
    uid = _anio_entero(id_usuario)
    if uid is None:
        return ""
    secreto = _secreto_sesion()
    actual = _token_de_url()
    if leer_sesion(actual, secreto) != uid:
        actual = firmar_sesion(uid, secreto)
        try:
            st.query_params["sesion"] = actual
        except Exception:
            pass
    sincronizar_cookie_sesion(actual)
    return actual


def cerrar_sesion_guardada():
    sincronizar_cookie_sesion(borrar=True)
    try:
        if "sesion" in st.query_params:
            del st.query_params["sesion"]
    except Exception:
        pass


def restaurar_usuario(token, usuarios_df):
    uid = leer_sesion(token, _secreto_sesion())
    if uid is None or usuarios_df is None or usuarios_df.empty or "id_usuario" not in usuarios_df.columns:
        return None
    ids = usuarios_df["id_usuario"].map(_anio_entero)
    match = usuarios_df.loc[ids == uid]
    if match.empty:
        return None
    user = match.iloc[0]
    try:
        autorizado = bool(user.get("validado")) or user.get("rol") == "Master"
    except Exception:
        autorizado = user.get("rol") == "Master"
    if not autorizado:
        return None
    return user


def cuenta_debe_cambiar_clave(user):
    """Verdadero solo si la cuenta fue creada con clave temporal y aún no la cambió."""
    if user is None:
        return False
    if not isinstance(user, dict) and hasattr(user, "to_dict"):
        user = user.to_dict()
    if not isinstance(user, dict):
        return False
    valor = user.get("debe_cambiar_clave")
    if valor is None:
        return False
    try:
        if pd.isna(valor):
            return False
    except (TypeError, ValueError):
        pass
    if isinstance(valor, str):
        return valor.strip().lower() in {"true", "1", "t", "si", "sí", "yes"}
    return bool(valor)


def _aplicar_clave_en_sesion(uid, nueva):
    df = st.session_state.usuarios_df
    if df is not None and not df.empty and "id_usuario" in df.columns:
        mask = df["id_usuario"].map(_anio_entero) == uid
        df.loc[mask, "clave"] = nueva
        if "debe_cambiar_clave" in df.columns:
            df.loc[mask, "debe_cambiar_clave"] = False
    info = st.session_state.user_info
    if isinstance(info, dict):
        info["clave"] = nueva
        info["debe_cambiar_clave"] = False


def guardar_clave_propia(nueva, repetida):
    """La persona cambia su propia clave. No muestra la anterior."""
    if not nueva:
        return False, "Escribe la nueva contraseña."
    if nueva != repetida:
        return False, "Las dos contraseñas no coinciden."
    info = st.session_state.user_info if isinstance(st.session_state.user_info, dict) else {}
    if cuenta_debe_cambiar_clave(info) and nueva == info.get("clave"):
        return False, "La contraseña nueva tiene que ser distinta de la temporal."
    uid = _anio_entero(info.get("id_usuario"))
    if uid is None:
        return False, "No se encontró la cuenta para actualizar."
    supabase = init_connection()
    if supabase:
        try:
            supabase.table("usuarios").update(
                {"clave": nueva, "debe_cambiar_clave": False}
            ).eq("id", uid).execute()
        except Exception as e:
            if "debe_cambiar_clave" not in str(e):
                return False, f"No se pudo cambiar la contraseña: {e}"
            try:
                supabase.table("usuarios").update({"clave": nueva}).eq("id", uid).execute()
            except Exception as e2:
                return False, f"No se pudo cambiar la contraseña: {e2}"
    _aplicar_clave_en_sesion(uid, nueva)
    return True, "Contraseña actualizada."


# --- Configuración de la página ---
st.set_page_config(
    page_title="Club de Natación Acuático Valdivia",
    page_icon="🏊", # Puedes cambiar esto por la ruta a tu logo si quieres que sea el ícono de la pestaña
    layout="wide",
    initial_sidebar_state="collapsed"
)

# --- Ocultar elementos de UI de Streamlit y estilos del menú ---
hide_streamlit_style = """
    <style>
    #MainMenu {visibility: hidden;}
    footer {visibility: hidden;}
    /* header no se oculta para no perder el menú hamburguesa en móviles */
    /* Reduce el espacio en la parte superior */
    .st-emotion-cache-18ni7ap {
        padding-top: 1rem;
    }
    /* Solapas tipo carpeta. El primer grupo vale en local; el segundo, en la app publicada. */
    .block-container {
        padding-bottom: 4.5rem;
    }
    p, .stCaption, [data-testid="stMarkdown"] {
        overflow-wrap: break-word;
    }
    .stTabs [data-baseweb="tab-list"],
    .stTabs [role="tablist"] {
        gap: 6px;
        border-bottom: 2px solid #c5d4e8;
        padding-top: 8px;
        overflow-x: auto;
        flex-wrap: nowrap;
    }
    .stTabs [role="tablist"]::after {
        display: none !important;
    }
    .stTabs [data-baseweb="tab"],
    .stTabs [role="tab"] {
        margin-top: 8px;
        height: auto !important;
        border-radius: 14px 14px 0 0 !important;
        border: 1px solid #d5deea !important;
        border-bottom: none !important;
        background: #e7eef6 !important;
        padding: 0.55rem 1rem !important;
        color: #3d4d63 !important;
        box-shadow: none !important;
        white-space: nowrap;
        flex: 0 0 auto;
    }
    .stTabs [role="tab"] p {
        color: #3d4d63 !important;
        font-weight: 500 !important;
    }
    .stTabs [data-baseweb="tab"][aria-selected="true"],
    .stTabs [role="tab"][aria-selected="true"],
    .stTabs [role="tab"][data-selected] {
        margin-top: 0;
        background: #ffffff !important;
        color: #0b4f9c !important;
        font-weight: 700 !important;
        border-color: #b7cbe4 !important;
        box-shadow: 0 -7px 16px rgba(20, 50, 90, 0.18), 5px 0 10px rgba(20, 50, 90, 0.06) !important;
        position: relative;
        z-index: 2;
    }
    .stTabs [role="tab"][aria-selected="true"] p,
    .stTabs [role="tab"][data-selected] p {
        color: #0b4f9c !important;
        font-weight: 700 !important;
    }
    .stTabs [data-baseweb="tab-highlight"],
    .stTabs .react-aria-SelectionIndicator {
        background-color: transparent !important;
        display: none !important;
    }
    .stTabs [data-baseweb="tab-panel"],
    .stTabs [role="tabpanel"] {
        background: #ffffff;
        border: 1px solid #d5deea;
        border-top: none;
        border-radius: 0 0 12px 12px;
        padding-top: 0.6rem;
        box-shadow: 0 10px 18px rgba(20, 50, 90, 0.07);
    }
    @media (min-width: 761px) {
        [class*="st-key-asist-fila"] [data-testid="stCheckbox"] label > div:last-child {
            display: none;
        }
    }
    @media (max-width: 760px) {
        .block-container {
            padding-left: 0.7rem !important;
            padding-right: 0.7rem !important;
        }
        h1 { font-size: 1.45rem !important; }
        h2 { font-size: 1.2rem !important; }
        .stTabs [data-baseweb="tab"],
        .stTabs [role="tab"] {
            padding: 0.4rem 0.55rem !important;
            font-size: 0.78rem !important;
        }
        [data-testid="stHorizontalBlock"] {
            flex-wrap: wrap !important;
            gap: 0.35rem 0.4rem !important;
        }
        [data-testid="stColumn"] {
            flex: 1 1 150px !important;
            width: auto !important;
            min-width: min(100%, 150px) !important;
        }
        .st-key-asist-cabecera { display: none !important; }
        [class*="st-key-asist-fila"] [data-testid="stHorizontalBlock"] {
            align-items: end;
        }
        [class*="st-key-asist-fila"] [data-testid="stColumn"]:nth-child(1),
        [class*="st-key-asist-fila"] [data-testid="stColumn"]:nth-child(5) {
            flex: 1 1 100% !important;
            width: 100% !important;
            min-width: 100% !important;
        }
        [class*="st-key-asist-fila"] [data-testid="stColumn"]:nth-child(2),
        [class*="st-key-asist-fila"] [data-testid="stColumn"]:nth-child(3),
        [class*="st-key-asist-fila"] [data-testid="stColumn"]:nth-child(4) {
            flex: 1 1 30% !important;
            width: 30% !important;
            min-width: 0 !important;
        }
    }
    .footer {
        position: fixed;
        left: 0;
        bottom: 0;
        width: 100%;
        background-color: transparent;
        color: #888;
        text-align: center;
        padding: 10px;
        font-size: 14px;
        z-index: 100;
        pointer-events: none;
    }
    .footer p { margin: 0; pointer-events: auto; }
    .footer a {
        color: #007bff;
        text-decoration: none;
        font-weight: bold;
    }
    .footer a:hover {
        text-decoration: underline;
    }
    </style>
    <div class="footer">
        <p>Desarrollado por <a href="https://www.linkedin.com/in/marcocede" target="_blank">Marco Cedeño</a></p>
    </div>
"""
st.markdown(hide_streamlit_style, unsafe_allow_html=True)


# --- Datos de ejemplo (luego vendrán de la BD) ---
@st.cache_resource
def init_connection():
    try:
        if "supabase" in st.secrets:
            url = st.secrets["supabase"].get("SUPABASE_URL", "")
            key = st.secrets["supabase"].get("SUPABASE_KEY", "")
        else:
            url = st.secrets.get("SUPABASE_URL", "")
            key = st.secrets.get("SUPABASE_KEY", "")
            
        if "LLAVE_ANON" in key or "URL_DE_TU_PROYECTO" in url or not url: 
            return None
        return create_client(url, key)
    except Exception: return None

def cargar_datos():
    """Carga datos desde Supabase o usa simulados si no hay conexión."""
    supabase = init_connection()

    # Columnas por defecto de las nuevas tablas
    _cols_inc   = ['id','fecha','grupo','tipo','id_nadador','descripcion']
    _cols_tst   = ['id','nombre','fecha','grupo','descripcion']
    _cols_res   = ['id','id_test','id_nadador','resultado','observaciones']
    _cols_dfis  = ['id','id_nadador','fecha','estatura_cm','peso_kg','envergadura_cm','talla_sentado_cm','porc_grasa','observaciones']
    _cols_tent  = ['id','id_nadador','fecha','prueba','tiempo_formateado','segundos_totales','serie','tipo_piscina','observaciones']

    def _safe(tbl, cols):
        """Carga una tabla tolerando que no exista aún."""
        try:
            data = supabase.table(tbl).select("*").execute().data
            return pd.DataFrame(data) if data else pd.DataFrame(columns=cols)
        except Exception:
            return pd.DataFrame(columns=cols)

    if supabase:
        try:
            usu = supabase.table("usuarios").select("*").execute().data
            nad = supabase.table("nadadores").select("*").execute().data
            tie = supabase.table("tiempos").select("*").execute().data
            mar = supabase.table("marcas_minimas").select("*").execute().data

            u_df = pd.DataFrame(usu) if usu else pd.DataFrame(columns=['id', 'nombre', 'email', 'rol', 'validado', 'grupos_asignados', 'clave'])
            n_df = pd.DataFrame(nad) if nad else pd.DataFrame(columns=['id', 'nombre', 'grupo', 'categoria', 'sexo', 'fecha_nacimiento'])
            t_df = pd.DataFrame(tie) if tie else pd.DataFrame(columns=['id', 'id_nadador', 'fecha', 'lugar', 'estilo', 'tiempo_formateado', 'segundos_totales', 'tipo_piscina'])
            m_df = pd.DataFrame(mar) if mar else pd.DataFrame(columns=['categoria', 'estilo', 'sexo', 'segundos'])

            # Nuevas tablas (tolerantes a que no existan aún)
            inc_df   = _safe("incidencias_clase", _cols_inc)
            tst_df   = _safe("tests", _cols_tst)
            res_df   = _safe("resultados_test", _cols_res)
            dfis_df  = _safe("datos_fisicos", _cols_dfis)
            tent_df  = _safe("tiempos_entrenamiento", _cols_tent)
            grupos_df = _safe("grupos", ["id", "nombre"])

            if not u_df.empty: u_df.rename(columns={'id': 'id_usuario'}, inplace=True)

            # Normalizar columnas de nadadores
            if not n_df.empty:
                if 'id' in n_df.columns:
                    if 'id_nadador' in n_df.columns:
                        n_df = n_df.drop(columns=['id_nadador'])
                    n_df = n_df.rename(columns={'id': 'id_nadador'})
                elif 'id_nadador' not in n_df.columns:
                    n_df.insert(0, 'id_nadador', range(1, len(n_df) + 1))
                n_df = aplicar_categoria_en_memoria(n_df)

            # Normalizar columnas de tiempos
            if not t_df.empty:
                _rn = {}
                if 'nadador_id' in t_df.columns and 'id_nadador' not in t_df.columns:
                    _rn['nadador_id'] = 'id_nadador'
                if 'tiempo' in t_df.columns and 'tiempo_formateado' not in t_df.columns:
                    _rn['tiempo'] = 'tiempo_formateado'
                if 'segundos' in t_df.columns and 'segundos_totales' not in t_df.columns:
                    _rn['segundos'] = 'segundos_totales'
                if _rn:
                    t_df.rename(columns=_rn, inplace=True)

            # Normalizar marcas_minimas
            if not m_df.empty:
                if 'segundos_objetivo' in m_df.columns and 'segundos' not in m_df.columns:
                    m_df.rename(columns={'segundos_objetivo': 'segundos'}, inplace=True)

            if not u_df.empty:
                return n_df, t_df, u_df, m_df, inc_df, tst_df, res_df, dfis_df, tent_df, grupos_df
        except Exception as e:
            st.sidebar.warning(f"Error conectando a BD: {e}. Usando modo local.")

    # --- FALLBACK DE PROTOTIPO ---
    nadadores_df = aplicar_categoria_en_memoria(pd.DataFrame([
        {'id_nadador': 1, 'nombre': 'Ana', 'grupo': 'Competitivo', 'categoria': 'Infantil B1', 'sexo': 'Femenino', 'fecha_nacimiento': '2014-03-15', 'activo': True},
        {'id_nadador': 2, 'nombre': 'Luis', 'grupo': 'Competitivo', 'categoria': 'Infantil A', 'sexo': 'Masculino', 'activo': True},
        {'id_nadador': 3, 'nombre': 'Carla', 'grupo': 'Precompetitivo', 'categoria': 'Juvenil A1', 'sexo': 'Femenino', 'activo': True},
        {'id_nadador': 4, 'nombre': 'Pedro', 'grupo': 'Elite', 'categoria': 'Mayores', 'sexo': 'Masculino', 'activo': False},
    ]))
    tiempos_df = pd.DataFrame([
        {'id_nadador': 1, 'fecha': '2023-10-15', 'lugar': 'Piscina Municipal', 'estilo': '50m Libre', 'tiempo_formateado': '00:28,50', 'segundos_totales': 28.5, 'tipo_piscina': 'Piscina Corta (25m)'},
        {'id_nadador': 1, 'fecha': '2023-11-20', 'lugar': 'Competencia Regional', 'estilo': '50m Libre', 'tiempo_formateado': '00:27,90', 'segundos_totales': 27.9, 'tipo_piscina': 'Piscina Larga (50m)'},
        {'id_nadador': 2, 'fecha': '2023-11-20', 'lugar': 'Competencia Regional', 'estilo': '100m Pecho', 'tiempo_formateado': '01:15,30', 'segundos_totales': 75.3, 'tipo_piscina': 'Piscina Corta (25m)'},
        {'id_nadador': 4, 'fecha': '2023-11-20', 'lugar': 'Competencia Regional', 'estilo': '200m Combinado', 'tiempo_formateado': '02:10,80', 'segundos_totales': 130.8, 'tipo_piscina': 'Piscina Larga (50m)'},
    ])
    usuarios_df = pd.DataFrame([
        {'id_usuario': 999, 'nombre': 'Super Master', 'rol': 'Master', 'grupos_asignados': [], 'email': 'master@club.cl', 'validado': True, 'clave': 'admin123', 'id_nadador': None},
        {'id_usuario': 888, 'nombre': 'Junta Directiva', 'rol': 'Directiva', 'grupos_asignados': [], 'email': 'directiva@club.cl', 'validado': True, 'clave': '1234', 'id_nadador': None},
        {'id_usuario': 101, 'nombre': 'Entrenador Alex', 'rol': 'Entrenador', 'grupos_asignados': ['Elite','Competitivo', 'Precompetitivo'], 'email': 'alex@club.cl', 'validado': True, 'clave': '1234', 'id_nadador': None},
        {'id_usuario': 1, 'nombre': 'Ana', 'rol': 'Nadador', 'grupos_asignados': [], 'email': 'ana@club.cl', 'validado': True, 'clave': '1234', 'id_nadador': 1},
        {'id_usuario': 4, 'nombre': 'Pedro', 'rol': 'Nadador', 'grupos_asignados': [], 'email': 'pedro@club.cl', 'validado': True, 'clave': '1234', 'id_nadador': 4},
        {'id_usuario': 99, 'nombre': 'Usuario Nuevo', 'rol': 'Pendiente', 'grupos_asignados': [], 'email': 'nuevo@gmail.com', 'validado': False, 'clave': '1234', 'id_nadador': None},
    ])
    marcas_minimas_df = pd.DataFrame([
        {'categoria': 'Infantil A', 'estilo': '50m Libre', 'sexo': 'Femenino', 'segundos': 32.0},
        {'categoria': 'Infantil A', 'estilo': '50m Libre', 'sexo': 'Masculino', 'segundos': 30.0},
        {'categoria': 'Infantil B', 'estilo': '50m Libre', 'sexo': 'Femenino', 'segundos': 28.0},
        {'categoria': 'Infantil B', 'estilo': '50m Libre', 'sexo': 'Masculino', 'segundos': 26.0},
        {'categoria': 'Juvenil A', 'estilo': '50m Libre', 'sexo': 'Femenino', 'segundos': 25.0},
        {'categoria': 'Juvenil A', 'estilo': '50m Libre', 'sexo': 'Masculino', 'segundos': 23.0},
        {'categoria': 'Mayor', 'estilo': '50m Libre', 'sexo': 'Femenino', 'segundos': 24.0},
        {'categoria': 'Mayor', 'estilo': '50m Libre', 'sexo': 'Masculino', 'segundos': 22.0},
    ])
    return (
        nadadores_df, tiempos_df, usuarios_df, marcas_minimas_df,
        pd.DataFrame(columns=_cols_inc), pd.DataFrame(columns=_cols_tst),
        pd.DataFrame(columns=_cols_res), pd.DataFrame(columns=_cols_dfis),
        pd.DataFrame(columns=_cols_tent),
        pd.DataFrame({"id": list(range(1, len(GRUPOS_INICIALES) + 1)), "nombre": GRUPOS_INICIALES}),
    )


def _normalizar_tiempos(df):
    """Deja id_nadador, tiempo_formateado y segundos_totales con los nombres que usa el dashboard."""
    if df is None or df.empty:
        return pd.DataFrame(columns=['id', 'id_nadador', 'fecha', 'lugar', 'estilo', 'tiempo_formateado', 'segundos_totales', 'tipo_piscina'])
    df = df.copy()
    renombres = {}
    if 'nadador_id' in df.columns and 'id_nadador' not in df.columns:
        renombres['nadador_id'] = 'id_nadador'
    if 'tiempo' in df.columns and 'tiempo_formateado' not in df.columns:
        renombres['tiempo'] = 'tiempo_formateado'
    if 'segundos' in df.columns and 'segundos_totales' not in df.columns:
        renombres['segundos'] = 'segundos_totales'
    if renombres:
        df = df.rename(columns=renombres)
    return df


def refrescar_tiempos():
    """Vuelve a leer los tiempos guardados para que una prueba nueva entre en la telaraña."""
    supabase = init_connection()
    if supabase is None:
        return
    try:
        data = supabase.table("tiempos").select("*").execute().data or []
    except Exception:
        return
    st.session_state.tiempos_df = _normalizar_tiempos(pd.DataFrame(data) if data else pd.DataFrame())


def tiempos_del_nadador(id_nadador):
    """Tiempos de competencia de una ficha, comparando el id aunque venga como texto o número."""
    tiempos = st.session_state.tiempos_df
    if tiempos is None or tiempos.empty:
        return pd.DataFrame(columns=['id_nadador', 'fecha', 'lugar', 'estilo', 'tiempo_formateado', 'segundos_totales', 'tipo_piscina'])
    col = 'id_nadador' if 'id_nadador' in tiempos.columns else 'id'
    clave = _anio_entero(id_nadador)
    if clave is None:
        return tiempos.iloc[0:0]
    return tiempos[tiempos[col].map(_anio_entero) == clave].copy()


def normalizar_estilo_prueba(valor):
    """Une el texto libre de entrenamiento con el catálogo de pruebas cuando se puede."""
    texto = _texto_limpio(valor)
    if not texto:
        return ""
    for est in ESTILOS_CATALOGO:
        if texto.casefold() == est.casefold():
            return est
    limpio = texto
    limpio = re.sub(r"(?i)\bcrol\b|\bcrawl\b|\bfree(?:style)?\b", "Libre", limpio)
    limpio = re.sub(r"(?i)\bback(?:stroke)?\b", "Espalda", limpio)
    limpio = re.sub(r"(?i)\bbreast(?:stroke)?\b", "Pecho", limpio)
    limpio = re.sub(r"(?i)\bfly\b|\bbutterfly\b", "Mariposa", limpio)
    limpio = re.sub(r"(?i)\b(\d+)\s*m\.?(?:ts|etros)?\b", r"\1", limpio)
    limpio = re.sub(r"(?i)\bcombinado(?:\s*individual)?\b|\(\s*ci\s*\)|\bci\b|\(\s*im\s*\)", "IM", limpio)
    limpio = re.sub(r"\s+", " ", limpio).strip()
    # "50m. Crol - Mejor de 3..." → 50 Libre
    m = re.search(
        r"(?i)\b(50|100|200|400|800|1500)\b.*?\b(Libre|Espalda|Pecho|Mariposa|IM)\b",
        limpio,
    )
    if m:
        estilo = "IM" if m.group(2).upper() == "IM" else m.group(2).capitalize()
        candidato = f"{m.group(1)} {estilo}"
        for est in ESTILOS_CATALOGO:
            if candidato.casefold() == est.casefold():
                return est
    for est in ESTILOS_CATALOGO:
        if limpio.casefold().replace(" ", "") == est.casefold().replace(" ", ""):
            return est
        if est.casefold() in limpio.casefold():
            return est
    return texto


def reparar_pruebas_entrenamiento_en_bd():
    """Une alias de prueba (50m Crol, textos largos) al catálogo sin borrar registros."""
    supabase = init_connection()
    if supabase is None:
        return
    tent = st.session_state.get("tiempos_ent_df")
    if tent is None or getattr(tent, "empty", True) or "prueba" not in tent.columns or "id" not in tent.columns:
        return
    for _, fila in tent.iterrows():
        rid = _anio_entero(fila.get("id"))
        prueba = _texto_limpio(fila.get("prueba"))
        if rid is None or not prueba:
            continue
        estilo = normalizar_estilo_prueba(prueba)
        if estilo not in ESTILOS_CATALOGO or estilo.casefold() == prueba.casefold():
            continue
        payload = {"prueba": estilo}
        # Si el texto original trae detalle extra, se conserva en observaciones
        tiene_detalle = (
            len(prueba) >= 12
            or " - " in prueba
            or "(" in prueba
            or prueba.casefold() != estilo.casefold()
        )
        if tiene_detalle and prueba.casefold() != estilo.casefold():
            detalle_prev = _texto_limpio(fila.get("observaciones"))
            # No duplicar el alias corto ya normalizado (ej. "50m. Crol")
            alias_corto = len(prueba) <= 12 and " - " not in prueba and "(" not in prueba
            if alias_corto:
                detalle_nuevo = detalle_prev
            elif prueba in detalle_prev:
                detalle_nuevo = detalle_prev
            elif detalle_prev:
                detalle_nuevo = f"{prueba}\n{detalle_prev}"
            else:
                detalle_nuevo = prueba
            if detalle_nuevo != detalle_prev:
                payload["observaciones"] = detalle_nuevo
        try:
            supabase.table("tiempos_entrenamiento").update(payload).eq("id", rid).execute()
        except Exception:
            continue


def refrescar_tiempos_entrenamiento():
    _recargar_tabla(
        "tiempos_entrenamiento",
        "tiempos_ent_df",
        ["id", "id_nadador", "fecha", "prueba", "tiempo_formateado", "segundos_totales", "serie", "tipo_piscina", "observaciones"],
    )
    reparar_pruebas_entrenamiento_en_bd()
    _recargar_tabla(
        "tiempos_entrenamiento",
        "tiempos_ent_df",
        ["id", "id_nadador", "fecha", "prueba", "tiempo_formateado", "segundos_totales", "serie", "tipo_piscina", "observaciones"],
    )


def tiempos_legajo(id_nadador, origen="Todos"):
    """Competencia y/o entrenamiento de una ficha, listos para el dashboard."""
    columnas = [
        "id_nadador", "fecha", "lugar", "estilo", "tiempo_formateado",
        "segundos_totales", "tipo_piscina", "origen",
    ]
    partes = []
    origen = origen if origen in ORIGENES_TIEMPO else "Todos"
    if origen in ("Todos", "Competencia"):
        competencia = tiempos_del_nadador(id_nadador)
        if not competencia.empty:
            bloque = competencia.copy()
            bloque["origen"] = "Competencia"
            if "estilo" not in bloque.columns and "prueba" in bloque.columns:
                bloque["estilo"] = bloque["prueba"].map(normalizar_estilo_prueba)
            if "lugar" not in bloque.columns:
                bloque["lugar"] = ""
            partes.append(bloque)
    if origen in ("Todos", "Entrenamiento"):
        entrenamiento = filas_del_nadador(st.session_state.get("tiempos_ent_df"), id_nadador)
        if not entrenamiento.empty:
            bloque = entrenamiento.copy()
            bloque["origen"] = "Entrenamiento"
            bloque["estilo"] = bloque["prueba"].map(normalizar_estilo_prueba) if "prueba" in bloque.columns else ""
            serie = bloque["serie"] if "serie" in bloque.columns else None
            if serie is not None:
                bloque["lugar"] = [
                    f"Entrenamiento · serie {s}" if pd.notna(s) and str(s).strip() else "Entrenamiento"
                    for s in serie
                ]
            else:
                bloque["lugar"] = "Entrenamiento"
            partes.append(bloque)
    if not partes:
        return pd.DataFrame(columns=columnas)
    unidos = pd.concat(partes, ignore_index=True, sort=False)
    for col in columnas:
        if col not in unidos.columns:
            unidos[col] = "" if col != "segundos_totales" else None
    return unidos


def filtro_origen_tiempos(clave="filtro_origen_tiempos"):
    """Selector compartido: competencia, entrenamiento o todos."""
    return st.radio(
        "Tiempos a mostrar",
        ORIGENES_TIEMPO,
        horizontal=True,
        key=clave,
        help="Aplica al resumen, a la telaraña y a la evolución.",
    )


def tests_del_nadador(id_nadador):
    """Resultados de tests ligados a la ficha, con el nombre y la fecha del test."""
    resultados = filas_del_nadador(st.session_state.get("resultados_test_df"), id_nadador)
    if resultados.empty:
        return pd.DataFrame(columns=["Fecha del test", "Test", "resultado", "observaciones"])
    tests = st.session_state.get("tests_df", pd.DataFrame())
    nombres = {}
    fechas = {}
    if isinstance(tests, pd.DataFrame) and not tests.empty and "id" in tests.columns:
        for _, test in tests.iterrows():
            clave = _anio_entero(test.get("id"))
            if clave is None:
                continue
            nombres[clave] = _texto_limpio(test.get("nombre"))
            fechas[clave] = _fecha_corta(test.get("fecha"))
    vista = resultados.copy()
    vista["Test"] = vista["id_test"].map(lambda valor: nombres.get(_anio_entero(valor), ""))
    vista["Fecha del test"] = vista["id_test"].map(lambda valor: fechas.get(_anio_entero(valor), ""))
    cols = [c for c in ["Fecha del test", "Test", "resultado", "observaciones"] if c in vista.columns]
    return vista[cols]


def filas_del_nadador(df, id_nadador):
    """Deja solo las filas de una ficha. Si no hay id, no devuelve nada."""
    if not isinstance(df, pd.DataFrame) or df.empty or "id_nadador" not in df.columns:
        return pd.DataFrame() if not isinstance(df, pd.DataFrame) else df.iloc[0:0]
    clave = _anio_entero(id_nadador)
    if clave is None:
        return df.iloc[0:0]
    return df[df["id_nadador"].map(_anio_entero) == clave].copy()


def _recargar_tabla(tabla, estado, columnas):
    supabase = init_connection()
    if supabase is None:
        return
    try:
        data = supabase.table(tabla).select("*").execute().data or []
        st.session_state[estado] = pd.DataFrame(data) if data else pd.DataFrame(columns=columnas)
    except Exception:
        return


def leer_cuentas_fichas():
    """Vínculos de un correo con varios nadadores. Si la tabla aún no existe, queda vacía."""
    vacio = pd.DataFrame(columns=["id_usuario", "id_nadador"])
    supabase = init_connection()
    if supabase is None:
        return st.session_state.get("cuentas_fichas_df", vacio)
    try:
        data = supabase.table("cuentas_fichas").select("id_usuario,id_nadador").execute().data or []
        tabla = pd.DataFrame(data) if data else vacio
    except Exception:
        tabla = vacio
    st.session_state.cuentas_fichas_df = tabla
    return tabla


def ids_vinculados(id_usuario, id_principal, tabla):
    """La ficha principal y las que se agregaron después a la misma cuenta."""
    ids = []
    principal = _anio_entero(id_principal)
    if principal is not None:
        ids.append(principal)
    if isinstance(tabla, pd.DataFrame) and not tabla.empty and "id_usuario" in tabla.columns and "id_nadador" in tabla.columns:
        usuario = _anio_entero(id_usuario)
        if usuario is not None:
            propias = tabla[tabla["id_usuario"].map(_anio_entero) == usuario]
            for valor in propias["id_nadador"]:
                clave = _anio_entero(valor)
                if clave is not None and clave not in ids:
                    ids.append(clave)
    return ids


def fichas_de_la_cuenta():
    """Fichas que esta sesión puede ver. Ninguna otra entra en la lista."""
    info = st.session_state.user_info if isinstance(st.session_state.user_info, dict) else {}
    fichas = st.session_state.nadadores_df
    if fichas is None or getattr(fichas, "empty", True) or "id_nadador" not in fichas.columns:
        return pd.DataFrame()
    ids = ids_vinculados(info.get("id_usuario"), info.get("id_nadador"), leer_cuentas_fichas())
    if not ids:
        return fichas.iloc[0:0]
    orden = {clave: posicion for posicion, clave in enumerate(ids)}
    propias = fichas[fichas["id_nadador"].map(_anio_entero).isin(ids)].copy()
    propias["_orden"] = propias["id_nadador"].map(lambda valor: orden.get(_anio_entero(valor), 99))
    return propias.sort_values("_orden").drop(columns=["_orden"])


def anotar_ficha_en_cuenta(supabase, id_usuario, id_nadador):
    """Suma una ficha al correo. Si la tabla nueva no existe, avisa y no borra el vínculo anterior."""
    try:
        supabase.table("cuentas_fichas").upsert(
            {"id_usuario": int(id_usuario), "id_nadador": int(id_nadador)},
            on_conflict="id_usuario,id_nadador",
        ).execute()
        return True, ""
    except Exception as e:
        return False, str(e)


# --- Definición de las Páginas como Funciones ---

def analisis_de_nadador(nadador_row, origen="Todos"):
    """Telaraña, evolución, tests y progresión de una sola ficha."""
    nadador_seleccionado = _texto_limpio(nadador_row.get("nombre")) or "Nadador"
    id_nadador = nadador_row.get('id_nadador', nadador_row.get('id', None))
    cat_actual = nadador_row['categoria'] if pd.notna(nadador_row['categoria']) else ""
    tiempos_nadador = tiempos_legajo(id_nadador, origen)

    col1, col2 = st.columns([1.2, 1])
    with col1:
        etiqueta_origen = origen if origen != "Todos" else "competencia y entrenamiento"
        st.write(
            f"**Tiempos registrados ({etiqueta_origen}): {nadador_seleccionado}"
            + (f" ({cat_actual})" if cat_actual else "")
            + "**"
        )
        if not tiempos_nadador.empty:
            _disp = tiempos_nadador.copy()
            _disp['Tiempo'] = _disp.apply(formatear_tiempo_con_icono, axis=1)
            cols_disp = [c for c in ['fecha', 'origen', 'lugar', 'estilo', 'Tiempo'] if c in _disp.columns]
            st.dataframe(_disp[cols_disp], use_container_width=True, hide_index=True)
        else:
            st.warning(f"Este nadador aún no tiene tiempos de {etiqueta_origen}.")
    with col2:
        st.write("**Desempeño vs. Múltiples Categorías (Telaraña)**")

        # Obtener el sexo del nadador para filtrar la gráfica
        sexo_actual = nadador_row.get('sexo', 'Masculino')

        # Generar diccionario de marcas filtrado por el sexo del nadador actual
        marcas_obj = {}
        cats_plot = []

        marcas_filtradas = st.session_state.marcas_df[st.session_state.marcas_df['sexo'] == sexo_actual] if 'sexo' in st.session_state.marcas_df.columns else st.session_state.marcas_df

        for cat in marcas_filtradas['categoria'].unique():
            subset = marcas_filtradas[marcas_filtradas['categoria'] == cat]
            _sec_m = 'segundos' if 'segundos' in subset.columns else 'segundos_objetivo'
            marcas_obj[cat] = dict(zip(subset['estilo'], subset[_sec_m]))
            cats_plot.append(cat)

        # Por seguridad si la BD aún no tiene marcas insertadas
        if not marcas_obj:
            marcas_obj = {'Temporal': {'50m Libre': 28}}
            cats_plot = ['Temporal']

        # ── Filtrar por grupo de categoría del nadador ──────────────────
        # Guardar mapa completo ANTES de filtrar (para análisis de progresión)
        marcas_obj_completo = dict(marcas_obj)
        # Infantil ve sus categorías + Juvenil A1 como meta aspiracional
        # Juvenil y Mayores ven solo su grupo
        if 'Infantil' in cat_actual:
            cats_grupo = [c for c in cats_plot if 'Infantil' in c or c == 'Juvenil A1']
        elif 'Juvenil' in cat_actual:
            cats_grupo = [c for c in cats_plot if 'Juvenil' in c]
        elif 'Mayor' in cat_actual:
            cats_grupo = [c for c in cats_plot if 'Mayor' in c]
        else:
            cats_grupo = cats_plot  # fallback: mostrar todo
        # Aplicar filtro (solo si el filtro no dejó vacío el grupo)
        if cats_grupo:
            cats_plot = cats_grupo
            marcas_obj = {k: v for k, v in marcas_obj.items() if k in cats_plot}
        # ────────────────────────────────────────────────────────────────

        # Encontrar el mejor tiempo actual del nadador (en segundos)
        _sec2 = 'segundos_totales' if 'segundos_totales' in tiempos_nadador.columns else 'segundos'
        mejores_tiempos = tiempos_nadador.groupby('estilo')[_sec2].min().to_dict() if not tiempos_nadador.empty else {}
        categorias_estilos = sorted(
            estilo for estilo, segundos in mejores_tiempos.items()
            if pd.notna(segundos) and float(segundos) > 0
            and any(estilo in marcas_obj.get(c, {}) for c in cats_plot)
        )
        if not categorias_estilos:
            st.info(
                "La telaraña usa solo pruebas con marca mínima cargada. "
                "Con este filtro, este nadador todavía no tiene ninguna de esas pruebas."
            )
        else:
            # Determinar categoría top automáticamente (la menor de la lista)
            estilo_ref = categorias_estilos[0]
            try: cat_top = min(cats_plot, key=lambda c: marcas_obj[c].get(estilo_ref, 999))
            except: cat_top = cats_plot[0]

            def norm(t, est):
                val_obj = marcas_obj.get(cat_top, {}).get(est, 1E-9)
                if val_obj == 0: val_obj = 1E-9
                return (t / val_obj) * 100 if t > 0 else 180

            fig = go.Figure()
            colores = ['#aaaaaa', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd', '#8c564b', '#e377c2']

            # El relleno va primero para quedar detrás de las marcas mínimas
            vals_nadador = [norm(mejores_tiempos.get(est, 0), est) for est in categorias_estilos]
            fig.add_trace(go.Scatterpolar(
                r=vals_nadador, theta=categorias_estilos, fill='toself',
                name=f'Marca de {nadador_seleccionado}',
                line=dict(color='#1f77b4', width=3),
                fillcolor='rgba(31, 119, 180, 0.28)',
            ))

            for i, c in enumerate(cats_plot):
                color = colores[i % len(colores)]
                vals_c = [norm(marcas_obj[c].get(est, 0), est) for est in categorias_estilos]
                es_actual = (c == cat_actual)
                fig.add_trace(go.Scatterpolar(r=vals_c, theta=categorias_estilos, name=f'Mínima {c}',
                                              line=dict(color=color, dash='solid' if es_actual else 'dot', width=3 if es_actual else 1)))

            fig.update_layout(
                polar=dict(radialaxis=dict(visible=True, range=[160, 90])),
                showlegend=True,
                title="Análisis contra metas superiores (%)",
                legend=dict(orientation="h", yanchor="top", y=-0.2, xanchor="center", x=0.5),
                margin=dict(l=90, r=90, t=40, b=80)
            )
            st.plotly_chart(fig, use_container_width=True)

    # ── Evolución Temporal por Prueba ───────────────────────────────────
    if not tiempos_nadador.empty:
        st.markdown("---")
        st.markdown("### 📈 Evolución Temporal por Prueba")
        st.caption("Cada gráfica muestra cómo han evolucionado los tiempos. Las líneas son marcas mínimas de categoría.")
        st.markdown(
            '<span style="color:#1f77b4">&#9679; <b>Piscina Corta (25m)</b></span>'
            '&nbsp;&nbsp;&nbsp;'
            '<span style="color:#e07b00">&#9670; <b>Piscina Larga (50m)</b></span>',
            unsafe_allow_html=True
        )
        st.markdown("")
        _sec_col_ev = 'segundos_totales' if 'segundos_totales' in tiempos_nadador.columns else 'segundos'
        _tf_col     = 'tiempo_formateado' if 'tiempo_formateado' in tiempos_nadador.columns else _sec_col_ev
        estilos_nad = sorted(tiempos_nadador['estilo'].unique())
        colores_cat = ['#636efa', '#ef553b', '#00cc96', '#ab63fa', '#ffa15a', '#19d3f3', '#ff6692']

        for _i in range(0, len(estilos_nad), 2):
            _batch = estilos_nad[_i:_i+2]
            _cols_ev = st.columns(len(_batch))
            for _j, _estilo in enumerate(_batch):
                _df_est = tiempos_nadador[tiempos_nadador['estilo'] == _estilo].copy()
                _df_est['fecha'] = pd.to_datetime(_df_est['fecha'])
                _df_est = _df_est.sort_values('fecha')

                with _cols_ev[_j]:
                    _fig_ev = go.Figure()

                    # Línea de conexión suave entre todos los puntos (orden cronológico)
                    _fig_ev.add_trace(go.Scatter(
                        x=_df_est['fecha'], y=_df_est[_sec_col_ev],
                        mode='lines', showlegend=False,
                        line=dict(color='#aaaaaa', width=2),
                        hoverinfo='skip'
                    ))

                    # Marcadores diferenciados por tipo de piscina
                    _POOL_STYLES = {
                        'Piscina Corta (25m)': dict(color='#1f77b4', symbol='circle',  label='🏊 Corta (25m)'),
                        'Piscina Larga (50m)': dict(color='#e07b00', symbol='diamond', label='🌊 Larga (50m)'),
                    }
                    _has_tipo = 'tipo_piscina' in _df_est.columns
                    _tiene_lugar = 'lugar' in _df_est.columns
                    for _tipo_pool, _ps in _POOL_STYLES.items():
                        if _has_tipo:
                            _sub = _df_est[_df_est['tipo_piscina'] == _tipo_pool]
                        else:
                            _sub = _df_est if _tipo_pool == 'Piscina Corta (25m)' else _df_est.iloc[0:0]
                        if _sub.empty:
                            continue
                        _torneos = (
                            _sub['lugar'].map(torneo_corto).tolist()
                            if _tiene_lugar else ["Sin torneo"] * len(_sub)
                        )
                        _origenes = (
                            _sub['origen'].astype(str).tolist()
                            if 'origen' in _sub.columns else ["—"] * len(_sub)
                        )
                        _fig_ev.add_trace(go.Scatter(
                            x=_sub['fecha'], y=_sub[_sec_col_ev],
                            mode='markers',
                            name=_ps['label'],
                            marker=dict(color=_ps['color'], symbol=_ps['symbol'],
                                        size=12, line=dict(width=1.5, color='white')),
                            customdata=list(zip(_sub[_tf_col].astype(str), _torneos, _origenes)),
                            hovertemplate=(
                                '<b>%{customdata[0]}</b><br>'
                                '%{x|%d/%m/%Y}<br>'
                                '%{customdata[2]} · %{customdata[1]}'
                                '<extra>' + _ps['label'] + '</extra>'
                            ),
                            showlegend=False
                        ))

                    # Líneas horizontales de marcas mínimas por categoría
                    _ci = 0
                    for _cat_m, _marcas_m in marcas_obj.items():
                        if _estilo in _marcas_m:
                            _fig_ev.add_hline(
                                y=_marcas_m[_estilo],
                                line_dash='solid' if _cat_m == cat_actual else 'dash',
                                line_color=colores_cat[_ci % len(colores_cat)],
                                line_width=2.5 if _cat_m == cat_actual else 1.5,
                                annotation_text=_cat_m,
                                annotation_position="right",
                                annotation_font=dict(size=10)
                            )
                        _ci += 1

                    _fig_ev.update_layout(
                        title=dict(text=f"<b>{_estilo}</b>", font=dict(size=14)),
                        xaxis=dict(title="Fecha", tickformat="%b %Y"),
                        yaxis=dict(title="Segundos", autorange=True),
                        showlegend=False,
                        margin=dict(l=55, r=130, t=45, b=40),
                        height=320,
                        plot_bgcolor='rgba(0,0,0,0)',
                        paper_bgcolor='rgba(0,0,0,0)'
                    )
                    st.plotly_chart(_fig_ev, use_container_width=True)
    # ──────────────────────────────────────────────────────────────────────

    # ── Bloque de progresión hacia siguiente categoría ───────────────
    SIGUIENTE_CAT = {
        'Infantil E': 'Infantil D', 'Infantil D': 'Infantil C', 'Infantil C': 'Infantil A',
        'Infantil A': 'Infantil B1', 'Infantil B1': 'Infantil B2',
        'Infantil B2': 'Juvenil A1', 'Juvenil A1': 'Juvenil A2',
        'Juvenil A2': 'Juvenil B', 'Juvenil B': 'Mayores',
        'Mayores': None,
    }
    next_cat = SIGUIENTE_CAT.get(cat_actual) if cat_actual else None
    _sec2b = 'segundos_totales' if 'segundos_totales' in tiempos_nadador.columns else 'segundos'
    mejores_seg = tiempos_nadador.groupby('estilo')[_sec2b].min().to_dict() if not tiempos_nadador.empty else {}
    mejores_seg = {
        estilo: float(segundos)
        for estilo, segundos in mejores_seg.items()
        if pd.notna(segundos) and float(segundos) > 0
    }

    meta_cat = None
    if next_cat:
        candidata = next_cat
        vistas = set()
        while candidata and candidata not in vistas:
            if candidata in marcas_obj_completo:
                meta_cat = candidata
                break
            vistas.add(candidata)
            candidata = SIGUIENTE_CAT.get(candidata)
    if meta_cat is None and cat_actual in marcas_obj_completo:
        meta_cat = cat_actual

    if 'Mayor' in str(cat_actual):
        st.info(f"🏆 **{nadador_seleccionado}** ya está en la categoría máxima (**Mayores**).")
    elif not cat_actual:
        st.info(f"**{nadador_seleccionado}** todavía no tiene una categoría FECHIDA asignada.")
    elif not mejores_seg:
        st.info(f"**{nadador_seleccionado}** todavía no tiene tiempos registrados para comparar con marcas mínimas.")
    elif meta_cat is None:
        st.info(
            f"**{nadador_seleccionado}** está en **{cat_actual}**, pero todavía no hay "
            f"marcas mínimas cargadas para esa categoría ni para las siguientes."
        )
    else:
        next_marks = marcas_obj_completo[meta_cat]
        estilos_comunes = [e for e in next_marks if e in mejores_seg]
        if meta_cat != cat_actual:
            st.markdown(f"### 🎯 ¿Cuánto falta para **{meta_cat}**?")
        else:
            st.markdown(f"### 🎯 Marcas mínimas de **{meta_cat}**")
        if not estilos_comunes:
            st.info(
                f"**{nadador_seleccionado}** no tiene tiempos registrados en las pruebas "
                f"con marcas mínimas de su categoría (**{cat_actual}**)."
                if meta_cat == cat_actual
                else
                f"**{nadador_seleccionado}** no tiene tiempos registrados en las pruebas "
                f"con marcas mínimas de **{meta_cat}**."
            )
        else:
            todos_ok = all(mejores_seg[e] <= next_marks[e] for e in estilos_comunes)
            if todos_ok:
                diferencias = [next_marks[e] - mejores_seg[e] for e in estilos_comunes]
                prom = sum(diferencias) / len(diferencias)
                st.success(
                    f"🎉 **¡Felicitaciones, {nadador_seleccionado}!** "
                    f"Ya superas **todas** las marcas mínimas de {meta_cat}. "
                    f"Estás en promedio **{segundos_a_tiempo(prom)} por encima** de cada marca objetivo."
                )
            else:
                cols_prog = st.columns(len(estilos_comunes))
                for i, estilo in enumerate(estilos_comunes):
                    tiempo_nad = mejores_seg[estilo]
                    objetivo = next_marks[estilo]
                    diferencia = tiempo_nad - objetivo
                    with cols_prog[i]:
                        if diferencia <= 0:
                            st.success(
                                f"**{estilo}**\n\n"
                                f"✅ Clasificado\n\n"
                                f"Tu marca: `{segundos_a_tiempo(tiempo_nad)}`\n\n"
                                f"Superaste por `{segundos_a_tiempo(abs(diferencia))}`"
                            )
                        else:
                            st.warning(
                                f"**{estilo}**\n\n"
                                f"⏱️ Faltan `{segundos_a_tiempo(diferencia)}`\n\n"
                                f"Tu marca: `{segundos_a_tiempo(tiempo_nad)}`\n\n"
                                f"Objetivo: `{segundos_a_tiempo(objetivo)}`"
                            )
    # ───────────────────────────────────────────────────────────────────

    st.markdown("---")
    st.markdown("### 🏁 Tests de este nadador")
    tests_nad = tests_del_nadador(id_nadador)
    if tests_nad.empty:
        st.caption("Todavía no hay resultados de tests para este nadador.")
    else:
        st.dataframe(tests_nad, use_container_width=True, hide_index=True)

def mostrar_dashboard():
    """Muestra el contenido de la página Dashboard."""
    refrescar_tiempos()
    refrescar_tiempos_entrenamiento()
    _recargar_tabla("tests", "tests_df", ["id", "nombre", "fecha", "grupo", "descripcion"])
    _recargar_tabla("resultados_test", "resultados_test_df", ["id", "id_test", "id_nadador", "resultado", "observaciones"])
    if st.session_state.user_role in ['Entrenador', 'Directiva', 'Master']:
        if st.session_state.user_role == 'Directiva':
            st.header("Vista Directiva (Solo Lectura) 👁️")
            st.info("Visualización general del rendimiento del club. No se permiten modificaciones.")
        else:
            st.header("Dashboard del Entrenador 📋")
            
        user_info = st.session_state.user_info
        roster = filtrar_nadadores_activos(st.session_state.nadadores_df)
        # Directiva obtiene todos los grupos; Entrenador solo los suyos (o todos si tiene el permiso 'Todos')
        grupos_asignados = user_info['grupos_asignados'] if st.session_state.user_role == 'Entrenador' else roster['grupo'].dropna().unique().tolist()
        if st.session_state.user_role == 'Entrenador' and ('Todos' in user_info['grupos_asignados'] or not user_info['grupos_asignados']):
            grupos_asignados = roster['grupo'].dropna().unique().tolist()
        grupos_asignados = [g for g in grupos_asignados if pd.notna(g) and str(g).strip()]

        origen_dash = filtro_origen_tiempos("filtro_origen_dashboard_staff")
        
        # Opciones de resumen
        if not grupos_asignados:
            st.info("No hay nadadores activos para mostrar. Quienes dejaron de venir siguen en Perfiles, con la casilla Activo desmarcada.")
            nadadores_del_grupo = roster.iloc[0:0]
            grupo_seleccionado = None
        else:
            grupo_seleccionado = st.selectbox("Selecciona un grupo para ver el resumen masivo:", ["Todos"] + grupos_asignados)
            if grupo_seleccionado == "Todos":
                nadadores_del_grupo = roster[roster['grupo'].isin(grupos_asignados)]
            else:
                nadadores_del_grupo = roster[roster['grupo'] == grupo_seleccionado]

        st.subheader("Resumen de Marcas del Grupo")
        st.caption(f"Solo la mejor marca de cada prueba ({origen_dash.lower()}), en MM:SS,MS.")
        resumen_data = []
        for _, nad in nadadores_del_grupo.iterrows():
            _id_nad = nad.get('id_nadador', nad.get('id', None))
            tiempos_nad = tiempos_legajo(_id_nad, origen_dash)
            _sec = 'segundos_totales' if 'segundos_totales' in tiempos_nad.columns else 'segundos'
            mejores = {}
            if not tiempos_nad.empty and 'estilo' in tiempos_nad.columns and _sec in tiempos_nad.columns:
                for estilo, segundos in tiempos_nad.groupby('estilo')[_sec].min().items():
                    if pd.isna(segundos) or float(segundos) <= 0:
                        continue
                    mejores[estilo] = segundos_a_tiempo(segundos)
            resumen_data.append({
                'Nadador': nad['nombre'],
                'Categoría': nad['categoria'] if pd.notna(nad.get('categoria')) else '',
                **mejores,
            })

        st.dataframe(pd.DataFrame(resumen_data).fillna('—'), use_container_width=True, hide_index=True)
        
        st.markdown("---")
        st.subheader("Análisis Individual Detallado")
        nombres_analisis = sorted(
            [n for n in nadadores_del_grupo['nombre'].tolist() if pd.notna(n) and str(n).strip()],
            key=lambda n: str(n).strip().casefold(),
        )
        nadador_seleccionado = st.selectbox("Selecciona un nadador en particular:", [""] + nombres_analisis)
        
        if nadador_seleccionado:
            nadador_row = nadadores_del_grupo[nadadores_del_grupo['nombre'] == nadador_seleccionado].iloc[0]
            analisis_de_nadador(nadador_row, origen_dash)

    elif st.session_state.user_role == 'Nadador':
        mostrar_ficha_propia()
    else:
        st.error("Rol no reconocido o cuenta pendiente.")


def _asistencia_de_uno(ficha):
    """Porcentaje y detalle del mes, solo de esta ficha, sin poder editar la lista."""
    st.caption("El porcentaje usa solo los días en que se guardó la lista de este nadador. Completa y parcial cuentan como asistencia.")
    hoy = datetime.now()
    col_mes, col_anio = st.columns(2)
    with col_mes:
        mes = st.selectbox(
            "Mes",
            list(range(1, 13)),
            index=hoy.month - 1,
            format_func=lambda m: MESES[m - 1],
            key="apod_asist_mes",
        )
    with col_anio:
        anio = st.selectbox("Año", [hoy.year, hoy.year - 1], key="apod_asist_anio")
    inicio = date(anio, mes, 1)
    fin = date(anio + 1, 1, 1) if mes == 12 else date(anio, mes + 1, 1)
    marcas = leer_asistencias_entre(inicio, fin)
    una = pd.DataFrame([ficha])
    resumen, detalle = resumen_asistencia_mes(marcas, una)
    if resumen.empty:
        st.info("No hay una ficha para calcular la asistencia.")
        return
    fila = resumen.iloc[0]
    tomadas = int(fila["Tomas"] or 0)
    porcentaje = fila["Asistencia %"]
    m1, m2, m3 = st.columns(3)
    m1.metric("Listas del mes", tomadas)
    m2.metric("Completa + parcial", int(fila["Completa"] or 0) + int(fila["Parcial"] or 0))
    m3.metric(
        "Asistencia",
        "—" if porcentaje is None or pd.isna(porcentaje) else f"{float(porcentaje):.1f} %".replace(".", ","),
    )
    if tomadas == 0:
        st.info(f"En {MESES[mes - 1]} {anio} no hay una lista guardada de este nadador.")
    else:
        vista = detalle.drop(columns=["Nadador"], errors="ignore")
        st.dataframe(vista, use_container_width=True, hide_index=True)
        st.download_button(
            "Descargar mes en Excel",
            data=excel_asistencia_mes(resumen, detalle),
            file_name=f"Asistencia_{MESES[mes - 1]}_{anio}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="descargar_asistencia_nadador",
        )

    notas = filas_del_nadador(st.session_state.get("incidencias_df"), ficha.get("id_nadador"))
    st.markdown("**Notas de este nadador**")
    if notas.empty:
        st.caption("No hay notas escritas sobre este nadador.")
        return
    notas = notas.copy()
    if "fecha" in notas.columns:
        notas["fecha"] = notas["fecha"].map(_fecha_corta)
    cols = [c for c in ["fecha", "tipo", "descripcion"] if c in notas.columns]
    st.dataframe(notas[cols], use_container_width=True, hide_index=True)


def _medidas_de_uno(id_nadador, nombre):
    dfis = filas_del_nadador(st.session_state.get("datos_fisicos_df"), id_nadador)
    if dfis.empty:
        st.info("Todavía no hay medidas de este nadador.")
        return
    hist = dfis.copy()
    hist["fecha"] = pd.to_datetime(hist["fecha"])
    hist = hist.sort_values("fecha")
    if "peso_kg" in hist.columns and "estatura_cm" in hist.columns:
        hist["IMC"] = (hist["peso_kg"] / ((hist["estatura_cm"] / 100) ** 2)).round(2)
    if "envergadura_cm" in hist.columns and "estatura_cm" in hist.columns:
        hist["Env/Est"] = (hist["envergadura_cm"] / hist["estatura_cm"]).round(3)
    cols = [c for c in ["fecha", "estatura_cm", "peso_kg", "IMC", "envergadura_cm", "Env/Est", "talla_sentado_cm", "porc_grasa", "observaciones"] if c in hist.columns]
    st.dataframe(hist[cols], use_container_width=True, hide_index=True)

    fig_talla = go.Figure()
    fig_talla.add_trace(go.Scatter(x=hist["fecha"], y=hist["estatura_cm"], name="Estatura (cm)", line=dict(color="#1f77b4", width=2)))
    if "envergadura_cm" in hist.columns:
        fig_talla.add_trace(go.Scatter(x=hist["fecha"], y=hist["envergadura_cm"], name="Envergadura (cm)", line=dict(color="#2ca02c", width=2, dash="dash")))
    if "talla_sentado_cm" in hist.columns:
        fig_talla.add_trace(go.Scatter(x=hist["fecha"], y=hist["talla_sentado_cm"], name="Talla sentado (cm)", line=dict(color="#9467bd", width=2, dash="dot")))
    fig_talla.update_layout(
        title=f"Medidas de longitud — {nombre}",
        xaxis=dict(title="Fecha"), yaxis=dict(title="cm"),
        legend=dict(orientation="h", y=-0.25), height=320,
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
    )
    st.plotly_chart(fig_talla, use_container_width=True)

    fig_comp = go.Figure()
    fig_comp.add_trace(go.Scatter(x=hist["fecha"], y=hist["peso_kg"], name="Peso (kg)", line=dict(color="#e07b00", width=2)))
    if "porc_grasa" in hist.columns:
        fig_comp.add_trace(go.Scatter(x=hist["fecha"], y=hist["porc_grasa"], name="% Grasa", line=dict(color="#d62728", width=2, dash="dash"), yaxis="y2"))
    fig_comp.update_layout(
        title=f"Composición corporal — {nombre}",
        xaxis=dict(title="Fecha"),
        yaxis=dict(title="Peso (kg)"),
        yaxis2=dict(title="% Grasa", overlaying="y", side="right"),
        legend=dict(orientation="h", y=-0.25), height=320,
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
    )
    st.plotly_chart(fig_comp, use_container_width=True)


def _tiempos_y_tests_de_uno(id_nadador, origen="Todos"):
    st.markdown("**Tiempos del legajo**")
    unidos = tiempos_legajo(id_nadador, origen)
    if unidos.empty:
        st.caption("Todavía no hay tiempos para este filtro.")
    else:
        vista = unidos.copy()
        vista["Tiempo"] = vista.apply(formatear_tiempo_con_icono, axis=1)
        cols = [c for c in ["fecha", "origen", "lugar", "estilo", "Tiempo", "tipo_piscina"] if c in vista.columns]
        st.dataframe(vista[cols], use_container_width=True, hide_index=True)

    st.markdown("**Tests**")
    tests_nad = tests_del_nadador(id_nadador)
    if tests_nad.empty:
        st.caption("Todavía no hay resultados de tests.")
    else:
        st.dataframe(tests_nad, use_container_width=True, hide_index=True)


def mostrar_ficha_propia():
    """Las fichas ligadas a este correo. El nadador y su familia entran juntos y eligen a quién miran."""
    fichas = fichas_de_la_cuenta()
    if fichas.empty:
        st.header("Ficha de tu nadador")
        st.warning("Esta cuenta todavía no está vinculada a un nadador. El master tiene que asignar la ficha en Admin Usuarios.")
        return

    if len(fichas) > 1:
        opciones = {}
        for _, row in fichas.iterrows():
            grupo = _texto_limpio(row.get("grupo"))
            etiqueta = _texto_limpio(row.get("nombre")) or "Nadador"
            if grupo:
                etiqueta = f"{etiqueta} · {grupo}"
            opciones[etiqueta] = _anio_entero(row.get("id_nadador"))
        elegida = st.selectbox("Nadador de esta cuenta", list(opciones), key="nadador_familia")
        ficha = fichas[fichas["id_nadador"].map(_anio_entero) == opciones[elegida]].iloc[0]
        st.caption("Solo lectura. Este correo ve a los nadadores de la familia. Elige a quién quieres mirar.")
    else:
        ficha = fichas.iloc[0]
        st.caption("Solo lectura. Con este correo se ve únicamente a este nadador.")

    refrescar_tiempos()
    _recargar_tabla("datos_fisicos", "datos_fisicos_df", ["id", "id_nadador", "fecha", "estatura_cm", "peso_kg", "envergadura_cm", "talla_sentado_cm", "porc_grasa", "observaciones"])
    _recargar_tabla("resultados_test", "resultados_test_df", ["id", "id_test", "id_nadador", "resultado", "observaciones"])
    _recargar_tabla("tests", "tests_df", ["id", "nombre", "fecha", "grupo", "descripcion"])
    _recargar_tabla("tiempos_entrenamiento", "tiempos_ent_df", ["id", "id_nadador", "fecha", "prueba", "tiempo_formateado", "segundos_totales", "serie", "tipo_piscina", "observaciones"])
    _recargar_tabla("incidencias_clase", "incidencias_df", ["id", "fecha", "grupo", "tipo", "id_nadador", "descripcion"])

    nombre = _texto_limpio(ficha.get("nombre")) or "Nadador"
    calculada = con_edad_y_categoria(pd.DataFrame([ficha.to_dict()]))
    fila = calculada.iloc[0]
    edad = _texto_limpio(fila.get("edad"))
    categoria = _texto_limpio(fila.get("categoria"))
    grupo = _texto_limpio(fila.get("grupo"))
    sexo = _texto_limpio(fila.get("sexo"))
    nacimiento = formatear_fecha_nacimiento(ficha.get("fecha_nacimiento"))
    st.header(nombre)
    datos = {
        "Fecha de nacimiento": nacimiento,
        "Edad": edad,
        "Categoría": categoria,
        "Grupo": grupo,
        "Sexo": sexo,
    }
    st.dataframe(pd.DataFrame([datos]), use_container_width=True, hide_index=True)

    origen_ficha = filtro_origen_tiempos("filtro_origen_dashboard_nadador")
    tab_ev, tab_as, tab_med, tab_ti = st.tabs(["Evolución", "Asistencia", "Medidas", "Tiempos y tests"])
    with tab_ev:
        analisis_de_nadador(ficha, origen_ficha)
    with tab_as:
        _asistencia_de_uno(ficha)
    with tab_med:
        _medidas_de_uno(ficha.get("id_nadador"), nombre)
    with tab_ti:
        _tiempos_y_tests_de_uno(ficha.get("id_nadador"), origen_ficha)


def mostrar_asistencia():
    """Muestra el resumen del mes y, debajo, el registro de la clase."""
    st.header("Asistencia 🗓️")

    rol = st.session_state.user_role
    if rol not in ['Entrenador', 'Directiva', 'Master']:
        st.warning("Esta sección no está disponible para tu perfil.")
        return

    solo_lectura = rol == 'Directiva'
    if solo_lectura:
        st.info("👁️ **Modo vista** — el master y los entrenadores registran la asistencia.")

    user_info = st.session_state.user_info
    roster = filtrar_nadadores_activos(st.session_state.nadadores_df)
    grupos_asignados = user_info.get('grupos_asignados', [])
    if solo_lectura or 'Todos' in grupos_asignados or not grupos_asignados:
        grupos_asignados = roster['grupo'].dropna().unique().tolist()
    grupos_asignados = [g for g in grupos_asignados if pd.notna(g) and str(g).strip()]

    if not grupos_asignados:
        st.info("No hay nadadores activos en este grupo.")
        nadadores_del_grupo = roster.iloc[0:0]
        grupo_seleccionado = ""
        fecha_seleccionada = datetime.today()
    else:
        st.subheader("Resumen del mes")
        st.caption("El porcentaje usa solo los días en que se guardó la lista de ese nadador. Completa y parcial cuentan como asistencia. Un día sin toma no entra en la cuenta.")
        hoy_asist = datetime.now()
        col_mes, col_anio, col_grupo_mes = st.columns(3)
        with col_mes:
            mes_asist = st.selectbox(
                "Mes",
                list(range(1, 13)),
                index=hoy_asist.month - 1,
                format_func=lambda m: MESES[m - 1],
                key="asist_resumen_mes",
            )
        with col_anio:
            anio_asist = st.selectbox(
                "Año",
                [hoy_asist.year, hoy_asist.year - 1],
                key="asist_resumen_anio",
            )
        with col_grupo_mes:
            grupo_resumen = st.selectbox(
                "Grupo del resumen",
                ["Todos"] + grupos_asignados,
                key="asist_resumen_grupo",
            )
        if grupo_resumen == "Todos":
            nadadores_resumen = roster[roster["grupo"].isin(grupos_asignados)]
        else:
            nadadores_resumen = roster[roster["grupo"] == grupo_resumen]
        inicio_asist = date(anio_asist, mes_asist, 1)
        fin_asist = date(anio_asist + 1, 1, 1) if mes_asist == 12 else date(anio_asist, mes_asist + 1, 1)
        marcas_mes = leer_asistencias_entre(inicio_asist, fin_asist)
        resumen_asist, detalle_asist = resumen_asistencia_mes(marcas_mes, nadadores_resumen)
        con_toma = resumen_asist[resumen_asist["Tomas"] > 0] if not resumen_asist.empty else resumen_asist
        dias_lista = int(detalle_asist["Fecha"].nunique()) if not detalle_asist.empty else 0
        promedio_asist = round(float(con_toma["Asistencia %"].mean()), 1) if not con_toma.empty else None
        m1, m2, m3 = st.columns(3)
        m1.metric(
            "Días con lista del grupo" if grupo_resumen != "Todos" else "Días con alguna lista",
            dias_lista,
        )
        m2.metric("Nadadores en una lista", int(len(con_toma)))
        m3.metric(
            "Asistencia media",
            "—" if promedio_asist is None else f"{promedio_asist:.1f} %".replace(".", ","),
        )
        if resumen_asist.empty:
            st.info("No hay nadadores activos en este grupo.")
        else:
            if con_toma.empty:
                st.info(f"En {MESES[mes_asist - 1]} {anio_asist} no hay una lista guardada para este grupo.")
            vista_asist = resumen_asist.copy()
            vista_asist["Asistencia %"] = vista_asist["Asistencia %"].map(
                lambda v: "" if v is None or pd.isna(v) else f"{float(v):.1f} %".replace(".", ",")
            )
            st.dataframe(vista_asist, use_container_width=True, hide_index=True)
            st.download_button(
                "Descargar mes en Excel",
                data=excel_asistencia_mes(resumen_asist, detalle_asist),
                file_name=f"Asistencia_{MESES[mes_asist - 1]}_{anio_asist}_{grupo_resumen}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="descargar_asistencia_mes",
            )

        st.markdown("---")
        st.subheader("Registro de la clase")
        col1, col2 = st.columns(2)
        with col1:
            grupo_seleccionado = st.selectbox("Grupo:", grupos_asignados, key="asist_registro_grupo")
        with col2:
            fecha_seleccionada = st.date_input(
                "Fecha de la clase:",
                datetime.today(),
                key="asist_fecha_clase",
            )
        nadadores_del_grupo = roster[roster['grupo'] == grupo_seleccionado]
    st.caption("Marca una sola casilla por nadador: completa, parcial o ausencia. El texto de observación se habilita solo en parcial.")

    fecha_str = fecha_seleccionada.strftime('%Y-%m-%d')
    registros = {}
    supabase = init_connection()
    lectura_ok = supabase is None
    if supabase:
        try:
            guardadas = supabase.table("asistencias").select("*").eq("fecha", fecha_str).execute().data or []
            for row in guardadas:
                id_nad = _anio_entero(row.get("id_nadador"))
                if id_nad is not None:
                    registros[id_nad] = row
            lectura_ok = True
        except Exception as e:
            st.warning(f"No se pudo leer la asistencia ya guardada: {e}")

    filas = []
    for _, nad in nadadores_del_grupo.iterrows():
        id_nad = _anio_entero(nad.get("id_nadador"))
        previo = registros.get(id_nad, {})
        marca, nota = marca_inicial(
            previo.get("estado"), previo.get("motivo"), previo.get("observacion")
        )
        filas.append({
            "id_nadador": id_nad,
            "nombre": nombre_en_lista(nad.get("nombre"), nad.get("fecha_nacimiento"), fecha_seleccionada),
            "marca": marca,
            "observacion": nota,
        })

    anchos_asistencia = [2.3, 0.9, 0.9, 0.95, 2.8]
    with st.container(key="asist-cabecera"):
        cabecera = st.columns(anchos_asistencia, vertical_alignment="center")
        cabecera[0].markdown("**Nadador**")
        cabecera[1].markdown("**Completa**")
        cabecera[2].markdown("**Parcial**")
        cabecera[3].markdown("**Ausencia**")
        cabecera[4].markdown("**Observación**")

    editadas = []
    for fila in filas:
        id_nad = fila["id_nadador"]
        prefijo = f"asist_{grupo_seleccionado}_{fecha_str}_{id_nad}"
        if f"{prefijo}_completa" not in st.session_state:
            st.session_state[f"{prefijo}_completa"] = fila["marca"] == "completa"
            st.session_state[f"{prefijo}_parcial"] = fila["marca"] == "parcial"
            st.session_state[f"{prefijo}_ausente"] = fila["marca"] == "ausente"
        if f"{prefijo}_nota" not in st.session_state:
            st.session_state[f"{prefijo}_nota"] = fila["observacion"]
        with st.container(key=f"asist-fila-{grupo_seleccionado}-{id_nad}"):
            columnas = st.columns(anchos_asistencia, vertical_alignment="center")
            columnas[0].write(fila["nombre"])
            completa = columnas[1].checkbox(
                "Completa",
                key=f"{prefijo}_completa",
                disabled=solo_lectura,
                on_change=None if solo_lectura else marcar_asistencia_exclusiva,
                args=(prefijo, "completa"),
            )
            parcial = columnas[2].checkbox(
                "Parcial",
                key=f"{prefijo}_parcial",
                disabled=solo_lectura,
                on_change=None if solo_lectura else marcar_asistencia_exclusiva,
                args=(prefijo, "parcial"),
            )
            ausente = columnas[3].checkbox(
                "Ausencia",
                key=f"{prefijo}_ausente",
                disabled=solo_lectura,
                on_change=None if solo_lectura else marcar_asistencia_exclusiva,
                args=(prefijo, "ausente"),
            )
            observacion = columnas[4].text_input(
                "Observación",
                key=f"{prefijo}_nota",
                label_visibility="collapsed",
                disabled=solo_lectura or not parcial,
                placeholder="Ej.: llegó tarde, se retiró antes",
            )
        editadas.append({
            "id_nadador": id_nad,
            "nombre": fila["nombre"],
            "completa": completa,
            "parcial": parcial,
            "ausente": ausente,
            "observacion": observacion,
        })
    edited_df = pd.DataFrame(editadas)

    if not solo_lectura:
        if st.button("Guardar Asistencia", type="primary"):
            recs, errores = filas_asistencia_para_guardar(edited_df, fecha_str)
            if not lectura_ok:
                st.error("No se guardó nada: primero hay que poder leer la asistencia de ese día, para no pisar la que ya existe.")
            elif errores:
                st.error("No se guardó la lista. " + " ".join(errores))
            elif recs and supabase:
                try:
                    supabase.table("asistencias").upsert(recs, on_conflict="id_nadador,fecha").execute()
                    st.success(_resumen_asistencia(recs, fecha_seleccionada))
                except Exception as e:
                    if "motivo" in str(e) or "observacion" in str(e):
                        reducidos = [
                            {k: v for k, v in r.items() if k not in ("motivo", "observacion")}
                            for r in recs
                        ]
                        try:
                            supabase.table("asistencias").upsert(
                                reducidos, on_conflict="id_nadador,fecha"
                            ).execute()
                            st.warning(
                                "La asistencia quedó guardada, pero la base todavía no tiene motivo ni detalle. "
                                "Ejecuta migracion_asistencia.sql en Supabase para que esas observaciones se conserven."
                            )
                        except Exception as e2:
                            st.error(f"Error BD al guardar asistencias: {e2}")
                    else:
                        st.error(f"Error BD al guardar asistencias: {e}")
            elif recs:
                st.success(_resumen_asistencia(recs, fecha_seleccionada) + " (modo local)")
            else:
                st.info("No hay nadadores en este grupo para guardar.")

        ids_grupo = [
            i
            for i in (_anio_entero(x) for x in nadadores_del_grupo.get("id_nadador", pd.Series(dtype=object)))
            if i is not None
        ]
        marcas_grupo_hoy = sum(1 for i in ids_grupo if i in registros)
        if marcas_grupo_hoy > 0:
            st.markdown("---")
            st.subheader("Corregir o limpiar esta lista")
            st.caption(
                "Si la lista se guardó en el día equivocado, elige la fecha real y muévela. "
                "Si ese día no hubo clase, bórrala: deja de contar en el resumen del mes. "
                "Solo afecta a este grupo."
            )
            col_nueva, col_btn = st.columns([2, 1])
            with col_nueva:
                nueva_fecha = st.date_input(
                    "Nueva fecha de la clase",
                    value=fecha_seleccionada,
                    key=f"asist_mover_fecha_{grupo_seleccionado}_{fecha_str}",
                )
            with col_btn:
                st.write("")
                st.write("")
                mover = st.button(
                    "Mover lista a la nueva fecha",
                    type="secondary",
                    key=f"asist_mover_btn_{grupo_seleccionado}_{fecha_str}",
                )
            if mover:
                ok, mensaje = mover_asistencia_grupo(
                    fecha_str,
                    nueva_fecha.strftime("%Y-%m-%d"),
                    ids_grupo,
                    grupo=grupo_seleccionado,
                )
                if ok:
                    st.session_state["asist_fecha_clase"] = nueva_fecha
                    st.success(mensaje)
                    st.rerun()
                else:
                    st.error(mensaje)

            confirmar_borrado = st.checkbox(
                f"Confirmo borrar la lista de {grupo_seleccionado} del {fecha_seleccionada.strftime('%d-%m-%Y')}",
                key=f"asist_borrar_ok_{grupo_seleccionado}_{fecha_str}",
            )
            if st.button(
                "Borrar lista de este día",
                type="secondary",
                disabled=not confirmar_borrado,
                key=f"asist_borrar_btn_{grupo_seleccionado}_{fecha_str}",
            ):
                ok, mensaje = borrar_asistencia_grupo(
                    fecha_str,
                    ids_grupo,
                    grupo=grupo_seleccionado,
                )
                if ok:
                    st.success(mensaje)
                    st.rerun()
                else:
                    st.error(mensaje)

    st.markdown("---")
    st.subheader("📝 Incidencia de la clase")
    st.caption("Texto libre del entrenador: una pelea, un altercado, un derrumbe o lo que haya pasado en la clase.")

    inc_df = st.session_state.get('incidencias_df', pd.DataFrame())
    nota_id = None
    nota_texto = ""
    otras = []
    if not inc_df.empty and 'fecha' in inc_df.columns and grupo_seleccionado:
        fecha_str_inc = fecha_seleccionada.strftime('%Y-%m-%d')
        inc_hoy = inc_df[inc_df['fecha'].astype(str) == fecha_str_inc]
        if 'grupo' in inc_hoy.columns:
            inc_hoy = inc_hoy[inc_hoy['grupo'].astype(str) == str(grupo_seleccionado)]
        for _, row in inc_hoy.iterrows():
            if str(row.get("tipo") or "") == "Nota de clase":
                nota_id = row.get("id")
                nota_texto = _texto_limpio(row.get("descripcion"))
            else:
                otras.append(_texto_limpio(row.get("descripcion")))
    for texto_previo in otras:
        if texto_previo:
            st.info(texto_previo)

    incidencia = st.text_area(
        "Incidencia",
        value=nota_texto,
        height=140,
        disabled=solo_lectura,
        placeholder="Ej.: Pelea en el camarín. Altercado entre dos nadadores. Derrumbe de un carril.",
        key=f"incidencia_{grupo_seleccionado}_{fecha_str}",
        label_visibility="collapsed",
    )
    if not solo_lectura and st.button("Guardar incidencia", type="primary"):
        texto_inc = _texto_limpio(incidencia)
        if not texto_inc:
            st.error("Escribe la incidencia antes de guardar.")
        else:
            rec_inc = {
                "fecha": fecha_str,
                "grupo": grupo_seleccionado,
                "tipo": "Nota de clase",
                "id_nadador": None,
                "descripcion": texto_inc,
            }
            sb_inc = init_connection()
            if sb_inc:
                try:
                    if nota_id is not None and str(nota_id) not in ("", "nan"):
                        sb_inc.table("incidencias_clase").update(
                            {"descripcion": texto_inc}
                        ).eq("id", int(nota_id)).execute()
                    else:
                        sb_inc.table("incidencias_clase").insert(rec_inc).execute()
                    fresco = sb_inc.table("incidencias_clase").select("*").execute().data
                    st.session_state.incidencias_df = pd.DataFrame(fresco) if fresco else pd.DataFrame(
                        columns=['id', 'fecha', 'grupo', 'tipo', 'id_nadador', 'descripcion']
                    )
                    st.success("Incidencia guardada.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Error BD: {e}")
            else:
                if nota_texto and not inc_df.empty and "tipo" in inc_df.columns:
                    mascara = (
                        (inc_df["fecha"].astype(str) == fecha_str)
                        & (inc_df["grupo"].astype(str) == str(grupo_seleccionado))
                        & (inc_df["tipo"].astype(str) == "Nota de clase")
                    )
                    if mascara.any():
                        inc_df.loc[mascara, "descripcion"] = texto_inc
                        st.session_state.incidencias_df = inc_df
                    else:
                        st.session_state.incidencias_df = pd.concat(
                            [inc_df, pd.DataFrame([rec_inc])], ignore_index=True
                        )
                else:
                    st.session_state.incidencias_df = pd.concat(
                        [inc_df, pd.DataFrame([rec_inc])], ignore_index=True
                    )
                st.success("Incidencia guardada en esta sesión.")


def registrar_tiempos():
    st.header("Registrar Nuevos Tiempos ⏱️")
    if st.session_state.user_role not in ['Entrenador', 'Master', 'Directiva']:
        st.warning("Sección restringida.")
        return

    import io as _io

    estilos_natacion = [
        '50 Libre', '100 Libre', '200 Libre', '400 Libre', '800 Libre', '1500 Libre',
        '50 Espalda', '100 Espalda', '200 Espalda', '50 Pecho', '100 Pecho', '200 Pecho',
        '50 Mariposa', '100 Mariposa', '200 Mariposa', '100 IM', '200 IM', '400 IM'
    ]
    _nad_df = filtrar_nadadores_activos(st.session_state.nadadores_df.copy())
    _id_col = 'id_nadador' if 'id_nadador' in _nad_df.columns else 'id'
    nadadores = _nad_df['nombre'].tolist() if not _nad_df.empty else []
    if not nadadores:
        st.info("No hay nadadores activos para registrar tiempos. El historial de quienes ya no vienen se conserva en Perfiles.")
        return

    tab_comp, tab_ent = st.tabs(["🏆 Competencia", "🏋️ Entrenamiento"])

    # ══════════════════════════════════════════════════════════
    # PESTAÑA 1 — COMPETENCIA
    # ══════════════════════════════════════════════════════════
    with tab_comp:
        c1, c2 = st.tabs(["📝 Registro Individual", "📥 Carga Masiva"])

        with c1:
            nadador_sel = st.selectbox("Nadador:", nadadores, key="nad_comp")
            with st.form("form_tiempos_comp"):
                col1, col2 = st.columns(2)
                with col1:
                    fecha        = st.date_input("Fecha", datetime.today(), key="fecha_comp")
                    estilo       = st.selectbox("Estilo:", estilos_natacion)
                with col2:
                    lugar        = st.text_input("Lugar / Competencia")
                    tiempo_input = st.text_input("Tiempo (MM:SS,MS)", placeholder="01:05,50")
                tipo_piscina = st.selectbox(
                    "Tipo de Piscina:",
                    ["Piscina Corta (25m)", "Piscina Larga (50m)"],
                    format_func=lambda x: f"🏊 {x}" if "Corta" in x else f"🌊 {x}"
                )
                if st.form_submit_button("💾 Guardar Tiempo", type="primary"):
                    secs    = convertir_tiempo_a_segundos(tiempo_input)
                    sb      = init_connection()
                    id_nad  = None
                    nad_row = _nad_df[_nad_df['nombre'] == nadador_sel]
                    if not nad_row.empty:
                        for c_id in ['id_nadador', 'id']:
                            if c_id in nad_row.iloc[0].index and pd.notna(nad_row.iloc[0][c_id]):
                                id_nad = nad_row.iloc[0][c_id]; break
                    if sb and id_nad is None:
                        try:
                            r = sb.table("nadadores").select("id").eq("nombre", nadador_sel).execute()
                            if r.data: id_nad = r.data[0]['id']
                        except: pass
                    if sb:
                        if id_nad is None:
                            st.error(f"No se encontró el ID de '{nadador_sel}'.")
                        else:
                            try:
                                sb.table("tiempos").insert({
                                    "id_nadador": int(id_nad), "fecha": fecha.strftime('%Y-%m-%d'),
                                    "lugar": lugar, "estilo": estilo,
                                    "tiempo_formateado": tiempo_input,
                                    "segundos_totales": secs, "tipo_piscina": tipo_piscina
                                }).execute()
                                refrescar_tiempos()
                                st.success(f"✅ Guardado: {tiempo_input} ({secs}s)")
                            except Exception as e:
                                st.error(f"Error BD: {e}")
                    else:
                        st.success("Modo local: Tiempo guardado (simulado).")

        with c2:
            st.info(
                "💡 **Pasos:**  \n"
                "1. Descarga la plantilla — ya tiene los nombres e IDs reales de los nadadores.  \n"
                "2. Completa: **fecha, lugar, estilo, tipo_piscina, tiempo_formateado**.  \n"
                "3. **No modifiques** las columnas `id_nadador` ni `nombre`."
            )
            plantilla_comp = pd.DataFrame({
                'id_nadador': _nad_df[_id_col].values, 'nombre': _nad_df['nombre'].values,
                'fecha': '', 'lugar': '', 'estilo': '', 'tipo_piscina': '', 'tiempo_formateado': ''
            })
            buf_comp = _io.StringIO()
            plantilla_comp.to_csv(buf_comp, index=False)
            st.download_button("📥 Descargar Plantilla de Competencia",
                               buf_comp.getvalue().encode('utf-8'),
                               "plantilla_carga_tiempos.csv", "text/csv")
            st.markdown("---")
            up_comp = st.file_uploader("Sube tu archivo (CSV o Excel)", type=["csv","xlsx"], key="up_comp")
            if up_comp:
                try:
                    df_comp = pd.read_csv(up_comp) if up_comp.name.endswith('.csv') else pd.read_excel(up_comp)
                    st.write("🔍 Vista previa:")
                    st.dataframe(df_comp, use_container_width=True)
                    if st.button("🚀 Insertar Tiempos de Competencia", type="primary"):
                        df_comp['segundos_totales'] = df_comp['tiempo_formateado'].apply(convertir_tiempo_a_segundos)
                        df_ins = df_comp[df_comp['tiempo_formateado'].notna() & (df_comp['tiempo_formateado'].astype(str).str.strip() != '')].copy()
                        df_ins = df_ins[[c for c in ['id_nadador','fecha','lugar','estilo','tipo_piscina','tiempo_formateado','segundos_totales'] if c in df_ins.columns]]
                        if df_ins.empty:
                            st.warning("⚠️ No hay filas con tiempos para insertar.")
                        else:
                            sb = init_connection()
                            if sb:
                                try:
                                    sb.table("tiempos").insert(df_ins.to_dict('records')).execute()
                                    refrescar_tiempos()
                                    st.success(f"✅ {len(df_ins)} tiempos de competencia registrados.")
                                    st.balloons()
                                except Exception as e: st.error(f"❌ Error BD: {e}")
                            else:
                                st.info("💡 Modo Prototipo: sin conexión a Supabase.")
                except Exception as e:
                    st.error(f"❌ Error al procesar archivo: {e}")

    # ══════════════════════════════════════════════════════════
    # PESTAÑA 2 — ENTRENAMIENTO
    # ══════════════════════════════════════════════════════════
    with tab_ent:
        st.caption(
            "La prueba debe ser del catálogo para que el dashboard no cree columnas distintas por cada texto. "
            "El detalle libre del entrenador va en el bloque de notas. Los tiempos de distintos días de la misma prueba "
            "quedan en una sola columna; el resumen usa la mejor marca."
        )
        e1, e2, e3 = st.tabs(["📝 Registro Individual", "✏️ Editar entrenamiento", "📥 Carga Masiva"])

        with e1:
            nad_ent_sel = st.selectbox("Nadador:", nadadores, key="nad_ent")
            with st.form("form_tiempos_ent"):
                ce1, ce2 = st.columns(2)
                with ce1:
                    fecha_ent  = st.date_input("Fecha", datetime.today(), key="fecha_ent")
                    prueba_ent = st.selectbox("Prueba", ESTILOS_CATALOGO, key="prueba_ent_nueva")
                    serie_ent  = st.number_input("Nº de serie", min_value=1, max_value=50, value=1)
                with ce2:
                    tipo_p_ent = st.selectbox("Tipo de Piscina:", ["Piscina Corta (25m)", "Piscina Larga (50m)"], key="tipo_p_ent")
                    tiempo_ent = st.text_input("Tiempo (MM:SS,MS)", placeholder="01:45,30")
                obs_ent = st.text_area(
                    "Detalle del entrenador",
                    placeholder="Texto libre: series, ritmo, observaciones del día, etc.",
                    key="obs_ent_nueva",
                )
                if st.form_submit_button("💾 Guardar Tiempo de Entrenamiento", type="primary"):
                    if prueba_ent and tiempo_ent:
                        secs_ent   = convertir_tiempo_a_segundos(tiempo_ent)
                        nr          = _nad_df[_nad_df['nombre'] == nad_ent_sel]
                        id_nad_ent  = int(nr.iloc[0][_id_col]) if not nr.empty else None
                        if id_nad_ent:
                            sb = init_connection()
                            if sb:
                                try:
                                    sb.table("tiempos_entrenamiento").insert({
                                        "id_nadador": id_nad_ent, "fecha": fecha_ent.strftime('%Y-%m-%d'),
                                        "prueba": prueba_ent, "tiempo_formateado": tiempo_ent,
                                        "segundos_totales": secs_ent, "serie": int(serie_ent),
                                        "tipo_piscina": tipo_p_ent, "observaciones": obs_ent
                                    }).execute()
                                    refrescar_tiempos_entrenamiento()
                                    st.success(f"✅ Guardado: {prueba_ent} — {tiempo_ent}. Queda en el legajo del nadador.")
                                    st.rerun()
                                except Exception as e: st.error(f"Error BD: {e}")
                            else:
                                st.success("Modo local: Tiempo guardado (simulado).")
                        else:
                            st.error("No se encontró el nadador.")
                    else:
                        st.error("Completa al menos la prueba y el tiempo.")

            # Historial del nadador seleccionado
            refrescar_tiempos_entrenamiento()
            tent_ss = st.session_state.get('tiempos_ent_df', pd.DataFrame())
            if not tent_ss.empty and 'id_nadador' in tent_ss.columns:
                nr2 = _nad_df[_nad_df['nombre'] == nad_ent_sel]
                if not nr2.empty:
                    hist_e = filas_del_nadador(tent_ss, nr2.iloc[0][_id_col])
                    if not hist_e.empty:
                        st.markdown(f"**Historial — {nad_ent_sel}:**")
                        cols_h = [c for c in ['fecha','prueba','serie','tiempo_formateado','tipo_piscina','observaciones'] if c in hist_e.columns]
                        st.dataframe(hist_e[cols_h].sort_values('fecha', ascending=False), use_container_width=True, hide_index=True)

        with e2:
            st.write(
                "Corrige un tiempo ya guardado: unifica el nombre de la prueba con el catálogo "
                "y agrega el detalle libre del entrenador. No se editan tiempos de competencia ni de tests."
            )
            refrescar_tiempos_entrenamiento()
            tent_edit = st.session_state.get("tiempos_ent_df", pd.DataFrame())
            if tent_edit is None or tent_edit.empty:
                st.info("Todavía no hay tiempos de entrenamiento para editar.")
            else:
                nad_edit_sel = st.selectbox("Nadador:", nadadores, key="nad_ent_edit")
                nr_edit = _nad_df[_nad_df["nombre"] == nad_edit_sel]
                id_edit = int(nr_edit.iloc[0][_id_col]) if not nr_edit.empty else None
                hist_edit = filas_del_nadador(tent_edit, id_edit) if id_edit is not None else tent_edit.iloc[0:0]
                if hist_edit.empty:
                    st.info("Este nadador todavía no tiene tiempos de entrenamiento.")
                else:
                    hist_edit = hist_edit.copy()
                    if "id" not in hist_edit.columns:
                        st.error("Falta el id del registro. No se puede editar.")
                    else:
                        hist_edit = hist_edit.sort_values("fecha", ascending=False)
                        etiquetas = {}
                        for _, fila in hist_edit.iterrows():
                            rid = _anio_entero(fila.get("id"))
                            if rid is None:
                                continue
                            fecha_txt = _fecha_corta(fila.get("fecha"))
                            prueba_txt = _texto_limpio(fila.get("prueba")) or "Prueba"
                            tiempo_txt = _texto_limpio(fila.get("tiempo_formateado")) or "—"
                            etiquetas[f"{fecha_txt} · {prueba_txt} · {tiempo_txt}"] = rid
                        if not etiquetas:
                            st.info("No hay registros editables.")
                        else:
                            elegido = st.selectbox("Registro a editar", list(etiquetas), key="reg_ent_edit")
                            fila_act = hist_edit[hist_edit["id"].map(_anio_entero) == etiquetas[elegido]].iloc[0]
                            prueba_actual = normalizar_estilo_prueba(fila_act.get("prueba"))
                            if prueba_actual not in ESTILOS_CATALOGO:
                                prueba_actual = ESTILOS_CATALOGO[0]
                            idx_prueba = ESTILOS_CATALOGO.index(prueba_actual)
                            piscina_actual = _texto_limpio(fila_act.get("tipo_piscina")) or "Piscina Corta (25m)"
                            opciones_piscina = ["Piscina Corta (25m)", "Piscina Larga (50m)"]
                            idx_piscina = opciones_piscina.index(piscina_actual) if piscina_actual in opciones_piscina else 0
                            fecha_actual = parse_fecha_nacimiento(fila_act.get("fecha"))
                            if not fecha_actual or fecha_actual == "invalid":
                                fecha_actual = datetime.today().date()
                            with st.form("form_editar_entrenamiento"):
                                c_ed1, c_ed2 = st.columns(2)
                                with c_ed1:
                                    fecha_ed = st.date_input("Fecha", value=fecha_actual, key="fecha_ent_edit")
                                    prueba_ed = st.selectbox("Prueba", ESTILOS_CATALOGO, index=idx_prueba, key="prueba_ent_edit")
                                    serie_ed = st.number_input(
                                        "Nº de serie",
                                        min_value=1,
                                        max_value=50,
                                        value=max(1, int(fila_act.get("serie") or 1)),
                                        key="serie_ent_edit",
                                    )
                                with c_ed2:
                                    tipo_ed = st.selectbox("Tipo de Piscina:", opciones_piscina, index=idx_piscina, key="tipo_ent_edit")
                                    tiempo_ed = st.text_input(
                                        "Tiempo (MM:SS,MS)",
                                        value=_texto_limpio(fila_act.get("tiempo_formateado")),
                                        key="tiempo_ent_edit",
                                    )
                                detalle_ed = st.text_area(
                                    "Detalle del entrenador",
                                    value=_texto_limpio(fila_act.get("observaciones")),
                                    placeholder="Texto libre: cómo se nadó, series, correcciones, contexto del día…",
                                    key="obs_ent_edit",
                                )
                                if st.form_submit_button("Guardar cambios", type="primary"):
                                    if not tiempo_ed.strip():
                                        st.error("El tiempo no puede quedar vacío.")
                                    else:
                                        secs_ed = convertir_tiempo_a_segundos(tiempo_ed)
                                        sb_ed = init_connection()
                                        if sb_ed:
                                            try:
                                                sb_ed.table("tiempos_entrenamiento").update({
                                                    "fecha": fecha_ed.strftime("%Y-%m-%d"),
                                                    "prueba": prueba_ed,
                                                    "tiempo_formateado": tiempo_ed.strip(),
                                                    "segundos_totales": secs_ed,
                                                    "serie": int(serie_ed),
                                                    "tipo_piscina": tipo_ed,
                                                    "observaciones": detalle_ed,
                                                }).eq("id", int(etiquetas[elegido])).execute()
                                                refrescar_tiempos_entrenamiento()
                                                st.success("Entrenamiento actualizado. El dashboard usa la misma columna de prueba.")
                                                st.rerun()
                                            except Exception as e:
                                                st.error(f"No se pudo guardar. Detalle: {e}")
                                        else:
                                            st.info("Modo local: el cambio no se guarda en Supabase.")

        with e3:
            catalogo_txt = ", ".join(ESTILOS_CATALOGO)
            st.info(
                "💡 **Pasos:**  \n"
                "1. Descarga la plantilla — ya tiene los nombres e IDs de los nadadores.  \n"
                "2. En **prueba** escribe solo el estilo del catálogo (ej. `50 Libre`).  \n"
                "3. El texto largo (Mejor de 3, antes del test, etc.) va en **detalle_entrenador**.  \n"
                "4. Completa también: **fecha, serie, tipo_piscina, tiempo_formateado**.  \n"
                "5. **No modifiques** las columnas `id_nadador` ni `nombre`."
            )
            st.caption(f"Valores válidos de **prueba**: {catalogo_txt}")
            plantilla_ent = pd.DataFrame({
                "id_nadador": _nad_df[_id_col].values,
                "nombre": _nad_df["nombre"].values,
                "fecha": "",
                "prueba": "",
                "serie": 1,
                "tipo_piscina": "Piscina Corta (25m)",
                "tiempo_formateado": "",
                "detalle_entrenador": "",
            })
            if not plantilla_ent.empty:
                plantilla_ent.loc[0, "fecha"] = datetime.today().strftime("%Y-%m-%d")
                plantilla_ent.loc[0, "prueba"] = "50 Libre"
                plantilla_ent.loc[0, "serie"] = 1
                plantilla_ent.loc[0, "tipo_piscina"] = "Piscina Corta (25m)"
                plantilla_ent.loc[0, "tiempo_formateado"] = "00:36,50"
                plantilla_ent.loc[0, "detalle_entrenador"] = (
                    "Mejor de 3 (antes del test). Borrar esta fila de ejemplo si no corresponde."
                )
            buf_ent = _io.StringIO()
            plantilla_ent.to_csv(buf_ent, index=False)
            st.download_button(
                "📥 Descargar Plantilla de Entrenamiento",
                buf_ent.getvalue().encode("utf-8"),
                "plantilla_tiempos_entrenamiento.csv",
                "text/csv",
            )
            st.markdown("---")
            up_ent = st.file_uploader("Sube tu archivo (CSV o Excel)", type=["csv", "xlsx"], key="up_ent")
            if up_ent:
                try:
                    df_eu = pd.read_csv(up_ent) if up_ent.name.endswith(".csv") else pd.read_excel(up_ent)
                    st.dataframe(df_eu, use_container_width=True)
                    if st.button("🚀 Insertar Tiempos de Entrenamiento", type="primary"):
                        df_work = df_eu.copy()
                        if "detalle_entrenador" in df_work.columns and "observaciones" not in df_work.columns:
                            df_work["observaciones"] = df_work["detalle_entrenador"]
                        elif "detalle_entrenador" in df_work.columns:
                            detalle = df_work["detalle_entrenador"].fillna("").astype(str)
                            obs = df_work.get("observaciones", pd.Series([""] * len(df_work))).fillna("").astype(str)
                            df_work["observaciones"] = [
                                d.strip() if not o.strip() else (o.strip() if not d.strip() else f"{d.strip()}\n{o.strip()}")
                                for d, o in zip(detalle, obs)
                            ]
                        if "prueba" not in df_work.columns:
                            st.error("Falta la columna **prueba** en el archivo.")
                        else:
                            if "observaciones" not in df_work.columns:
                                df_work["observaciones"] = ""
                            pruebas_raw = df_work["prueba"].fillna("").astype(str)
                            df_work["prueba"] = pruebas_raw.map(normalizar_estilo_prueba)
                            for i, (raw, estilo) in enumerate(zip(pruebas_raw.tolist(), df_work["prueba"].tolist())):
                                raw_t = _texto_limpio(raw)
                                estilo_t = _texto_limpio(estilo)
                                if (
                                    raw_t
                                    and estilo_t in ESTILOS_CATALOGO
                                    and raw_t.casefold() != estilo_t.casefold()
                                ):
                                    idx = df_work.index[i]
                                    obs_act = _texto_limpio(df_work.at[idx, "observaciones"])
                                    if raw_t not in obs_act:
                                        df_work.at[idx, "observaciones"] = raw_t if not obs_act else f"{raw_t}\n{obs_act}"
                            df_work["segundos_totales"] = df_work["tiempo_formateado"].apply(convertir_tiempo_a_segundos)
                            df_ie = df_work[
                                df_work["tiempo_formateado"].notna()
                                & (df_work["tiempo_formateado"].astype(str).str.strip() != "")
                            ].copy()
                            if "detalle_entrenador" in df_ie.columns:
                                df_ie = df_ie[
                                    ~df_ie["detalle_entrenador"].astype(str).str.contains(
                                        "Borrar esta fila de ejemplo", case=False, na=False
                                    )
                                ]
                            df_ie = df_ie[
                                [
                                    c
                                    for c in [
                                        "id_nadador",
                                        "fecha",
                                        "prueba",
                                        "serie",
                                        "tipo_piscina",
                                        "tiempo_formateado",
                                        "segundos_totales",
                                        "observaciones",
                                    ]
                                    if c in df_ie.columns
                                ]
                            ]
                            if df_ie.empty:
                                st.warning("⚠️ No hay filas con tiempos para insertar.")
                            else:
                                invalidas = sorted({
                                    _texto_limpio(p)
                                    for p in df_ie["prueba"]
                                    if _texto_limpio(p) and _texto_limpio(p) not in ESTILOS_CATALOGO
                                })
                                if invalidas:
                                    st.error(
                                        "Hay pruebas fuera del catálogo: "
                                        + ", ".join(invalidas)
                                        + f". Usa solo: {catalogo_txt}"
                                    )
                                else:
                                    sb = init_connection()
                                    if sb:
                                        try:
                                            sb.table("tiempos_entrenamiento").insert(df_ie.to_dict("records")).execute()
                                            refrescar_tiempos_entrenamiento()
                                            st.success(
                                                f"✅ ¡{len(df_ie)} registros cargados! "
                                                "La prueba quedó en su columna y el detalle en el texto del entrenador."
                                            )
                                            st.balloons()
                                            st.rerun()
                                        except Exception as e:
                                            st.error(f"❌ Error BD: {e}")
                                    else:
                                        st.info("💡 Modo Prototipo: sin conexión a Supabase.")
                except Exception as e:
                    st.error(f"❌ Error al procesar archivo: {e}")


def _aplicar_renombre_local(anterior, nuevo):
    nad = st.session_state.nadadores_df
    if nad is not None and not nad.empty and "grupo" in nad.columns:
        nad.loc[nad["grupo"].astype(str) == anterior, "grupo"] = nuevo
    usu = st.session_state.usuarios_df
    if usu is not None and not usu.empty and "grupos_asignados" in usu.columns:
        def _cambiar(valor):
            if isinstance(valor, list):
                return [nuevo if str(item) == anterior else item for item in valor]
            return valor
        usu["grupos_asignados"] = usu["grupos_asignados"].apply(_cambiar)
        if st.session_state.user_info and "grupos_asignados" in st.session_state.user_info:
            st.session_state.user_info["grupos_asignados"] = _cambiar(
                st.session_state.user_info.get("grupos_asignados")
            )
    for clave in ("incidencias_df", "tests_df"):
        frame = st.session_state.get(clave)
        if frame is not None and not frame.empty and "grupo" in frame.columns:
            frame.loc[frame["grupo"].astype(str) == anterior, "grupo"] = nuevo


def _guardar_catalogo_grupos(renombres, agregados, nombres_finales):
    supabase = init_connection()
    if supabase:
        try:
            for anterior, nuevo in renombres:
                supabase.table("nadadores").update({"grupo": nuevo}).eq("grupo", anterior).execute()
                for tabla in ("incidencias_clase", "tests"):
                    try:
                        supabase.table(tabla).update({"grupo": nuevo}).eq("grupo", anterior).execute()
                    except Exception:
                        pass
                try:
                    cuentas = supabase.table("usuarios").select("id, grupos_asignados").execute().data or []
                    for cuenta in cuentas:
                        grupos = cuenta.get("grupos_asignados") or []
                        if anterior in grupos:
                            nuevos = [nuevo if item == anterior else item for item in grupos]
                            supabase.table("usuarios").update(
                                {"grupos_asignados": nuevos}
                            ).eq("id", cuenta["id"]).execute()
                except Exception:
                    pass
            tabla_grupos = []
            try:
                tabla_grupos = supabase.table("grupos").select("id, nombre").execute().data or []
            except Exception as error_tabla:
                st.warning(
                    "La tabla de grupos todavía no existe. Ejecuta migracion_grupos_y_fecha.sql "
                    "en Supabase para que los nombres queden guardados. Si cambiaste un nombre, "
                    "las fichas sí se actualizaron."
                )
                if "grupos" not in str(error_tabla):
                    raise
            existentes = {_texto_limpio(fila.get("nombre")) for fila in tabla_grupos}
            if tabla_grupos:
                temporales = []
                for indice, (anterior, nuevo) in enumerate(renombres):
                    if anterior in existentes:
                        temporal = f"__tmp_{indice}"
                        supabase.table("grupos").update({"nombre": temporal}).eq("nombre", anterior).execute()
                        existentes.discard(anterior)
                        existentes.add(temporal)
                        temporales.append((temporal, nuevo))
                    elif nuevo not in existentes:
                        supabase.table("grupos").insert({"nombre": nuevo}).execute()
                        existentes.add(nuevo)
                for temporal, nuevo in temporales:
                    supabase.table("grupos").update({"nombre": nuevo}).eq("nombre", temporal).execute()
                    existentes.discard(temporal)
                    existentes.add(nuevo)
                pendientes = agregados
            else:
                pendientes = nombres_finales
            for nombre in pendientes:
                if nombre not in existentes:
                    try:
                        supabase.table("grupos").insert({"nombre": nombre}).execute()
                    except Exception:
                        pass
            for anterior, nuevo in renombres:
                _aplicar_renombre_local(anterior, nuevo)
            try:
                fresco = supabase.table("grupos").select("*").order("nombre").execute().data or []
                if fresco:
                    st.session_state.grupos_df = pd.DataFrame(fresco)
            except Exception:
                st.session_state.grupos_df = pd.DataFrame(
                    {"nombre": nombres_finales}
                )
            nad_fresh = supabase.table("nadadores").select("*").execute().data
            if nad_fresh:
                fresh_df = pd.DataFrame(nad_fresh)
                if "id" in fresh_df.columns:
                    fresh_df = fresh_df.rename(columns={"id": "id_nadador"})
                st.session_state.nadadores_df = aplicar_categoria_en_memoria(fresh_df)
            st.success("Grupos guardados.")
            st.rerun()
        except Exception as error_grupos:
            st.error(f"No se pudieron guardar los grupos: {error_grupos}")
        return

    for anterior, nuevo in renombres:
        _aplicar_renombre_local(anterior, nuevo)
    catalogo = st.session_state.get("grupos_df")
    if catalogo is None or catalogo.empty or "nombre" not in catalogo.columns:
        finales = nombres_finales
    else:
        mapa = dict(renombres)
        finales = []
        for nombre in catalogo["nombre"].tolist():
            nombre = mapa.get(_texto_limpio(nombre), _texto_limpio(nombre))
            if nombre and nombre not in finales:
                finales.append(nombre)
        for nombre in agregados:
            if nombre not in finales:
                finales.append(nombre)
    st.session_state.grupos_df = pd.DataFrame(
        {"id": list(range(1, len(finales) + 1)), "nombre": finales}
    )
    st.success("Grupos guardados en esta sesión.")
    st.rerun()


def gestionar_nadadores():
    """Muestra el panel de gestión de perfiles de los nadadores."""
    st.header("👥 Gestión de Perfiles de Nadadores")
    rol = st.session_state.user_role
    if rol not in ['Entrenador', 'Master', 'Directiva']:
        st.error("Solamente la directiva, los entrenadores y el master pueden entrar a perfiles.")
        return
    puede_editar_fichas = rol in ['Entrenador', 'Master']

    tp1, tp2, tp3 = st.tabs(["Perfiles", "📏 Datos Fisiológicos", "Configurar grupos"])

    with tp1:
        fichas_aviso = st.session_state.nadadores_df
        if fichas_aviso is not None and not fichas_aviso.empty and "nombre" in fichas_aviso.columns:
            if "fecha_nacimiento" in fichas_aviso.columns:
                faltan_fecha = [
                    str(n) for n, f in zip(fichas_aviso["nombre"], fichas_aviso["fecha_nacimiento"])
                    if not _texto_limpio(formatear_fecha_nacimiento(f)) and pd.notna(n) and str(n).strip()
                ]
            else:
                faltan_fecha = [str(n) for n in fichas_aviso["nombre"] if pd.notna(n) and str(n).strip()]
            if faltan_fecha:
                st.warning("Faltan nadadores con fecha de nacimiento: " + ", ".join(faltan_fecha))
        if puede_editar_fichas:
            st.write("Edita el nombre, la fecha, el grupo, el sexo y Activo. La edad y la categoría quedan en gris y se calculan al apretar Guardar perfiles.")
        else:
            st.info("La directiva ve las fichas y puede cambiar los nombres de los grupos en Configurar grupos. El nombre y la fecha los editan el entrenador y el master.")
        st.caption("La fecha se escribe DD/MM/AAAA. En el encabezado de cada columna puedes ordenar, con un clic, y filtrar desde su menú, como en Excel. Lo que ocultas no se borra. Termina la celda antes de guardar.")
        if st.session_state.pop("perfil_guardado", False):
            st.success("Guardado. La categoría quedó calculada con la fecha de nacimiento.")
        df = st.session_state.nadadores_df.copy()
        if 'id' in df.columns:
            df = df.drop(columns=['id'])
        if "activo" not in df.columns:
            df["activo"] = True
        else:
            df["activo"] = df["activo"].map(es_nadador_activo)
        if "fecha_nacimiento" not in df.columns:
            df["fecha_nacimiento"] = ""
        df["fecha_nacimiento"] = df["fecha_nacimiento"].map(formatear_fecha_nacimiento)
        if "grupo" not in df.columns:
            df["grupo"] = ""
        if "categoria" not in df.columns:
            df["categoria"] = ""
        df = con_edad_y_categoria(df)
        columnas_editor = ["nombre", "fecha_nacimiento", "edad", "categoria", "grupo", "sexo", "activo", "id_nadador"]
        df = df[columnas_editor]
        opciones_grupo = lista_grupos()
        df["grupo"] = df["grupo"].map(_texto_limpio)
        for grupo_extra in df["grupo"].tolist():
            if grupo_extra and grupo_extra not in opciones_grupo:
                opciones_grupo.append(grupo_extra)
        if "" not in opciones_grupo:
            opciones_grupo = [""] + opciones_grupo
        total_perfiles = len(df)
        borrador = st.session_state.pop("perfiles_borrador", None)
        if isinstance(borrador, pd.DataFrame):
            for col in columnas_editor:
                if col not in borrador.columns:
                    borrador[col] = True if col == "activo" else ""
            df = borrador[columnas_editor].copy()
        generacion = int(st.session_state.get("perfiles_grid_gen", 0))
        clave_editor = f"editor_perfiles_{generacion}"
        if df.empty:
            st.info("Todavía no hay nadadores.")
            edited_df = df
        else:
            edited_df = grilla_perfiles(df, opciones_grupo, puede_editar_fichas, clave_editor)
        agregar_nadador = False
        guardar_perfiles = False
        if puede_editar_fichas:
            col_agregar, col_guardar = st.columns(2)
            with col_agregar:
                agregar_nadador = st.button("Agregar nadador", key="agregar_nadador")
            with col_guardar:
                guardar_perfiles = st.button("Guardar perfiles", type="primary", key="guardar_perfiles")
        if agregar_nadador:
            base = edited_df.copy() if isinstance(edited_df, pd.DataFrame) else df.copy()
            for col in columnas_editor:
                if col not in base.columns:
                    base[col] = ""
            base = base[columnas_editor]
            fila = {col: "" for col in columnas_editor}
            fila["activo"] = True
            st.session_state.perfiles_borrador = pd.concat([base, pd.DataFrame([fila])], ignore_index=True)
            st.session_state.perfiles_grid_gen = generacion + 1
            st.rerun()
        if guardar_perfiles and total_perfiles and (not isinstance(edited_df, pd.DataFrame) or edited_df.empty):
            st.error("No pude leer la tabla. No se guardó nada.")
            guardar_perfiles = False
        if guardar_perfiles:
            supabase = init_connection()
            if supabase:
                errores = []
                falta_columna = False
                try:
                    for _, row in edited_df.iterrows():
                        nombre = str(row.get("nombre") or "").strip()
                        if not nombre or nombre.lower() == "none":
                            continue
                        sexo = _texto_limpio(row.get("sexo"))
                        if sexo not in ("Femenino", "Masculino"):
                            errores.append(f"{nombre}: elige Femenino o Masculino.")
                            continue
                        id_val = _anio_entero(row.get("id_nadador"))
                        grupo = _texto_limpio(row.get("grupo"))
                        if not grupo:
                            errores.append(f"{nombre}: elige un grupo.")
                            continue
                        fecha = parse_fecha_nacimiento(row.get("fecha_nacimiento"))
                        if fecha == "invalid":
                            errores.append(f"{nombre}: la fecha debe ir en formato DD/MM/AAAA.")
                            continue
                        if fecha is None and id_val is None:
                            errores.append(f"{nombre}: indica la fecha de nacimiento (DD/MM/AAAA).")
                            continue
                        cat = None
                        if fecha is not None:
                            anio = fecha.year
                            if anio < 1920 or anio > datetime.now().year:
                                errores.append(f"{nombre}: el año {anio} no es válido.")
                                continue
                            cat = categoria_por_anio_nacimiento(anio)
                        rec = {
                            "nombre": nombre,
                            "sexo": sexo,
                            "fecha_nacimiento": None if fecha is None else fecha.strftime("%Y-%m-%d"),
                            "grupo": grupo,
                            "activo": es_nadador_activo(row.get("activo")),
                        }
                        if fecha is not None:
                            rec["categoria"] = cat

                        def _enviar(payload):
                            if id_val is not None:
                                supabase.table("nadadores").update(payload).eq("id", id_val).execute()
                            else:
                                supabase.table("nadadores").insert(payload).execute()

                        payload = dict(rec)
                        ultimo_error = None
                        for _intento in range(4):
                            try:
                                _enviar(payload)
                                ultimo_error = None
                                break
                            except Exception as e_fila:
                                ultimo_error = e_fila
                                msg = str(e_fila)
                                if "fecha_nacimiento" in payload and "fecha_nacimiento" in msg:
                                    payload.pop("fecha_nacimiento", None)
                                    falta_columna = True
                                    continue
                                if "activo" in payload and "activo" in msg:
                                    payload.pop("activo", None)
                                    falta_columna = True
                                    continue
                                break
                        if ultimo_error is not None:
                            errores.append(f"{nombre}: {ultimo_error}")

                    nad_fresh = supabase.table("nadadores").select("*").execute().data
                    if nad_fresh:
                        fresh_df = pd.DataFrame(nad_fresh)
                        if 'id' in fresh_df.columns:
                            if 'id_nadador' in fresh_df.columns:
                                fresh_df = fresh_df.drop(columns=['id_nadador'])
                            fresh_df = fresh_df.rename(columns={'id': 'id_nadador'})
                        fresh_df = aplicar_categoria_en_memoria(fresh_df)
                        st.session_state.nadadores_df = fresh_df
                    if falta_columna:
                        st.warning("La base todavía no tiene alguna columna nueva (fecha de nacimiento o activo). El resto del perfil se guardó.")
                    if errores:
                        st.error("No se guardaron algunas filas: " + " | ".join(errores))
                    elif not falta_columna:
                        st.session_state.perfil_guardado = True
                        st.session_state.perfiles_grid_gen = generacion + 1
                        st.session_state.pop(clave_editor, None)
                        st.rerun()
                except Exception as e:
                    st.error(f"Error Supabase guardando perfiles: {e}")
            else:
                editado = edited_df.copy()
                editado = editado[editado["nombre"].map(lambda n: bool(_texto_limpio(n)))].copy()
                fechas = editado["fecha_nacimiento"].map(parse_fecha_nacimiento)
                sexos_ok = editado["sexo"].map(lambda s: _texto_limpio(s) in ("Femenino", "Masculino"))
                grupos_ok = editado["grupo"].map(lambda g: bool(_texto_limpio(g)))
                if editado.empty:
                    st.error("No hay nadadores para guardar.")
                elif (fechas == "invalid").any():
                    st.error("La fecha debe ir en formato DD/MM/AAAA.")
                elif not sexos_ok.all() or not grupos_ok.all():
                    st.error("Cada nadador necesita sexo y grupo.")
                else:
                    editado = editado.drop(columns=["edad"], errors="ignore")
                    editado["fecha_nacimiento"] = fechas.map(lambda f: None if f is None else f.strftime("%Y-%m-%d"))
                    editado["categoria"] = [
                        categoria_por_anio_nacimiento(f.year) if f is not None else cat
                        for f, cat in zip(fechas, editado["categoria"])
                    ]
                    st.session_state.nadadores_df = aplicar_categoria_en_memoria(editado)
                    st.session_state.perfiles_grid_gen = generacion + 1
                    st.session_state.pop(clave_editor, None)
                    st.session_state.perfil_guardado = True
                    st.rerun()

    with tp2:
        st.write("Registra y visualiza la evolución física de cada nadador. Incluye medidas clave para el rendimiento en natación.")
        nad_fis_sel = st.selectbox("Selecciona un nadador:", st.session_state.nadadores_df['nombre'].tolist(), key="nad_fis")
        nad_fis_row = st.session_state.nadadores_df[st.session_state.nadadores_df['nombre'] == nad_fis_sel]
        id_nad_fis = int(nad_fis_row.iloc[0]['id_nadador']) if not nad_fis_row.empty else None

        if not puede_editar_fichas:
            st.info("La directiva puede revisar las medidas. El entrenador y el master las registran.")
        else:
            with st.form("form_datos_fisicos"):
                st.markdown("**Medidas Antropométricas**")
                cf1, cf2, cf3 = st.columns(3)
                with cf1:
                    fecha_fis    = st.date_input("Fecha", datetime.today(), key="fecha_fis")
                    estatura     = st.number_input("Estatura (cm)", min_value=50.0, max_value=250.0, value=160.0, step=0.5, help="Talla de pie sin calzado")
                with cf2:
                    peso         = st.number_input("Peso (kg)", min_value=10.0, max_value=200.0, value=55.0, step=0.1)
                    envergadura  = st.number_input("Envergadura de brazos (cm)", min_value=50.0, max_value=300.0, value=165.0, step=0.5,
                                                   help="Distancia punta a punta con los brazos extendidos horizontalmente")
                with cf3:
                    talla_sent   = st.number_input("Talla sentado (cm)", min_value=30.0, max_value=160.0, value=85.0, step=0.5,
                                                   help="Altura desde la silla hasta la coronilla. Indica longitud de tronco.")
                    porc_grasa   = st.number_input("% Grasa corporal", min_value=0.0, max_value=60.0, value=15.0, step=0.1,
                                                   help="Porcentaje de masa grasa estimado (pliegues cutáneos o bioimpedancia)")
                obs_fis = st.text_input("Observaciones", placeholder="Opcional")

                if st.form_submit_button("💾 Guardar Datos Físicos", type="primary"):
                    if id_nad_fis:
                        rec_fis = {
                            "id_nadador": id_nad_fis,
                            "fecha": fecha_fis.strftime('%Y-%m-%d'),
                            "estatura_cm": estatura, "peso_kg": peso,
                            "envergadura_cm": envergadura, "talla_sentado_cm": talla_sent,
                            "porc_grasa": porc_grasa, "observaciones": obs_fis
                        }
                        supabase = init_connection()
                        if supabase:
                            try:
                                supabase.table("datos_fisicos").insert(rec_fis).execute()
                                st.success("✅ Datos físicos guardados.")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Error BD: {e}")
                        else:
                            st.success("Modo local: Datos guardados (simulado).")

        # ── Historial tabular + gráficas ──
        dfis = st.session_state.get('datos_fisicos_df', pd.DataFrame())
        if not dfis.empty and 'id_nadador' in dfis.columns and id_nad_fis:
            hist_fis = dfis[dfis['id_nadador'] == id_nad_fis].copy()
            if not hist_fis.empty:
                hist_fis['fecha'] = pd.to_datetime(hist_fis['fecha'])
                hist_fis = hist_fis.sort_values('fecha')
                # IMC calculado
                if 'peso_kg' in hist_fis.columns and 'estatura_cm' in hist_fis.columns:
                    hist_fis['IMC'] = (hist_fis['peso_kg'] / ((hist_fis['estatura_cm']/100)**2)).round(2)
                # Índice Envergadura/Estatura (bueno en natación si > 1)
                if 'envergadura_cm' in hist_fis.columns and 'estatura_cm' in hist_fis.columns:
                    hist_fis['Env/Est'] = (hist_fis['envergadura_cm'] / hist_fis['estatura_cm']).round(3)

                st.markdown(f"**Historial Fisiológico — {nad_fis_sel}:**")
                cols_fis = [c for c in ['fecha','estatura_cm','peso_kg','IMC','envergadura_cm','Env/Est','talla_sentado_cm','porc_grasa','observaciones'] if c in hist_fis.columns]
                st.dataframe(hist_fis[cols_fis], use_container_width=True, hide_index=True)

                # Gráfica 1: Estatura, Envergadura y Talla sentado
                fig_talla = go.Figure()
                fig_talla.add_trace(go.Scatter(x=hist_fis['fecha'], y=hist_fis['estatura_cm'], name='Estatura (cm)', line=dict(color='#1f77b4', width=2)))
                if 'envergadura_cm' in hist_fis.columns:
                    fig_talla.add_trace(go.Scatter(x=hist_fis['fecha'], y=hist_fis['envergadura_cm'], name='Envergadura (cm)', line=dict(color='#2ca02c', width=2, dash='dash')))
                if 'talla_sentado_cm' in hist_fis.columns:
                    fig_talla.add_trace(go.Scatter(x=hist_fis['fecha'], y=hist_fis['talla_sentado_cm'], name='Talla sentado (cm)', line=dict(color='#9467bd', width=2, dash='dot')))
                fig_talla.update_layout(
                    title=f"Medidas de Longitud — {nad_fis_sel}",
                    xaxis=dict(title="Fecha"), yaxis=dict(title="cm"),
                    legend=dict(orientation='h', y=-0.25), height=320,
                    plot_bgcolor='rgba(0,0,0,0)', paper_bgcolor='rgba(0,0,0,0)'
                )
                st.plotly_chart(fig_talla, use_container_width=True)

                # Gráfica 2: Peso y % Grasa
                fig_comp = go.Figure()
                fig_comp.add_trace(go.Scatter(x=hist_fis['fecha'], y=hist_fis['peso_kg'], name='Peso (kg)', line=dict(color='#e07b00', width=2)))
                if 'porc_grasa' in hist_fis.columns:
                    fig_comp.add_trace(go.Scatter(x=hist_fis['fecha'], y=hist_fis['porc_grasa'], name='% Grasa', line=dict(color='#d62728', width=2, dash='dash'), yaxis='y2'))
                fig_comp.update_layout(
                    title=f"Composición Corporal — {nad_fis_sel}",
                    xaxis=dict(title="Fecha"),
                    yaxis=dict(title="Peso (kg)"),
                    yaxis2=dict(title="% Grasa", overlaying='y', side='right'),
                    legend=dict(orientation='h', y=-0.25), height=320,
                    plot_bgcolor='rgba(0,0,0,0)', paper_bgcolor='rgba(0,0,0,0)'
                )
                st.plotly_chart(fig_comp, use_container_width=True)
            else:
                st.info("Aún no hay datos fisiológicos registrados para este nadador.")
        else:
            st.info("Aún no hay datos fisiológicos registrados.")

    with tp3:
        st.write("Agrega grupos o cámbiales el nombre. Esos nombres son los que aparecen en el menú de cada ficha.")
        st.caption("Un cambio de nombre se aplica en las fichas, en las cuentas de entrenador, en las incidencias y en los tests. Desde aquí no se elimina un grupo.")
        editor_grupos = pd.DataFrame({"anterior": lista_grupos(), "nombre": lista_grupos()})
        grupos_editados = st.data_editor(
            editor_grupos,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            column_config={
                "anterior": None,
                "nombre": st.column_config.TextColumn("Grupo", required=True),
            },
            key="editor_grupos",
        )
        if st.button("Guardar grupos", type="primary"):
            filas_grupo = grupos_editados.to_dict("records")
            renombres, agregados, errores_grupo = cambios_de_grupos(filas_grupo)
            if errores_grupo:
                st.error(" ".join(errores_grupo))
            else:
                nombres_finales = []
                for fila in filas_grupo:
                    nombre = _texto_limpio(fila.get("nombre"))
                    if nombre and nombre not in nombres_finales:
                        nombres_finales.append(nombre)
                _guardar_catalogo_grupos(renombres, agregados, nombres_finales)

def configurar_marcas():
    """Muestra el contenido de la configuración de Marcas Mínimas por Categoría."""
    st.header("⚙️ Configuración de Marcas Mínimas")
    
    # 1. Verificación de permisos
    if st.session_state.user_role not in ['Entrenador', 'Master', 'Directiva']:
        st.error("No tienes permiso para configurar las metas del equipo.")
        return
        
    if st.session_state.pop("marcas_cargadas", None):
        st.success(st.session_state.pop("marcas_cargadas_msg", "Marcas actualizadas."))

    tab_una, tab_masiva = st.tabs(["📝 Una a una", "📥 Carga masiva"])

    # 2. Definición de opciones para los desplegables (Matching con la DB)
    cats_oficiales = [
        'Infantil A', 'Infantil B1', 'Infantil B2', 
        'Juvenil A1', 'Juvenil A2', 'Juvenil B', 'Mayores'
    ]
    
    estilos_oficiales = [
        '50 Libre', '100 Libre', '200 Libre', '400 Libre', '800 Libre', '1500 Libre',
        '50 Espalda', '100 Espalda', '200 Espalda',
        '50 Pecho', '100 Pecho', '200 Pecho',
        '50 Mariposa', '100 Mariposa', '200 Mariposa',
        '100 IM', '200 IM', '400 IM'
    ]

    with tab_una:
        st.info("ℹ️ Ingresa los tiempos en formato **MM:SS,MS** (Ejemplo: 01:05,50). La columna 'Segundos' se calculará automáticamente al guardar.")

        # 3. Preparar los datos para el editor
        df = st.session_state.marcas_df.copy()
        
        # Asegurarnos de que las columnas necesarias existan para evitar errores en el editor
        for col in ['categoria', 'estilo', 'sexo', 'tiempo_objetivo', 'segundos']:
            if col not in df.columns:
                df[col] = None

        # 4. El Editor de Datos (Data Editor)
        edited_df = st.data_editor(
            df, 
            use_container_width=True, 
            num_rows="dynamic",
            column_config={
                "categoria": st.column_config.SelectboxColumn("Categoría", options=cats_oficiales, required=True),
                "estilo": st.column_config.SelectboxColumn("Estilo", options=estilos_oficiales, required=True),
                "sexo": st.column_config.SelectboxColumn("Sexo", options=["Masculino", "Femenino", "Ambos"], required=True),
                "tiempo_objetivo": st.column_config.TextColumn("Marca (MM:SS,MS)", required=True),
                "segundos": st.column_config.NumberColumn("Segundos (Auto)", disabled=True, format="%.2f")
            },
            hide_index=True,
            key="editor_marcas"
        )
        
        # 5. Lógica de Guardado
        if st.button("Guardar Cambios permanentemente", type="primary"):
            # PASO CRÍTICO: Convertir el texto de tiempo a segundos antes de enviar a Supabase
            try:
                # Aplicamos la función de conversión a cada fila
                edited_df['segundos'] = edited_df['tiempo_objetivo'].apply(convertir_tiempo_a_segundos)
                
                # Actualizamos el estado de la sesión
                st.session_state.marcas_df = edited_df.copy()
                
                supabase = init_connection()
                if supabase:
                    # Limpiar datos viejos y cargar los nuevos (Estrategia de reseteo)
                    # Nota: .neq("categoria", "ELIMINATODO") es un truco para borrar todo el contenido
                    supabase.table("marcas_minimas").delete().neq("categoria", "ELIMINATODO").execute()

                    # Dentro de la lógica de guardado:
                    recs = edited_df.to_dict('records')
                    # Asegúrate de que el diccionario tenga las llaves correctas para la BD
                    for r in recs:
                        r['segundos_objetivo'] = r.pop('segundos') # Cambiamos el nombre para que coincida con SQL
                    if recs:
                        supabase.table("marcas_minimas").insert(recs).execute()
                    
                    st.success("✅ ¡Configuración guardada exitosamente en la base de datos!")
                    st.balloons()
                else:
                    st.warning("⚠️ Modo local: Los cambios se guardaron solo para esta sesión.")
                    
            except Exception as e:
                st.error(f"❌ Error al procesar los datos: {e}")
                st.info("Asegúrate de que todos los tiempos tengan el formato correcto (ej: 01:30,00)")

    with tab_masiva:
        import io as _io
        st.info(
            "💡 **Pasos:**  \n"
            "1. Descarga la plantilla. Ya trae cada categoría, estilo y sexo, y el tiempo si ya existe.  \n"
            "2. Completa **tiempo_objetivo** en formato MM:SS,MS (ejemplo: 01:05,50). Las filas vacías se ignoran.  \n"
            "3. Sube el CSV o Excel. Solo se agregan o actualizan las filas del archivo; el resto de las marcas sigue igual."
        )
        actuales = {}
        base = st.session_state.marcas_df
        if not base.empty and {"categoria", "estilo", "sexo"}.issubset(base.columns):
            col_tiempo = "tiempo_objetivo" if "tiempo_objetivo" in base.columns else None
            for _, row in base.iterrows():
                tiempo = "" if col_tiempo is None or pd.isna(row.get(col_tiempo)) else str(row.get(col_tiempo)).strip()
                actuales[(str(row["categoria"]), str(row["estilo"]), str(row["sexo"]))] = tiempo
        filas_plantilla = []
        for cat in cats_oficiales:
            for estilo in estilos_oficiales:
                for sexo in ("Masculino", "Femenino"):
                    filas_plantilla.append({
                        "categoria": cat,
                        "estilo": estilo,
                        "sexo": sexo,
                        "tiempo_objetivo": actuales.get((cat, estilo, sexo), ""),
                    })
        for (cat, estilo, sexo), tiempo in actuales.items():
            if sexo == "Ambos":
                filas_plantilla.append({
                    "categoria": cat, "estilo": estilo, "sexo": sexo, "tiempo_objetivo": tiempo,
                })
        buf_marcas = _io.StringIO()
        pd.DataFrame(filas_plantilla).to_csv(buf_marcas, index=False)
        st.download_button(
            "📥 Descargar plantilla de marcas",
            buf_marcas.getvalue().encode("utf-8"),
            "plantilla_marcas_minimas.csv",
            "text/csv",
        )
        st.markdown("---")
        up_marcas = st.file_uploader("Sube tu archivo (CSV o Excel)", type=["csv", "xlsx"], key="up_marcas")
        if up_marcas:
            try:
                df_up = pd.read_csv(up_marcas, encoding="utf-8-sig") if up_marcas.name.lower().endswith(".csv") else pd.read_excel(up_marcas)
                recs, errores, avisos = preparar_carga_marcas(df_up, cats_oficiales, estilos_oficiales)
                if errores:
                    st.error("No se cargó nada. Corrige el archivo y vuelve a subirlo.\n\n" + "\n".join(f"- {e}" for e in errores))
                else:
                    for aviso in avisos:
                        st.warning(aviso)
                    if not recs:
                        st.warning("No hay filas con tiempo para cargar.")
                    else:
                        st.write("🔍 Vista previa de lo que se va a guardar:")
                        st.dataframe(pd.DataFrame(recs), use_container_width=True, hide_index=True)
                        if st.button("🚀 Cargar marcas del archivo", type="primary"):
                            sb = init_connection()
                            if sb:
                                try:
                                    sb.table("marcas_minimas").upsert(
                                        recs, on_conflict="categoria,estilo,sexo"
                                    ).execute()
                                    fresco = sb.table("marcas_minimas").select("*").execute().data
                                    if fresco:
                                        m_df = pd.DataFrame(fresco)
                                        if "segundos_objetivo" in m_df.columns and "segundos" not in m_df.columns:
                                            m_df = m_df.rename(columns={"segundos_objetivo": "segundos"})
                                        st.session_state.marcas_df = m_df
                                    st.session_state.marcas_cargadas = True
                                    st.session_state.marcas_cargadas_msg = f"✅ {len(recs)} marcas cargadas. Las que no venían en el archivo se mantuvieron."
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"❌ Error BD: {e}")
                            else:
                                nuevas = pd.DataFrame(recs).rename(columns={"segundos_objetivo": "segundos"})
                                previas = st.session_state.marcas_df.copy()
                                if not previas.empty and {"categoria", "estilo", "sexo"}.issubset(previas.columns):
                                    claves = set(zip(nuevas["categoria"], nuevas["estilo"], nuevas["sexo"]))
                                    mask = [
                                        (c, e, s) not in claves
                                        for c, e, s in zip(previas["categoria"], previas["estilo"], previas["sexo"])
                                    ]
                                    previas = previas.loc[mask]
                                st.session_state.marcas_df = pd.concat([previas, nuevas], ignore_index=True)
                                st.session_state.marcas_cargadas = True
                                st.session_state.marcas_cargadas_msg = f"✅ {len(recs)} marcas cargadas en esta sesión. Las que no venían en el archivo se mantuvieron."
                                st.rerun()
            except Exception as e:
                st.error(f"❌ Error al procesar archivo: {e}")


def panel_master():
    """Panel exclusivo del administrador."""
    st.header("🛡️ Panel de Administración Master")
    st.write("Gestiona el acceso de los usuarios nuevos que se han registrado.")
    st.write("Crea cuentas de acceso para tu equipo. Las cuentas creadas aquí se activan automáticamente.")
    
    etiquetas_fichas = {}
    fichas = st.session_state.nadadores_df
    if fichas is not None and not fichas.empty:
        for _, ficha in fichas.iterrows():
            id_ficha = _anio_entero(ficha.get("id_nadador"))
            if id_ficha is None:
                continue
            marca = "" if es_nadador_activo(ficha.get("activo")) else " · inactivo"
            etiquetas_fichas[f"{ficha.get('nombre')} ({ficha.get('grupo') or 'sin grupo'}){marca}"] = id_ficha

    with st.expander("➕ Crear Nueva Cuenta", expanded=True):
        st.caption("La contraseña que escribas es temporal. En el primer ingreso hay que cambiarla. Para una familia, crea una cuenta Nadador con su correo y la primera ficha. Después puedes sumar a los otros hijos a ese mismo correo.")
        with st.form("form_crear_usuario"):
            c1, c2 = st.columns(2)
            with c1:
                nuevo_nombre = st.text_input("Nombre Completo")
                nuevo_email = st.text_input("Correo Electrónico")
                nuevos_grupos = st.multiselect("Grupos Asignados (Opcional)", ["Todos"] + lista_grupos())
            with c2:
                nueva_clave = st.text_input("Contraseña Temporal", type="password")
                nuevo_rol = st.selectbox("Rol del Usuario", ["Nadador", "Entrenador", "Directiva", "Master"])
                ficha_cuenta = st.selectbox(
                    "Ficha del nadador (obligatoria si el rol es Nadador)",
                    ["—"] + list(etiquetas_fichas),
                )
            
            if st.form_submit_button("Crear y Autorizar Usuario"):
                if nuevo_nombre and nuevo_email and nueva_clave:
                    correo = nuevo_email.strip().lower()
                    correos = st.session_state.usuarios_df["email"].astype(str).str.strip().str.lower()
                    if correo in correos.values:
                        st.error("Este correo ya existe en la base de datos.")
                    elif nuevo_rol == "Nadador" and ficha_cuenta == "—":
                        st.error("Elige la ficha del nadador. Esa cuenta solo verá a ese nadador.")
                    else:
                        supabase = init_connection()
                        if supabase:
                            try:
                                rec_usuario = {
                                    "nombre": nuevo_nombre, "email": correo,
                                    "clave": nueva_clave, "rol": nuevo_rol, "validado": True,
                                    "grupos_asignados": [] if nuevo_rol == "Nadador" else nuevos_grupos,
                                    "debe_cambiar_clave": True,
                                }
                                if nuevo_rol == "Nadador":
                                    rec_usuario["id_nadador"] = int(etiquetas_fichas[ficha_cuenta])
                                pendiente = dict(rec_usuario)
                                ultimo_error = None
                                for _ in range(3):
                                    try:
                                        supabase.table("usuarios").insert(pendiente).execute()
                                        ultimo_error = None
                                        break
                                    except Exception as e_ins:
                                        ultimo_error = e_ins
                                        mensaje = str(e_ins)
                                        quito = False
                                        for col in ("id_nadador", "debe_cambiar_clave"):
                                            if col in pendiente and col in mensaje:
                                                pendiente.pop(col, None)
                                                quito = True
                                        if not quito:
                                            break
                                if ultimo_error is not None:
                                    raise ultimo_error
                                if nuevo_rol == "Nadador" and "id_nadador" not in pendiente:
                                    st.warning("La cuenta se creó, pero la base todavía no puede vincular la ficha. Ejecuta migracion_activo_y_cuenta.sql.")
                                if "debe_cambiar_clave" not in pendiente:
                                    st.warning("La cuenta se creó, pero esta base todavía no obliga a cambiar la contraseña en el primer ingreso. Ejecuta migracion_clave_inicial.sql.")
                                fresco = supabase.table("usuarios").select("*").execute().data
                                if fresco:
                                    u_df = pd.DataFrame(fresco)
                                    if "id" in u_df.columns:
                                        u_df = u_df.rename(columns={"id": "id_usuario"})
                                    st.session_state.usuarios_df = u_df
                                if nuevo_rol == "Nadador" and "id_nadador" in pendiente:
                                    creada = u_df[u_df["email"].astype(str).str.strip().str.lower() == correo] if fresco else pd.DataFrame()
                                    if not creada.empty:
                                        ok_vinculo, error_vinculo = anotar_ficha_en_cuenta(
                                            supabase, creada.iloc[0]["id_usuario"], pendiente["id_nadador"]
                                        )
                                        if not ok_vinculo and "cuentas_fichas" in error_vinculo:
                                            st.warning("La cuenta ve a ese nadador. Para sumar hermanos hace falta la tabla de vínculos.")
                                st.success(f"¡Cuenta para {nuevo_nombre} creada! Envíale el correo y la contraseña temporal. Al entrar por primera vez tendrá que cambiarla.")
                            except Exception as e: st.error(f"Error BD: {e}")
                        else:
                            st.info("Prototipo local: Usuario creado temporalmente.")
                else:
                    st.error("Completa todos los campos.")

    st.markdown("---")
    st.subheader("Agregar otro nadador al mismo correo")
    st.write("Sirve para una familia. El correo sigue siendo uno y, al entrar, eligen a cuál de sus nadadores miran.")
    cuentas_nad = st.session_state.usuarios_df
    if "rol" in cuentas_nad.columns:
        cuentas_nad = cuentas_nad[cuentas_nad["rol"] == "Nadador"]
    else:
        cuentas_nad = cuentas_nad.iloc[0:0]
    if cuentas_nad.empty or not etiquetas_fichas:
        st.info("Cuando exista una cuenta con rol Nadador y al menos una ficha, podrás sumar nadadores aquí.")
    else:
        opciones_cuentas = [
            f"{row.get('nombre')} · {row.get('email')}"
            for _, row in cuentas_nad.iterrows()
        ]
        cuenta_sel = st.selectbox("Cuenta", opciones_cuentas, key="vincular_cuenta")
        ficha_sel = st.selectbox("Nadador que se suma", list(etiquetas_fichas), key="vincular_ficha")
        if st.button("Agregar a esta cuenta", type="primary"):
            fila_cuenta = cuentas_nad.iloc[opciones_cuentas.index(cuenta_sel)]
            supabase = init_connection()
            if supabase:
                try:
                    id_usuario = int(fila_cuenta["id_usuario"])
                    id_ficha = int(etiquetas_fichas[ficha_sel])
                    ok_vinculo, error_vinculo = anotar_ficha_en_cuenta(supabase, id_usuario, id_ficha)
                    if not ok_vinculo:
                        raise RuntimeError(error_vinculo)
                    if _anio_entero(fila_cuenta.get("id_nadador")) is None:
                        supabase.table("usuarios").update({"id_nadador": id_ficha}).eq("id", id_usuario).execute()
                    fresco = supabase.table("usuarios").select("*").execute().data
                    if fresco:
                        u_df = pd.DataFrame(fresco)
                        if "id" in u_df.columns:
                            u_df = u_df.rename(columns={"id": "id_usuario"})
                        st.session_state.usuarios_df = u_df
                    leer_cuentas_fichas()
                    st.success("Ese nadador quedó en el mismo correo.")
                except Exception as e:
                    st.error(f"No se pudo agregar. Si falta la tabla de vínculos, ejecuta migracion_cuentas_fichas.sql. Detalle: {e}")
            else:
                st.info("Prototipo local: el vínculo no se guarda en Supabase.")

        st.markdown("---")
        st.subheader("Dar un correo propio")
        st.write("Cuando un nadador que comparte el correo familiar quiera el suyo, se crea otra cuenta y sale de la familiar. Los demás hijos siguen en el correo de antes.")
        cuenta_propia = st.selectbox("Cuenta familiar", opciones_cuentas, key="separar_cuenta")
        fila_propia = cuentas_nad.iloc[opciones_cuentas.index(cuenta_propia)]
        tabla_vinculos = leer_cuentas_fichas()
        ids_familia = ids_vinculados(fila_propia.get("id_usuario"), fila_propia.get("id_nadador"), tabla_vinculos)
        nombres_fichas = fichas_por_id(st.session_state.nadadores_df)
        opciones_separar = {
            nombres_fichas.get(clave, f"Ficha {clave}"): clave for clave in ids_familia if nombres_fichas.get(clave)
        }
        if not opciones_separar:
            st.caption("Esta cuenta todavía no tiene un nadador para separar.")
        else:
            with st.form("form_correo_propio"):
                ficha_propia = st.selectbox("Nadador que se separa", list(opciones_separar))
                correo_propio = st.text_input("Correo nuevo")
                clave_propia = st.text_input("Contraseña temporal", type="password")
                if st.form_submit_button("Crear correo propio"):
                    correo_nuevo = correo_propio.strip().lower()
                    correos_actuales = st.session_state.usuarios_df["email"].astype(str).str.strip().str.lower()
                    if not correo_nuevo or not clave_propia:
                        st.error("Escribe el correo nuevo y una contraseña temporal.")
                    elif correo_nuevo in correos_actuales.values:
                        st.error("Ese correo ya tiene una cuenta.")
                    else:
                        supabase = init_connection()
                        if supabase:
                            try:
                                id_familia = int(fila_propia["id_usuario"])
                                id_ficha = int(opciones_separar[ficha_propia])
                                supabase.table("usuarios").insert({
                                    "nombre": nombres_fichas.get(id_ficha, ficha_propia),
                                    "email": correo_nuevo,
                                    "clave": clave_propia,
                                    "rol": "Nadador",
                                    "validado": True,
                                    "grupos_asignados": [],
                                    "id_nadador": id_ficha,
                                    "debe_cambiar_clave": True,
                                }).execute()
                                fresco = supabase.table("usuarios").select("*").execute().data or []
                                u_df = pd.DataFrame(fresco)
                                if "id" in u_df.columns:
                                    u_df = u_df.rename(columns={"id": "id_usuario"})
                                nueva = u_df[u_df["email"].astype(str).str.strip().str.lower() == correo_nuevo]
                                if not nueva.empty:
                                    anotar_ficha_en_cuenta(supabase, nueva.iloc[0]["id_usuario"], id_ficha)
                                supabase.table("cuentas_fichas").delete().eq("id_usuario", id_familia).eq("id_nadador", id_ficha).execute()
                                restantes = [clave for clave in ids_familia if clave != id_ficha]
                                if _anio_entero(fila_propia.get("id_nadador")) == id_ficha:
                                    supabase.table("usuarios").update(
                                        {"id_nadador": restantes[0] if restantes else None}
                                    ).eq("id", id_familia).execute()
                                    fresco = supabase.table("usuarios").select("*").execute().data or []
                                    u_df = pd.DataFrame(fresco)
                                    if "id" in u_df.columns:
                                        u_df = u_df.rename(columns={"id": "id_usuario"})
                                st.session_state.usuarios_df = u_df
                                leer_cuentas_fichas()
                                st.success("El nadador quedó con su correo. En el primer ingreso tiene que cambiar la contraseña temporal.")
                            except Exception as e:
                                st.error(f"No se pudo separar. Detalle: {e}")
                        else:
                            st.info("Prototipo local: el correo propio no se guarda en Supabase.")

    st.markdown("---")
    st.subheader("Directorio de Usuarios Activos")
    directorio = st.session_state.usuarios_df.copy()
    try:
        nombres = fichas_por_id(st.session_state.nadadores_df)
        tabla_dir = leer_cuentas_fichas()
        directorio["ficha"] = [
            ", ".join(
                nombre for nombre in (
                    nombres.get(clave) for clave in ids_vinculados(row.get("id_usuario"), row.get("id_nadador"), tabla_dir)
                ) if nombre
            )
            for _, row in directorio.iterrows()
        ]
    except Exception:
        directorio["ficha"] = ""
    columnas_dir = [c for c in ["id_usuario", "nombre", "email", "rol", "ficha"] if c in directorio.columns]
    st.dataframe(directorio[columnas_dir], hide_index=True, use_container_width=True)


def mostrar_tests():
    """Gestión de Tests de Rendimiento de la Federación."""
    st.header("🏁 Tests de Rendimiento")
    rol = st.session_state.user_role
    if rol not in ['Entrenador', 'Master', 'Directiva']:
        st.warning("Sección no disponible para tu perfil.")
        return
    # El entrenador y el master crean tests y cargan resultados. La directiva solo mira.
    solo_lectura = rol == 'Directiva'
    if solo_lectura:
        st.info("👁️ Modo vista — el master y la entrenadora crean los tests y cargan los resultados.")
    else:
        st.caption(
            "Puedes crear un test y cargar resultados una sola vez. "
            "Los resultados no se editan. Si quedó duplicado, elimina el test completo en Ver Tests."
        )

    _recargar_tabla("tests", "tests_df", ["id", "nombre", "fecha", "grupo", "descripcion"])
    _recargar_tabla("resultados_test", "resultados_test_df", ["id", "id_test", "id_nadador", "resultado", "observaciones"])

    def _resultados_del_test(id_test, res_df):
        if res_df is None or getattr(res_df, "empty", True) or "id_test" not in res_df.columns:
            return pd.DataFrame()
        return res_df[res_df["id_test"].map(_anio_entero) == _anio_entero(id_test)].copy()

    def _vista_resultados_test(res_t):
        if res_t.empty:
            st.caption("Sin resultados registrados para este test.")
            return
        st.markdown("**Resultados:**")
        nombres = fichas_por_id(st.session_state.nadadores_df)
        vista = res_t.copy()
        if "id_nadador" in vista.columns:
            vista["nombre"] = [nombres.get(_anio_entero(valor)) for valor in vista["id_nadador"]]
        cols_r = [c for c in ["nombre", "resultado", "observaciones"] if c in vista.columns]
        st.dataframe(vista[cols_r], use_container_width=True, hide_index=True)

    def _eliminar_test(id_test, nombre_test):
        sb = init_connection()
        if not sb:
            st.error("Sin conexión a la base. No se eliminó el test.")
            return
        try:
            tid = int(id_test)
            sb.table("resultados_test").delete().eq("id_test", tid).execute()
            sb.table("tests").delete().eq("id", tid).execute()
            _recargar_tabla("tests", "tests_df", ["id", "nombre", "fecha", "grupo", "descripcion"])
            _recargar_tabla(
                "resultados_test",
                "resultados_test_df",
                ["id", "id_test", "id_nadador", "resultado", "observaciones"],
            )
            st.session_state.pop(f"confirmar_borrar_test_{tid}", None)
            st.success(f"Se eliminó el test «{nombre_test}» y sus resultados.")
            st.rerun()
        except Exception as e:
            st.error(f"No se pudo eliminar el test. Detalle: {e}")

    tv1, tv2, tv3 = st.tabs(["Ver Tests", "Crear Test", "Registrar Resultados"])

    # ── PESTAÑA 1: Ver Historial ──────────────────────────────────────────────
    with tv1:
        tst_df = st.session_state.get('tests_df', pd.DataFrame())
        res_df = st.session_state.get('resultados_test_df', pd.DataFrame())
        if tst_df.empty:
            st.info("No hay tests registrados aún. Usa la pestaña 'Crear Test'.")
        else:
            grupos_t = ['Todos'] + sorted(tst_df['grupo'].dropna().unique().tolist()) if 'grupo' in tst_df.columns else ['Todos']
            filtro_t = st.selectbox("Filtrar por grupo:", grupos_t, key="tst_filtro")
            df_show = tst_df if filtro_t == 'Todos' else tst_df[tst_df['grupo'] == filtro_t]
            for _, test in df_show.iterrows():
                nombre_test = _texto_limpio(test.get("nombre")) or "Test"
                t_id = _anio_entero(test.get("id"))
                with st.expander(f"📌 {nombre_test} — {test.get('fecha','')} | Grupo: {test.get('grupo','')}"):
                    if test.get('descripcion'):
                        st.write(f"**Descripción:** {test['descripcion']}")
                    res_t = _resultados_del_test(t_id, res_df)
                    _vista_resultados_test(res_t)
                    if not solo_lectura and t_id is not None:
                        st.markdown("---")
                        clave_confirm = f"confirmar_borrar_test_{t_id}"
                        if not st.session_state.get(clave_confirm):
                            if st.button(
                                "Eliminar este test",
                                key=f"borrar_test_{t_id}",
                                type="secondary",
                            ):
                                st.session_state[clave_confirm] = True
                                st.rerun()
                        else:
                            st.warning(
                                f"Se va a borrar «{nombre_test}» y todos sus resultados. "
                                "Los resultados no se pueden editar; si estaba duplicado, elimínalo y crea uno nuevo."
                            )
                            col_si, col_no = st.columns(2)
                            with col_si:
                                if st.button("Sí, eliminar", key=f"borrar_test_si_{t_id}", type="primary"):
                                    _eliminar_test(t_id, nombre_test)
                            with col_no:
                                if st.button("Cancelar", key=f"borrar_test_no_{t_id}"):
                                    st.session_state[clave_confirm] = False
                                    st.rerun()

    # ── PESTAÑA 2: Crear Test ─────────────────────────────────────────────────
    with tv2:
        if solo_lectura:
            st.info("👁️ Solo lectura — no puedes crear tests.")
        else:
            with st.form("form_crear_test"):
                ct1, ct2 = st.columns(2)
                with ct1:
                    nombre_t = st.text_input("Nombre del Test", placeholder="Ej: 10×400m Libre")
                    fecha_t  = st.date_input("Fecha", datetime.today(), key="fecha_test")
                with ct2:
                    grupo_t  = st.selectbox("Grupo", ["Todos"] + lista_grupos())
                    desc_t   = st.text_area("Descripción", placeholder="Ej: 10 rep. de 400m libre con 30s descanso")
                if st.form_submit_button("✅ Crear Test", type="primary"):
                    if nombre_t.strip():
                        rec_t = {
                            "nombre": nombre_t.strip(),
                            "fecha": fecha_t.strftime('%Y-%m-%d'),
                            "grupo": grupo_t,
                            "descripcion": desc_t,
                        }
                        sb = init_connection()
                        if sb:
                            try:
                                sb.table("tests").insert(rec_t).execute()
                                _recargar_tabla("tests", "tests_df", ["id", "nombre", "fecha", "grupo", "descripcion"])
                                st.success(f"✅ Test '{nombre_t.strip()}' creado. Ya aparece en Ver Tests y en Registrar Resultados.")
                                st.rerun()
                            except Exception as e:
                                st.error(f"No se pudo crear el test. Detalle: {e}")
                        else:
                            st.success("Modo local: Test creado (simulado).")
                    else:
                        st.error("El nombre del test es obligatorio.")

    # ── PESTAÑA 3: Registrar Resultados ───────────────────────────────────────
    with tv3:
        if solo_lectura:
            st.info("👁️ Solo lectura.")
        else:
            tst_df2 = st.session_state.get('tests_df', pd.DataFrame())
            res_df2 = st.session_state.get('resultados_test_df', pd.DataFrame())
            if tst_df2.empty:
                st.warning("Primero crea un test en la pestaña Crear Test.")
            else:
                opciones_t = tst_df2.apply(lambda r: f"{r.get('nombre','')} ({r.get('fecha','')})", axis=1).tolist()
                idx_t = st.selectbox("Selecciona el Test:", range(len(opciones_t)), format_func=lambda i: opciones_t[i], key="tst_registrar_sel")
                test_row = tst_df2.iloc[idx_t]
                test_id  = test_row.get('id')
                grupo_ts = test_row.get('grupo', 'Todos')
                ya_cargados = _resultados_del_test(test_id, res_df2)

                st.write(f"**Test:** {test_row.get('nombre', '')}")
                if not ya_cargados.empty:
                    st.info(
                        "Este test ya tiene resultados. No se pueden editar. "
                        "Si está duplicado o hay un error, elimínalo en Ver Tests y crea uno nuevo."
                    )
                    _vista_resultados_test(ya_cargados)
                else:
                    nad_df2 = filtrar_nadadores_activos(st.session_state.nadadores_df)
                    nads_filtrados = nad_df2 if grupo_ts == 'Todos' else nad_df2[nad_df2['grupo'] == grupo_ts]

                    if nads_filtrados.empty:
                        st.warning("No hay nadadores en este grupo.")
                    else:
                        res_input = pd.DataFrame({
                            'id_nadador':   nads_filtrados['id_nadador'].values,
                            'nombre':       nads_filtrados['nombre'].values,
                            'resultado':    '',
                            'observaciones': ''
                        })
                        edited_r = st.data_editor(
                            res_input,
                            column_config={
                                "id_nadador": None,
                                "nombre": st.column_config.TextColumn("Nadador", disabled=True),
                                "resultado": st.column_config.TextColumn("Resultado"),
                                "observaciones": st.column_config.TextColumn("Observaciones")
                            },
                            use_container_width=True, hide_index=True, num_rows="fixed",
                            key=f"editor_resultados_test_{_anio_entero(test_id)}",
                        )
                        if st.button("💾 Guardar Resultados del Test", type="primary"):
                            validos = edited_r[edited_r['resultado'].astype(str).str.strip() != '']
                            if validos.empty:
                                st.warning("No hay resultados para guardar.")
                            else:
                                recs_r = [{"id_test": int(test_id), "id_nadador": int(r['id_nadador']),
                                           "resultado": r['resultado'], "observaciones": r.get('observaciones','')
                                          } for _, r in validos.iterrows()]
                                sb2 = init_connection()
                                if sb2:
                                    try:
                                        sb2.table("resultados_test").insert(recs_r).execute()
                                        _recargar_tabla(
                                            "resultados_test",
                                            "resultados_test_df",
                                            ["id", "id_test", "id_nadador", "resultado", "observaciones"],
                                        )
                                        st.success(f"✅ {len(recs_r)} resultados guardados.")
                                        st.rerun()
                                    except Exception as e:
                                        st.error(f"No se pudieron guardar los resultados. Detalle: {e}")
                                else:
                                    st.success("Modo local: Resultados guardados (simulado).")


# --- Lógica Principal de la Aplicación ---

# Inicializar st.session_state
if 'logged_in' not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.user_role = None
    st.session_state.user_name = None
    st.session_state.user_info = None
    # Cargar datos una sola vez (desde BD si existe, si no locales)
    (
        nadadores_df, tiempos_df, usuarios_df, marcas_df,
        incidencias_df, tests_df, resultados_test_df, datos_fisicos_df, tiempos_ent_df,
        grupos_df,
    ) = cargar_datos()
    st.session_state.nadadores_df         = nadadores_df
    st.session_state.tiempos_df           = tiempos_df
    st.session_state.usuarios_df          = usuarios_df
    st.session_state.marcas_df            = marcas_df
    st.session_state.incidencias_df       = incidencias_df
    st.session_state.tests_df             = tests_df
    st.session_state.resultados_test_df   = resultados_test_df
    st.session_state.datos_fisicos_df     = datos_fisicos_df
    st.session_state.tiempos_ent_df       = tiempos_ent_df
    st.session_state.grupos_df            = grupos_df
    token_url = _token_de_url()
    token_cookie = _token_de_cookie()
    usuario_previo = restaurar_usuario(token_url, st.session_state.usuarios_df) if token_url else None
    if usuario_previo is None and token_cookie and token_cookie != token_url:
        usuario_previo = restaurar_usuario(token_cookie, st.session_state.usuarios_df)
    if usuario_previo is None and token_url:
        try:
            del st.query_params["sesion"]
        except Exception:
            pass
    if usuario_previo is not None:
        st.session_state.logged_in = True
        st.session_state.user_role = usuario_previo["rol"]
        st.session_state.user_name = usuario_previo["nombre"]
        st.session_state.user_info = usuario_previo.to_dict()

# --- Pantalla de Login ---
if st.session_state.pop("borrar_cookie", False):
    cerrar_sesion_guardada()

if not st.session_state.logged_in:
    col1, col2 = st.columns([1, 5])
    with col1:
        # Asegúrate de que tu logo se llame 'logo.png' y esté en la misma carpeta
        try:
            st.image("logo.png", width=120)
        except Exception:
            st.warning("No se encontró 'logo.png'")
    
    with col2:
        st.title("Sistema de Progreso de Nadadores")
        st.subheader("Club Acuático Valdivia 🏊‍♂️")

    st.write("---")
    
    st.subheader("🔑 Iniciar Sesión")
    email_login = st.text_input("Correo electrónico", placeholder="ejemplo@club.cl").strip().lower()
    pass_login = st.text_input("Contraseña", type="password")
    
    if st.button("Entrar", type="primary"):
        user_match = st.session_state.usuarios_df[st.session_state.usuarios_df['email'].str.lower() == email_login]
        if not user_match.empty:
            user_info = user_match.iloc[0]
            if user_info['clave'] == pass_login:
                if user_info['validado'] or user_info['rol'] == 'Master':
                    st.session_state.logged_in = True
                    st.session_state.user_role = user_info['rol']
                    st.session_state.user_name = user_info['nombre']
                    st.session_state.user_info = user_info.to_dict()
                    anclar_sesion(user_info["id_usuario"])
                    st.rerun()
                else:
                    st.error("Tu perfil aún no ha sido validado.")
            else:
                st.error("Contraseña incorrecta.")
        else:
            st.error("Correo no encontrado. Solicita tu cuenta al administrador.")

# --- Contenido Principal (si el usuario está logueado) ---
else:
    pendiente_clave = cuenta_debe_cambiar_clave(st.session_state.user_info)
    # --- Menú de Navegación Condicional ---
    opciones_menu = ["📊 Dashboard"]
    if st.session_state.user_role in ['Entrenador', 'Directiva', 'Master']:
        opciones_menu.append("🗓️ Asistencia")
    if st.session_state.user_role in ['Entrenador', 'Directiva', 'Master']:
        opciones_menu.append("👥 Perfiles")
    if st.session_state.user_role in ['Entrenador', 'Master', 'Directiva']:
        opciones_menu.extend(["⏱️ Registrar Tiempos", "⚙️ Configurar Marcas", "🏁 Tests"])
    if st.session_state.user_role == 'Master':
        opciones_menu.append("🛡️ Admin Usuarios")
    
    paginas = {
        "📊 Dashboard": mostrar_dashboard,
        "🗓️ Asistencia": mostrar_asistencia,
        "👥 Perfiles": gestionar_nadadores,
        "⏱️ Registrar Tiempos": registrar_tiempos,
        "⚙️ Configurar Marcas": configurar_marcas,
        "🏁 Tests": mostrar_tests,
        "🛡️ Admin Usuarios": panel_master,
    }
    anclar_sesion(st.session_state.user_info.get("id_usuario"))

    st.sidebar.image("logo.png", use_container_width=True)
    st.sidebar.success(f"{st.session_state.user_name} | {st.session_state.user_role}")
    correo_cuenta = ""
    if isinstance(st.session_state.user_info, dict):
        correo_cuenta = str(st.session_state.user_info.get("email") or "")
    if correo_cuenta:
        st.sidebar.caption(correo_cuenta)

    st.sidebar.markdown("---")
    if not pendiente_clave:
        if st.sidebar.button("Cambiar contraseña", use_container_width=True):
            st.session_state.menu_cambiar_clave = not st.session_state.get("menu_cambiar_clave", False)
        if st.session_state.get("menu_cambiar_clave"):
            with st.sidebar.form("form_clave_menu"):
                clave_menu = st.text_input("Nueva contraseña", type="password")
                clave_menu_2 = st.text_input("Repite la nueva contraseña", type="password")
                if st.form_submit_button("Guardar contraseña", type="primary"):
                    ok_menu, msg_menu = guardar_clave_propia(clave_menu, clave_menu_2)
                    if ok_menu:
                        st.success(msg_menu)
                    else:
                        st.error(msg_menu)
        st.sidebar.markdown("---")
    if st.sidebar.button("Cerrar Sesión", use_container_width=True):
        st.session_state.logged_in = False
        st.session_state.user_role = None
        st.session_state.user_name = None
        st.session_state.user_info = None
        st.session_state.menu_cambiar_clave = False
        st.session_state.borrar_cookie = True
        cerrar_sesion_guardada()
        st.rerun()

    if pendiente_clave:
        st.header("Cambia tu contraseña")
        st.write(
            f"{st.session_state.user_name}, esta cuenta es nueva. "
            "Antes de continuar tienes que reemplazar la contraseña temporal. "
            "La anterior no se muestra."
        )
        with st.form("form_clave_obligatoria"):
            clave_obl = st.text_input("Nueva contraseña", type="password")
            clave_obl_2 = st.text_input("Repite la nueva contraseña", type="password")
            if st.form_submit_button("Guardar y entrar", type="primary"):
                ok_obl, msg_obl = guardar_clave_propia(clave_obl, clave_obl_2)
                if ok_obl:
                    st.rerun()
                else:
                    st.error(msg_obl)
    else:
        solapas = st.tabs(opciones_menu)
        for solapa, nombre in zip(solapas, opciones_menu):
            with solapa:
                paginas[nombre]()
