import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db import transaction

from .auditoria import registrar_log
from .calculadora import (
    CERO,
    COLUMNAS_DJ1948,
    ErrorCalculoTributario,
    calcular_factores_desde_montos,
    suma_factores_8_a_19,
    validar_factores,
)
from .forms import EventoPaso1Form
from .models import (
    AccionLogChoices,
    CalificacionTributaria,
    CargaMasiva,
    Corredor,
    ErrorCarga,
    EstadoCargaChoices,
    EventoCapital,
    FactorCalificacion,
    FuenteIngresoChoices,
    MontoCalificacion,
    OrigenChoices,
    TipoCargaChoices,
)

MAX_BYTES_CSV = 2 * 1024 * 1024
MAX_FILAS_CSV = 2000

ENCABEZADOS_CSV = [
    'tipo_carga',
    'ejercicio',
    'mercado',
    'instrumento',
    'fecha_pago',
    'secuencia',
    'numero_dividendo',
    'valor_historico',
    'descripcion',
    *(f'c{col}' for col in COLUMNAS_DJ1948),
]

FIRMAS_BINARIAS_RECHAZADAS = (
    b'PK\x03\x04',
    b'\xd0\xcf\x11\xe0',
    b'%PDF',
    b'MZ',
    b'\x89PNG',
)


class ErrorEstructuraCsv(ValueError):
    pass


@dataclass
class FilaCsvValida:
    fila: int
    tipo_carga: str
    ejercicio: int
    mercado: str
    instrumento: str
    secuencia: int
    fecha_pago: date
    numero_dividendo: int
    valor_historico: Decimal
    descripcion: str
    montos: dict[int, Decimal] | None
    factores: dict[int, Decimal]
    suma_8_19: Decimal


@dataclass
class ErrorFilaCsv:
    fila: int
    columna: str
    mensaje: str


@dataclass
class ResultadoAnalisisCsv:
    nombre_archivo: str
    sha256: str
    texto_csv: str
    total_filas: int
    validas: list[FilaCsvValida]
    errores: list[ErrorFilaCsv]


def analizar_bytes_csv(
    *,
    nombre_archivo: str,
    contenido_bytes: bytes,
    modo_tipo_carga: str = 'SEGUN_ARCHIVO',
) -> ResultadoAnalisisCsv:
    nombre_limpio = (nombre_archivo or 'carga.csv').strip()
    if not nombre_limpio.lower().endswith('.csv'):
        raise ErrorEstructuraCsv('Formato no permitido: el archivo debe tener extensión .csv.')

    if not contenido_bytes:
        raise ErrorEstructuraCsv('El archivo CSV está vacío.')

    if len(contenido_bytes) > MAX_BYTES_CSV:
        raise ErrorEstructuraCsv('El archivo supera el tamaño máximo permitido de 2 MB.')

    for firma in FIRMAS_BINARIAS_RECHAZADAS:
        if contenido_bytes.startswith(firma):
            raise ErrorEstructuraCsv(
                'Contenido inválido: el archivo corresponde a un documento binario (por ejemplo Excel .xlsx o .xls). '
                'Guárdelo como CSV UTF-8 separado por punto y coma (;).'
            )

    if b'\x00' in contenido_bytes[:8192]:
        raise ErrorEstructuraCsv(
            'Contenido inválido: se detectaron bytes nulos. Suba un archivo CSV de texto plano UTF-8.'
        )

    try:
        texto_csv = contenido_bytes.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ErrorEstructuraCsv(
            'Codificación inválida: guarde el archivo en formato CSV UTF-8 para conservar tildes y ñ.'
        ) from exc

    sha256 = hashlib.sha256(contenido_bytes).hexdigest()

    lector = csv.reader(io.StringIO(texto_csv), delimiter=';')
    try:
        encabezado = next(lector)
    except StopIteration as exc:
        raise ErrorEstructuraCsv('El archivo CSV no contiene fila de encabezados.') from exc

    encabezado_norm = [col.strip() for col in encabezado]
    if encabezado_norm != ENCABEZADOS_CSV:
        raise ErrorEstructuraCsv(
            'Los encabezados del archivo no coinciden con el formato requerido (39 columnas separadas por '
            'punto y coma: tipo_carga;ejercicio;mercado;instrumento;fecha_pago;secuencia;'
            'numero_dividendo;valor_historico;descripcion;c8;...;c37).'
        )

    validas: list[FilaCsvValida] = []
    errores: list[ErrorFilaCsv] = []
    llaves_vistas: dict[tuple[int, str, str, int], int] = {}
    total_filas = 0

    for num_fila, celdas in enumerate(lector, start=2):
        if not celdas or all(c.strip() == '' for c in celdas):
            continue

        total_filas += 1
        if total_filas > MAX_FILAS_CSV:
            raise ErrorEstructuraCsv(
                f'El archivo supera el límite máximo permitido de {MAX_FILAS_CSV} filas por carga.'
            )

        if len(celdas) != len(ENCABEZADOS_CSV):
            errores.append(
                ErrorFilaCsv(
                    fila=num_fila,
                    columna='estructura',
                    mensaje=(
                        f'Fila incompleta o mal formada: se esperaban {len(ENCABEZADOS_CSV)} columnas '
                        f'y se encontraron {len(celdas)}.'
                    ),
                )
            )
            continue

        fila_dict = {ENCABEZADOS_CSV[idx]: celdas[idx].strip() for idx in range(len(ENCABEZADOS_CSV))}
        tipo_carga = fila_dict['tipo_carga'].upper()

        if tipo_carga not in (TipoCargaChoices.MONTOS, TipoCargaChoices.FACTORES):
            errores.append(
                ErrorFilaCsv(
                    fila=num_fila,
                    columna='tipo_carga',
                    mensaje=f'Tipo de carga "{fila_dict["tipo_carga"]}" inválido; use MONTOS o FACTORES.',
                )
            )
            continue

        if modo_tipo_carga == 'SOLO_MONTOS' and tipo_carga != TipoCargaChoices.MONTOS:
            errores.append(
                ErrorFilaCsv(
                    fila=num_fila,
                    columna='tipo_carga',
                    mensaje='Se seleccionó modalidad solo MONTOS, pero la fila indica FACTORES.',
                )
            )
            continue

        if modo_tipo_carga == 'SOLO_FACTORES' and tipo_carga != TipoCargaChoices.FACTORES:
            errores.append(
                ErrorFilaCsv(
                    fila=num_fila,
                    columna='tipo_carga',
                    mensaje='Se seleccionó modalidad solo FACTORES, pero la fila indica MONTOS.',
                )
            )
            continue

        form_ev = EventoPaso1Form(
            {
                'mercado': fila_dict['mercado'].upper(),
                'instrumento': fila_dict['instrumento'],
                'ejercicio': fila_dict['ejercicio'],
                'secuencia': fila_dict['secuencia'],
                'fecha_pago': fila_dict['fecha_pago'],
                'numero_dividendo': fila_dict['numero_dividendo'] if fila_dict['numero_dividendo'] != '' else '0',
                'valor_historico': fila_dict['valor_historico'] if fila_dict['valor_historico'] != '' else '0',
                'descripcion': fila_dict['descripcion'],
                'tipo_ingreso': tipo_carga,
                'factor_actualizacion': '1,00000000',
            }
        )
        if not form_ev.is_valid():
            campo_err, lista_msg = next(iter(form_ev.errors.items()))
            errores.append(
                ErrorFilaCsv(
                    fila=num_fila,
                    columna=campo_err,
                    mensaje=lista_msg[0],
                )
            )
            continue

        d_ev = form_ev.cleaned_data
        llave_evento = (d_ev['ejercicio'], d_ev['mercado'], d_ev['instrumento'], d_ev['secuencia'])

        if llave_evento in llaves_vistas:
            fila_previa = llaves_vistas[llave_evento]
            errores.append(
                ErrorFilaCsv(
                    fila=num_fila,
                    columna='secuencia',
                    mensaje=(
                        f'Evento duplicado dentro del mismo archivo (ya apareció en la fila {fila_previa}): '
                        f'{d_ev["ejercicio"]} / {d_ev["mercado"]} / {d_ev["instrumento"]} / Sec. {d_ev["secuencia"]}.'
                    ),
                )
            )
            continue

        valores_c = {col: fila_dict[f'c{col}'] for col in COLUMNAS_DJ1948}
        try:
            if tipo_carga == TipoCargaChoices.MONTOS:
                for col in COLUMNAS_DJ1948:
                    if valores_c[col] == '':
                        raise ErrorCalculoTributario(f'c{col}: la celda está vacía (use 0 si no aplica).')
                montos_limpios, factores_limpios, _ = calcular_factores_desde_montos(
                    valores_c,
                    validar_suma_estricta=True,
                    ajustar_residuo_redondeo=True,
                )
            else:
                for col in COLUMNAS_DJ1948:
                    if valores_c[col] == '':
                        raise ErrorCalculoTributario(f'c{col}: el factor está vacío (use 0,00000000 si no aplica).')
                montos_limpios = None
                factores_limpios = validar_factores(valores_c)
        except ErrorCalculoTributario as exc:
            msg = str(exc)
            col_detectada = msg.split(':', 1)[0] if msg.startswith('c') and ':' in msg else 'c8..c37'
            errores.append(ErrorFilaCsv(fila=num_fila, columna=col_detectada, mensaje=msg))
            continue

        llaves_vistas[llave_evento] = num_fila
        validas.append(
            FilaCsvValida(
                fila=num_fila,
                tipo_carga=tipo_carga,
                ejercicio=d_ev['ejercicio'],
                mercado=d_ev['mercado'],
                instrumento=d_ev['instrumento'],
                secuencia=d_ev['secuencia'],
                fecha_pago=d_ev['fecha_pago'],
                numero_dividendo=d_ev['numero_dividendo'],
                valor_historico=d_ev['valor_historico'],
                descripcion=d_ev['descripcion'],
                montos=montos_limpios,
                factores=factores_limpios,
                suma_8_19=suma_factores_8_a_19(factores_limpios),
            )
        )

    if total_filas == 0:
        raise ErrorEstructuraCsv('El archivo CSV contiene encabezados pero ninguna fila de datos.')

    return ResultadoAnalisisCsv(
        nombre_archivo=nombre_limpio,
        sha256=sha256,
        texto_csv=texto_csv,
        total_filas=total_filas,
        validas=validas,
        errores=errores,
    )


def registrar_vista_previa_carga(*, usuario, corredor: Corredor, analisis: ResultadoAnalisisCsv) -> CargaMasiva:
    estado_inicial = (
        EstadoCargaChoices.RECHAZADA if len(analisis.validas) == 0 else EstadoCargaChoices.VALIDADA
    )
    with transaction.atomic():
        carga = CargaMasiva.objects.create(
            usuario=usuario,
            corredor=corredor,
            nombre_archivo=analisis.nombre_archivo,
            sha256=analisis.sha256,
            contenido_csv=analisis.texto_csv,
            total_filas=analisis.total_filas,
            filas_validas=len(analisis.validas),
            filas_error=len(analisis.errores),
            estado=estado_inicial,
        )
        if analisis.errores:
            ErrorCarga.objects.bulk_create(
                [
                    ErrorCarga(
                        carga=carga,
                        fila=err.fila,
                        columna=err.columna,
                        mensaje=err.mensaje,
                    )
                    for err in analisis.errores
                ]
            )
        if estado_inicial == EstadoCargaChoices.RECHAZADA:
            registrar_log(
                usuario=usuario,
                accion=AccionLogChoices.CARGA,
                fuente=FuenteIngresoChoices.ARCHIVO,
                corredor_id=corredor.id_corredor,
                detalle=(
                    f'Carga masiva rechazada ({analisis.nombre_archivo}): '
                    f'0 filas válidas y {len(analisis.errores)} con error.'
                ),
                valor_nuevo={
                    'id_carga': carga.id_carga,
                    'archivo': analisis.nombre_archivo,
                    'sha256': analisis.sha256,
                    'total_filas': analisis.total_filas,
                    'filas_validas': 0,
                    'filas_error': len(analisis.errores),
                    'estado': estado_inicial,
                },
            )
    return carga


def confirmar_grabacion_carga(
    *,
    carga: CargaMasiva,
    usuario,
    modo_tipo_carga: str = 'SEGUN_ARCHIVO',
) -> tuple[int, int]:
    corredor = carga.corredor
    modo_seguro = (
        modo_tipo_carga
        if modo_tipo_carga in ('SEGUN_ARCHIVO', 'SOLO_MONTOS', 'SOLO_FACTORES')
        else 'SEGUN_ARCHIVO'
    )
    analisis = analizar_bytes_csv(
        nombre_archivo=carga.nombre_archivo,
        contenido_bytes=carga.contenido_csv.encode('utf-8'),
        modo_tipo_carga=modo_seguro,
    )

    creadas = 0
    actualizadas = 0

    with transaction.atomic():
        for d in analisis.validas:
            evento_obj, creado_ev = EventoCapital.objects.get_or_create(
                ejercicio=d.ejercicio,
                mercado=d.mercado,
                instrumento=d.instrumento,
                secuencia=d.secuencia,
                defaults={
                    'numero_dividendo': d.numero_dividendo,
                    'fecha_pago': d.fecha_pago,
                    'valor_historico': d.valor_historico,
                    'descripcion': d.descripcion,
                },
            )
            if not creado_ev:
                tiene_bolsa = CalificacionTributaria.objects.filter(
                    evento=evento_obj,
                    origen=OrigenChoices.BOLSA,
                    activo=True,
                ).exists()
                if not tiene_bolsa:
                    evento_obj.numero_dividendo = d.numero_dividendo
                    evento_obj.fecha_pago = d.fecha_pago
                    evento_obj.valor_historico = d.valor_historico
                    evento_obj.descripcion = d.descripcion
                    evento_obj.save(
                        update_fields=['numero_dividendo', 'fecha_pago', 'valor_historico', 'descripcion']
                    )

            cal = CalificacionTributaria.objects.filter(
                evento=evento_obj,
                corredor=corredor,
                origen=OrigenChoices.CORREDOR,
                activo=True,
            ).first()

            if cal is None:
                cal = CalificacionTributaria.objects.create(
                    evento=evento_obj,
                    corredor=corredor,
                    creado_por=usuario,
                    origen=OrigenChoices.CORREDOR,
                    fuente_ingreso=FuenteIngresoChoices.ARCHIVO,
                    tipo_ingreso=d.tipo_carga,
                    activo=True,
                )
                creadas += 1
            else:
                cal.creado_por = usuario
                cal.fuente_ingreso = FuenteIngresoChoices.ARCHIVO
                cal.tipo_ingreso = d.tipo_carga
                cal.save(update_fields=['creado_por', 'fuente_ingreso', 'tipo_ingreso', 'fecha_ultima_modificacion'])
                actualizadas += 1

            MontoCalificacion.objects.filter(calificacion=cal).delete()
            if d.montos is not None:
                MontoCalificacion.objects.bulk_create(
                    [
                        MontoCalificacion(
                            calificacion=cal,
                            numero_columna=col,
                            valor=d.montos.get(col, Decimal('0.00')),
                        )
                        for col in COLUMNAS_DJ1948
                    ]
                )

            FactorCalificacion.objects.filter(calificacion=cal).delete()
            FactorCalificacion.objects.bulk_create(
                [
                    FactorCalificacion(
                        calificacion=cal,
                        numero_columna=col,
                        valor=d.factores.get(col, CERO),
                    )
                    for col in COLUMNAS_DJ1948
                ]
            )

        nuevo_estado = (
            EstadoCargaChoices.PARCIAL if carga.filas_error > 0 else EstadoCargaChoices.CONFIRMADA
        )
        carga.estado = nuevo_estado
        carga.save(update_fields=['estado'])

        registrar_log(
            usuario=usuario,
            accion=AccionLogChoices.CARGA,
            fuente=FuenteIngresoChoices.ARCHIVO,
            corredor_id=corredor.id_corredor,
            detalle=(
                f'Carga masiva {nuevo_estado.lower()} ({carga.nombre_archivo}): '
                f'{creadas} creada(s), {actualizadas} actualizada(s), {carga.filas_error} rechazada(s).'
            ),
            valor_anterior=None,
            valor_nuevo={
                'id_carga': carga.id_carga,
                'archivo': carga.nombre_archivo,
                'sha256': carga.sha256,
                'total_filas': carga.total_filas,
                'filas_validas': carga.filas_validas,
                'filas_error': carga.filas_error,
                'creadas': creadas,
                'actualizadas': actualizadas,
                'estado': nuevo_estado,
            },
        )

    return creadas, actualizadas
