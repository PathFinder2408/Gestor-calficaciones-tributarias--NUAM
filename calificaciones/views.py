from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from .auditoria import registrar_log
from .calculadora import (
    CERO,
    COLUMNAS_BASE_8_19,
    COLUMNAS_DJ1948,
    UNO,
    ErrorCalculoTributario,
    calcular_factores_desde_montos,
    suma_factores_8_a_19,
    validar_factores,
)
from .carga_csv import (
    ErrorEstructuraCsv,
    analizar_bytes_csv,
    confirmar_grabacion_carga,
    registrar_vista_previa_carga,
)
from .forms import EventoPaso1Form, FiltroMantenedorForm, SubirCsvForm
from .models import (
    AccionLogChoices,
    CalificacionTributaria,
    CargaMasiva,
    Corredor,
    EstadoCargaChoices,
    EventoCapital,
    FactorCalificacion,
    FuenteIngresoChoices,
    MontoCalificacion,
    OrigenChoices,
    OutboxLog,
    PerfilUsuario,
    RolChoices,
    TipoCargaChoices,
)
from .seguridad import (
    obtener_calificacion_propia_o_403,
    obtener_calificacion_visible_o_403,
    obtener_perfil,
    rol_requerido,
)

MAX_INTENTOS_LOGIN = 5
MINUTOS_BLOQUEO_LOGIN = 15
FILAS_POR_PAGINA = 25
SESSION_KEY_WIZARD = 'wizard_ingreso_calificacion'


def _session_key_modificar(id_calificacion: int) -> str:
    return f'wizard_modificar_calificacion_{id_calificacion}'


def _formatear_factor_vista(valor: Decimal) -> str:
    if valor == UNO:
        return '1'
    return f'{valor:.8f}'.replace('.', ',')


def _serializar_estado_calificacion(cal: CalificacionTributaria) -> dict:
    cal.refresh_from_db()
    mapa_montos = {m.numero_columna: m.valor for m in cal.montos.all()}
    mapa_factores = {f.numero_columna: f.valor for f in cal.factores.all()}
    suma_8_19 = suma_factores_8_a_19(mapa_factores)
    return {
        'id_calificacion': cal.id_calificacion,
        'evento': {
            'ejercicio': cal.evento.ejercicio,
            'mercado': cal.evento.mercado,
            'instrumento': cal.evento.instrumento,
            'secuencia': cal.evento.secuencia,
            'fecha_pago': date.isoformat(cal.evento.fecha_pago),
            'numero_dividendo': cal.evento.numero_dividendo,
            'valor_historico': f'{cal.evento.valor_historico:.2f}'.replace('.', ','),
        },
        'origen': cal.origen,
        'fuente_ingreso': cal.fuente_ingreso,
        'tipo_ingreso': cal.tipo_ingreso,
        'activo': cal.activo,
        'fecha_ultima_modificacion': cal.fecha_ultima_modificacion.isoformat(),
        'suma_8_19': f'{suma_8_19:.8f}'.replace('.', ','),
        'montos_no_cero': {
            f'c{col}': f'{val:.2f}'.replace('.', ',')
            for col, val in sorted(mapa_montos.items())
            if val > Decimal('0.00')
        },
        'factores_no_cero': {
            f'c{col}': f'{val:.8f}'.replace('.', ',')
            for col, val in sorted(mapa_factores.items())
            if val > CERO
        },
    }


def obtener_queryset_mantenedor(corredor: Corredor):
    eventos_con_propia = CalificacionTributaria.objects.filter(
        activo=True,
        origen=OrigenChoices.CORREDOR,
        corredor=corredor,
    ).values_list('evento_id', flat=True)

    return (
        CalificacionTributaria.objects.select_related('evento', 'corredor')
        .prefetch_related('factores')
        .filter(activo=True)
        .filter(
            Q(origen=OrigenChoices.CORREDOR, corredor=corredor)
            | (Q(origen=OrigenChoices.BOLSA) & ~Q(evento_id__in=eventos_con_propia))
        )
        .order_by('-evento__ejercicio', 'evento__mercado', 'evento__instrumento', 'evento__secuencia')
    )


def _redireccion_por_rol(user):
    perfil = obtener_perfil(user)
    if perfil and perfil.rol == RolChoices.ADMINISTRADOR:
        return redirect('usuarios_roles')
    return redirect('mantenedor')


def raiz_redirect(request):
    if request.user.is_authenticated:
        return _redireccion_por_rol(request.user)
    return redirect('login')


@require_http_methods(['GET', 'POST'])
def login_view(request):
    if request.user.is_authenticated:
        return _redireccion_por_rol(request.user)

    next_raw = request.POST.get('next') or request.GET.get('next') or ''
    next_url = (
        next_raw
        if url_has_allowed_host_and_scheme(
            url=next_raw,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
        else ''
    )

    error_login = None
    username_previo = ''

    if request.method == 'POST':
        username_previo = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        ahora = timezone.now()

        perfil = (
            PerfilUsuario.objects.select_related('user', 'corredor')
            .filter(user__username=username_previo)
            .first()
        )

        if perfil and perfil.bloqueado_hasta:
            if perfil.bloqueado_hasta > ahora:
                segundos_restantes = int((perfil.bloqueado_hasta - ahora).total_seconds())
                minutos_restantes = max(1, (segundos_restantes + 59) // 60)
                registrar_log(
                    usuario=perfil.user,
                    accion=AccionLogChoices.ACCESO_DENEGADO,
                    corredor_id=perfil.corredor_id,
                    detalle='Intento de inicio de sesión rechazado: cuenta bloqueada temporalmente.',
                )
                error_login = (
                    f'La cuenta se encuentra bloqueada temporalmente por seguridad. '
                    f'Intente nuevamente en {minutos_restantes} minuto(s) o solicite desbloqueo al Administrador.'
                )
                return render(
                    request,
                    'calificaciones/login.html',
                    {
                        'error_login': error_login,
                        'username_previo': username_previo,
                        'next_url': next_url,
                        'mostrar_cuentas_demo': settings.DEBUG,
                    },
                )
            perfil.bloqueado_hasta = None
            perfil.intentos_fallidos = 0
            perfil.save(update_fields=['bloqueado_hasta', 'intentos_fallidos'])

        user = authenticate(request, username=username_previo, password=password)
        if user is None:
            if perfil:
                perfil.intentos_fallidos += 1
                if perfil.intentos_fallidos >= MAX_INTENTOS_LOGIN:
                    perfil.bloqueado_hasta = ahora + timedelta(minutes=MINUTOS_BLOQUEO_LOGIN)
                    perfil.save(update_fields=['intentos_fallidos', 'bloqueado_hasta'])
                    registrar_log(
                        usuario=perfil.user,
                        accion=AccionLogChoices.ACCESO_DENEGADO,
                        corredor_id=perfil.corredor_id,
                        detalle=(
                            f'Cuenta bloqueada por {MINUTOS_BLOQUEO_LOGIN} minutos tras '
                            f'{MAX_INTENTOS_LOGIN} intentos fallidos de inicio de sesión.'
                        ),
                    )
                    error_login = (
                        f'Ha alcanzado {MAX_INTENTOS_LOGIN} intentos fallidos consecutivos. '
                        f'Por seguridad, la cuenta fue bloqueada por {MINUTOS_BLOQUEO_LOGIN} minutos.'
                    )
                else:
                    perfil.save(update_fields=['intentos_fallidos'])
                    error_login = 'Credenciales inválidas. Verifique su usuario y contraseña.'
            else:
                error_login = 'Credenciales inválidas. Verifique su usuario y contraseña.'
        else:
            perfil_usuario = obtener_perfil(user)
            if perfil_usuario is None:
                error_login = 'La cuenta no posee un perfil asignado. Contacte al Administrador.'
            else:
                if perfil_usuario.intentos_fallidos > 0 or perfil_usuario.bloqueado_hasta is not None:
                    perfil_usuario.intentos_fallidos = 0
                    perfil_usuario.bloqueado_hasta = None
                    perfil_usuario.save(update_fields=['intentos_fallidos', 'bloqueado_hasta'])

                auth_login(request, user)
                if next_url:
                    return redirect(next_url)
                return _redireccion_por_rol(user)

    return render(
        request,
        'calificaciones/login.html',
        {
            'error_login': error_login,
            'username_previo': username_previo,
            'next_url': next_url,
            'mostrar_cuentas_demo': settings.DEBUG,
        },
    )


@require_POST
def logout_view(request):
    auth_logout(request)
    return redirect('login')


@rol_requerido(RolChoices.CORREDOR)
def mantenedor_view(request):
    corredor = request.user.perfil.corredor
    qs_base = obtener_queryset_mantenedor(corredor)
    ejercicios_sugeridos = list(
        qs_base.values_list('evento__ejercicio', flat=True).distinct().order_by('-evento__ejercicio')
    )

    form_filtros = FiltroMantenedorForm(request.GET)
    if form_filtros.is_valid():
        d = form_filtros.cleaned_data
        qs = qs_base
        if d.get('mercado'):
            qs = qs.filter(evento__mercado=d['mercado'])
        if d.get('origen'):
            qs = qs.filter(origen=d['origen'])
        if d.get('ejercicio') is not None:
            qs = qs.filter(evento__ejercicio=d['ejercicio'])
        if d.get('instrumento'):
            qs = qs.filter(evento__instrumento__icontains=d['instrumento'])
    else:
        qs = qs_base.none()

    paginator = Paginator(qs, FILAS_POR_PAGINA)
    page_obj = paginator.get_page(request.GET.get('page'))

    filas = []
    calificaciones_pagina = []
    for cal in page_obj.object_list:
        calificaciones_pagina.append(cal)
        mapa_factores = {f.numero_columna: f.valor for f in cal.factores.all()}
        celdas = []
        for col in COLUMNAS_DJ1948:
            val = mapa_factores.get(col, CERO)
            celdas.append(
                {
                    'col': col,
                    'texto': _formatear_factor_vista(val),
                    'activo': val > CERO,
                }
            )
        suma_base = suma_factores_8_a_19(mapa_factores)
        filas.append(
            {
                'calificacion': cal,
                'valor_historico_coma': f'{cal.evento.valor_historico:.2f}'.replace('.', ','),
                'suma_8_19_coma': _formatear_factor_vista(suma_base),
                'factores_celdas': celdas,
            }
        )

    params_limpios = {k: v for k, v in request.GET.items() if k != 'page' and v != ''}
    querystring_sin_page = urlencode(params_limpios)

    return render(
        request,
        'calificaciones/mantenedor.html',
        {
            'form_filtros': form_filtros,
            'columnas_dj': COLUMNAS_DJ1948,
            'filas': filas,
            'calificaciones': calificaciones_pagina,
            'page_obj': page_obj,
            'total_resultados': paginator.count,
            'querystring_sin_page': querystring_sin_page,
            'ejercicios_sugeridos': ejercicios_sugeridos,
            'nav_activo': 'mantenedor',
        },
    )


def _existe_duplicado_corredor(
    corredor: Corredor,
    *,
    ejercicio: int,
    mercado: str,
    instrumento: str,
    secuencia: int,
    excluir_id: int | None = None,
) -> bool:
    qs = CalificacionTributaria.objects.filter(
        activo=True,
        origen=OrigenChoices.CORREDOR,
        corredor=corredor,
        evento__ejercicio=ejercicio,
        evento__mercado=mercado,
        evento__instrumento=instrumento,
        evento__secuencia=secuencia,
    )
    if excluir_id is not None:
        qs = qs.exclude(id_calificacion=excluir_id)
    return qs.exists()


@rol_requerido(RolChoices.CORREDOR)
@require_http_methods(['GET', 'POST'])
def ingresar_paso1_view(request):
    if request.GET.get('reiniciar') == '1':
        request.session.pop(SESSION_KEY_WIZARD, None)

    wizard = request.session.get(SESSION_KEY_WIZARD, {})
    corredor = request.user.perfil.corredor

    if request.method == 'POST':
        form = EventoPaso1Form(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            if _existe_duplicado_corredor(
                corredor,
                ejercicio=d['ejercicio'],
                mercado=d['mercado'],
                instrumento=d['instrumento'],
                secuencia=d['secuencia'],
            ):
                form.add_error(
                    None,
                    (
                        f'Ya existe una calificación activa registrada por su corredora para el evento '
                        f'{d["ejercicio"]} / {d["mercado"]} / {d["instrumento"]} / Secuencia {d["secuencia"]}.'
                    ),
                )
            else:
                evento_serializado = {
                    'mercado': d['mercado'],
                    'instrumento': d['instrumento'],
                    'ejercicio': d['ejercicio'],
                    'secuencia': d['secuencia'],
                    'fecha_pago': d['fecha_pago'].isoformat(),
                    'numero_dividendo': d['numero_dividendo'],
                    'valor_historico': f"{d['valor_historico']:.2f}",
                    'descripcion': d['descripcion'],
                    'tipo_ingreso': d['tipo_ingreso'],
                    'es_isfut': bool(d['es_isfut']),
                    'factor_actualizacion': f"{d['factor_actualizacion']:.8f}",
                }
                montos_previos = wizard.get('montos') or {str(c): '0' for c in COLUMNAS_DJ1948}
                factores_previos = wizard.get('factores') or {
                    str(c): '0,00000000' for c in COLUMNAS_DJ1948
                }
                request.session[SESSION_KEY_WIZARD] = {
                    'evento': evento_serializado,
                    'montos': montos_previos,
                    'montos_decimal': wizard.get('montos_decimal') or {},
                    'factores': factores_previos,
                    'denominador_8_19': wizard.get('denominador_8_19'),
                }
                request.session.modified = True

                if d['tipo_ingreso'] == TipoCargaChoices.MONTOS:
                    return redirect('ingresar_paso2')
                return redirect('ingresar_paso3')
    else:
        ev_guardado = wizard.get('evento')
        if ev_guardado:
            form = EventoPaso1Form(
                initial={
                    'mercado': ev_guardado['mercado'],
                    'instrumento': ev_guardado['instrumento'],
                    'ejercicio': ev_guardado['ejercicio'],
                    'secuencia': ev_guardado['secuencia'],
                    'fecha_pago': ev_guardado['fecha_pago'],
                    'numero_dividendo': ev_guardado['numero_dividendo'],
                    'valor_historico': str(ev_guardado['valor_historico']).replace('.', ','),
                    'descripcion': ev_guardado['descripcion'],
                    'tipo_ingreso': ev_guardado['tipo_ingreso'],
                    'es_isfut': ev_guardado['es_isfut'],
                    'factor_actualizacion': str(ev_guardado['factor_actualizacion']).replace('.', ','),
                }
            )
        else:
            form = EventoPaso1Form()

    return render(
        request,
        'calificaciones/ingresar_paso1.html',
        {
            'form': form,
            'modo_edicion': False,
            'calificacion_edicion': None,
            'tiene_borrador': bool(wizard.get('evento')),
            'url_post_paso1': reverse('ingresar_paso1'),
            'url_cancelar_flujo': reverse('cancelar_ingreso'),
            'nav_activo': 'ingresar',
        },
    )


@rol_requerido(RolChoices.CORREDOR)
@require_http_methods(['GET', 'POST'])
def ingresar_paso2_montos_view(request):
    wizard = request.session.get(SESSION_KEY_WIZARD)
    if not wizard or not wizard.get('evento'):
        messages.warning(request, 'Primero complete los datos del evento en el Paso 1.')
        return redirect('ingresar_paso1')

    return _procesar_paso2_montos(
        request,
        session_key=SESSION_KEY_WIZARD,
        modo_edicion=False,
        calificacion_edicion=None,
        url_post_paso2=reverse('ingresar_paso2'),
        url_volver_paso1=f"{reverse('ingresar_paso1')}?volver=1",
        url_siguiente_paso3=reverse('ingresar_paso3'),
        nav_activo='ingresar',
    )


@rol_requerido(RolChoices.CORREDOR)
@require_http_methods(['GET', 'POST'])
def ingresar_paso3_factores_view(request):
    wizard = request.session.get(SESSION_KEY_WIZARD)
    if not wizard or not wizard.get('evento'):
        messages.warning(request, 'Primero complete los datos del evento en el Paso 1.')
        return redirect('ingresar_paso1')

    evento = wizard['evento']
    url_volver = (
        f"{reverse('ingresar_paso2')}?volver=1"
        if evento.get('tipo_ingreso') == TipoCargaChoices.MONTOS
        else f"{reverse('ingresar_paso1')}?volver=1"
    )
    return _procesar_paso3_factores(
        request,
        session_key=SESSION_KEY_WIZARD,
        modo_edicion=False,
        calificacion_edicion=None,
        url_post_paso3=reverse('ingresar_paso3'),
        url_volver_anterior=url_volver,
        nav_activo='ingresar',
    )


def _cargar_wizard_desde_calificacion(cal: CalificacionTributaria) -> dict:
    mapa_montos = {m.numero_columna: m.valor for m in cal.montos.all()}
    mapa_factores = {f.numero_columna: f.valor for f in cal.factores.all()}
    montos_ui = {}
    montos_dec = {}
    for col in COLUMNAS_DJ1948:
        v = mapa_montos.get(col, Decimal('0.00'))
        montos_dec[str(col)] = f'{v:.2f}'
        montos_ui[str(col)] = (
            str(int(v)) if v == v.to_integral_value() else f'{v:.2f}'.replace('.', ',')
        )
    factores_ui = {
        str(col): f'{mapa_factores.get(col, CERO):.8f}'.replace('.', ',')
        for col in COLUMNAS_DJ1948
    }
    denom = sum((mapa_montos.get(c, Decimal('0.00')) for c in COLUMNAS_BASE_8_19), start=Decimal('0.00'))
    return {
        'evento': {
            'mercado': cal.evento.mercado,
            'instrumento': cal.evento.instrumento,
            'ejercicio': cal.evento.ejercicio,
            'secuencia': cal.evento.secuencia,
            'fecha_pago': cal.evento.fecha_pago.isoformat(),
            'numero_dividendo': cal.evento.numero_dividendo,
            'valor_historico': f'{cal.evento.valor_historico:.2f}',
            'descripcion': cal.evento.descripcion,
            'tipo_ingreso': cal.tipo_ingreso,
            'es_isfut': cal.es_isfut,
            'factor_actualizacion': f'{cal.factor_actualizacion:.8f}',
        },
        'montos': montos_ui,
        'montos_decimal': montos_dec,
        'factores': factores_ui,
        'denominador_8_19': f'{denom:.2f}' if denom > Decimal('0.00') else None,
    }


@rol_requerido(RolChoices.CORREDOR)
@require_http_methods(['GET', 'POST'])
def modificar_paso1_view(request, id_calificacion: int):
    cal = obtener_calificacion_propia_o_403(request, id_calificacion)
    skey = _session_key_modificar(cal.id_calificacion)

    if request.method == 'GET' and request.GET.get('volver') != '1':
        request.session[skey] = _cargar_wizard_desde_calificacion(cal)
        request.session.modified = True

    wizard = request.session.get(skey) or _cargar_wizard_desde_calificacion(cal)

    if request.method == 'POST':
        post_data = request.POST.copy()
        post_data['mercado'] = cal.evento.mercado
        post_data['instrumento'] = cal.evento.instrumento
        post_data['ejercicio'] = str(cal.evento.ejercicio)
        post_data['secuencia'] = str(cal.evento.secuencia)

        form = EventoPaso1Form(post_data)
        if form.is_valid():
            d = form.cleaned_data
            wizard['evento'] = {
                'mercado': cal.evento.mercado,
                'instrumento': cal.evento.instrumento,
                'ejercicio': cal.evento.ejercicio,
                'secuencia': cal.evento.secuencia,
                'fecha_pago': d['fecha_pago'].isoformat(),
                'numero_dividendo': d['numero_dividendo'],
                'valor_historico': f"{d['valor_historico']:.2f}",
                'descripcion': d['descripcion'],
                'tipo_ingreso': d['tipo_ingreso'],
                'es_isfut': bool(d['es_isfut']),
                'factor_actualizacion': f"{d['factor_actualizacion']:.8f}",
            }
            request.session[skey] = wizard
            request.session.modified = True

            if d['tipo_ingreso'] == TipoCargaChoices.MONTOS:
                return redirect('modificar_paso2', id_calificacion=cal.id_calificacion)
            return redirect('modificar_paso3', id_calificacion=cal.id_calificacion)
    else:
        ev = wizard['evento']
        form = EventoPaso1Form(
            initial={
                'mercado': ev['mercado'],
                'instrumento': ev['instrumento'],
                'ejercicio': ev['ejercicio'],
                'secuencia': ev['secuencia'],
                'fecha_pago': ev['fecha_pago'],
                'numero_dividendo': ev['numero_dividendo'],
                'valor_historico': str(ev['valor_historico']).replace('.', ','),
                'descripcion': ev['descripcion'],
                'tipo_ingreso': ev['tipo_ingreso'],
                'es_isfut': ev['es_isfut'],
                'factor_actualizacion': str(ev['factor_actualizacion']).replace('.', ','),
            }
        )

    return render(
        request,
        'calificaciones/ingresar_paso1.html',
        {
            'form': form,
            'modo_edicion': True,
            'calificacion_edicion': cal,
            'tiene_borrador': False,
            'url_post_paso1': reverse('modificar_paso1', args=[cal.id_calificacion]),
            'url_cancelar_flujo': reverse('mantenedor'),
            'nav_activo': 'mantenedor',
        },
    )


@rol_requerido(RolChoices.CORREDOR)
@require_http_methods(['GET', 'POST'])
def modificar_paso2_montos_view(request, id_calificacion: int):
    cal = obtener_calificacion_propia_o_403(request, id_calificacion)
    skey = _session_key_modificar(cal.id_calificacion)
    if skey not in request.session:
        request.session[skey] = _cargar_wizard_desde_calificacion(cal)
        request.session.modified = True

    return _procesar_paso2_montos(
        request,
        session_key=skey,
        modo_edicion=True,
        calificacion_edicion=cal,
        url_post_paso2=reverse('modificar_paso2', args=[cal.id_calificacion]),
        url_volver_paso1=f"{reverse('modificar_paso1', args=[cal.id_calificacion])}?volver=1",
        url_siguiente_paso3=reverse('modificar_paso3', args=[cal.id_calificacion]),
        nav_activo='mantenedor',
    )


@rol_requerido(RolChoices.CORREDOR)
@require_http_methods(['GET', 'POST'])
def modificar_paso3_factores_view(request, id_calificacion: int):
    cal = obtener_calificacion_propia_o_403(request, id_calificacion)
    skey = _session_key_modificar(cal.id_calificacion)
    if skey not in request.session:
        request.session[skey] = _cargar_wizard_desde_calificacion(cal)
        request.session.modified = True

    wizard = request.session[skey]
    evento = wizard['evento']
    url_volver = (
        f"{reverse('modificar_paso2', args=[cal.id_calificacion])}?volver=1"
        if evento.get('tipo_ingreso') == TipoCargaChoices.MONTOS
        else f"{reverse('modificar_paso1', args=[cal.id_calificacion])}?volver=1"
    )
    return _procesar_paso3_factores(
        request,
        session_key=skey,
        modo_edicion=True,
        calificacion_edicion=cal,
        url_post_paso3=reverse('modificar_paso3', args=[cal.id_calificacion]),
        url_volver_anterior=url_volver,
        nav_activo='mantenedor',
    )


def _procesar_paso2_montos(
    request,
    *,
    session_key: str,
    modo_edicion: bool,
    calificacion_edicion: CalificacionTributaria | None,
    url_post_paso2: str,
    url_volver_paso1: str,
    url_siguiente_paso3: str,
    nav_activo: str,
):
    wizard = request.session[session_key]
    evento = wizard['evento']
    montos_sesion = wizard.get('montos') or {}
    error_paso2 = None
    valores_form: dict[int, str] = {}

    if request.method == 'POST':
        montos_crudos: dict[int, str] = {}
        for col in COLUMNAS_DJ1948:
            raw = request.POST.get(f'c{col}', '0').strip()
            valores_form[col] = raw if raw != '' else '0'
            montos_crudos[col] = valores_form[col]

        try:
            montos_limpios, factores_calc, denominador = calcular_factores_desde_montos(
                montos_crudos,
                validar_suma_estricta=False,
                ajustar_residuo_redondeo=True,
            )
            wizard['montos'] = {
                str(c): (
                    str(int(montos_limpios[c]))
                    if montos_limpios[c] == montos_limpios[c].to_integral_value()
                    else f'{montos_limpios[c]:.2f}'.replace('.', ',')
                )
                for c in COLUMNAS_DJ1948
            }
            wizard['montos_decimal'] = {str(c): f'{montos_limpios[c]:.2f}' for c in COLUMNAS_DJ1948}
            wizard['factores'] = {
                str(c): f'{factores_calc[c]:.8f}'.replace('.', ',') for c in COLUMNAS_DJ1948
            }
            wizard['denominador_8_19'] = f'{denominador:.2f}'
            request.session[session_key] = wizard
            request.session.modified = True
            return redirect(url_siguiente_paso3)
        except ErrorCalculoTributario as exc:
            error_paso2 = str(exc)
    else:
        for col in COLUMNAS_DJ1948:
            valores_form[col] = str(montos_sesion.get(str(col), '0'))

    campos_base = [{'col': col, 'valor': valores_form[col]} for col in COLUMNAS_BASE_8_19]
    campos_creditos = [{'col': col, 'valor': valores_form[col]} for col in range(20, 38)]

    return render(
        request,
        'calificaciones/ingresar_paso2_montos.html',
        {
            'evento': evento,
            'modo_edicion': modo_edicion,
            'calificacion_edicion': calificacion_edicion,
            'campos_base': campos_base,
            'campos_creditos': campos_creditos,
            'error_paso2': error_paso2,
            'url_post_paso2': url_post_paso2,
            'url_volver_paso1': url_volver_paso1,
            'nav_activo': nav_activo,
        },
    )


def _procesar_paso3_factores(
    request,
    *,
    session_key: str,
    modo_edicion: bool,
    calificacion_edicion: CalificacionTributaria | None,
    url_post_paso3: str,
    url_volver_anterior: str,
    nav_activo: str,
):
    wizard = request.session[session_key]
    evento = wizard['evento']
    corredor = request.user.perfil.corredor
    factores_sesion = wizard.get('factores') or {}
    denominador_str = wizard.get('denominador_8_19')

    error_paso3 = None
    alerta_redondeo = None
    valores_form: dict[int, str] = {}

    if request.method == 'POST':
        factores_crudos: dict[int, str] = {}
        for col in COLUMNAS_DJ1948:
            raw = request.POST.get(f'f{col}', request.POST.get(f'c{col}', '0,00000000')).strip()
            valores_form[col] = raw if raw != '' else '0,00000000'
            factores_crudos[col] = valores_form[col]

        try:
            factores_validados = validar_factores(factores_crudos)
        except ErrorCalculoTributario as exc:
            error_paso3 = str(exc)
            factores_validados = None

        form_ev = EventoPaso1Form(
            {
                'mercado': evento.get('mercado'),
                'instrumento': evento.get('instrumento'),
                'ejercicio': evento.get('ejercicio'),
                'secuencia': evento.get('secuencia'),
                'fecha_pago': evento.get('fecha_pago'),
                'numero_dividendo': evento.get('numero_dividendo'),
                'valor_historico': evento.get('valor_historico'),
                'descripcion': evento.get('descripcion'),
                'tipo_ingreso': evento.get('tipo_ingreso'),
                'es_isfut': evento.get('es_isfut'),
                'factor_actualizacion': evento.get('factor_actualizacion'),
            }
        )
        if factores_validados is not None and not form_ev.is_valid():
            error_paso3 = 'Los datos base del evento son inválidos. Vuelva al Paso 1 y corríjalos.'
            factores_validados = None

        if factores_validados is not None:
            d_ev = form_ev.cleaned_data
            try:
                with transaction.atomic():
                    if modo_edicion and calificacion_edicion is not None:
                        valor_antes = _serializar_estado_calificacion(calificacion_edicion)
                        evento_obj = calificacion_edicion.evento
                        tiene_bolsa = CalificacionTributaria.objects.filter(
                            evento=evento_obj,
                            origen=OrigenChoices.BOLSA,
                            activo=True,
                        ).exists()
                        if not tiene_bolsa:
                            evento_obj.fecha_pago = d_ev['fecha_pago']
                            evento_obj.numero_dividendo = d_ev['numero_dividendo']
                            evento_obj.valor_historico = d_ev['valor_historico']
                            evento_obj.descripcion = d_ev['descripcion']
                            evento_obj.save(
                                update_fields=['fecha_pago', 'numero_dividendo', 'valor_historico', 'descripcion']
                            )

                        cal = calificacion_edicion
                        cal.creado_por = request.user
                        cal.fuente_ingreso = FuenteIngresoChoices.MANUAL
                        cal.tipo_ingreso = d_ev['tipo_ingreso']
                        cal.es_isfut = d_ev['es_isfut']
                        cal.factor_actualizacion = d_ev['factor_actualizacion']
                        cal.save()

                        MontoCalificacion.objects.filter(calificacion=cal).delete()
                        if d_ev['tipo_ingreso'] == TipoCargaChoices.MONTOS:
                            montos_dec = wizard.get('montos_decimal') or {}
                            MontoCalificacion.objects.bulk_create(
                                [
                                    MontoCalificacion(
                                        calificacion=cal,
                                        numero_columna=col,
                                        valor=Decimal(montos_dec.get(str(col), '0.00')),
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
                                    valor=factores_validados[col],
                                )
                                for col in COLUMNAS_DJ1948
                            ]
                        )

                        valor_despues = _serializar_estado_calificacion(cal)
                        registrar_log(
                            usuario=request.user,
                            accion=AccionLogChoices.MODIFICACION,
                            fuente=FuenteIngresoChoices.MANUAL,
                            calificacion_id=cal.id_calificacion,
                            corredor_id=corredor.id_corredor,
                            detalle=(
                                f'Modificación de calificación #{cal.id_calificacion} para evento '
                                f'{evento_obj.ejercicio} / {evento_obj.mercado} / {evento_obj.instrumento} '
                                f'(Sec. {evento_obj.secuencia}).'
                            ),
                            valor_anterior=valor_antes,
                            valor_nuevo=valor_despues,
                        )
                        mensaje_exito = (
                            f'Calificación #{cal.id_calificacion} modificada correctamente '
                            f'({evento_obj.instrumento}, Sec. {evento_obj.secuencia}).'
                        )
                    else:
                        if _existe_duplicado_corredor(
                            corredor,
                            ejercicio=d_ev['ejercicio'],
                            mercado=d_ev['mercado'],
                            instrumento=d_ev['instrumento'],
                            secuencia=d_ev['secuencia'],
                        ):
                            raise ErrorCalculoTributario(
                                f'Ya existe una calificación activa de su corredora para el evento '
                                f'{d_ev["ejercicio"]} / {d_ev["mercado"]} / {d_ev["instrumento"]} / Secuencia {d_ev["secuencia"]}.'
                            )

                        evento_obj, _ = EventoCapital.objects.get_or_create(
                            ejercicio=d_ev['ejercicio'],
                            mercado=d_ev['mercado'],
                            instrumento=d_ev['instrumento'],
                            secuencia=d_ev['secuencia'],
                            defaults={
                                'numero_dividendo': d_ev['numero_dividendo'],
                                'fecha_pago': d_ev['fecha_pago'],
                                'valor_historico': d_ev['valor_historico'],
                                'descripcion': d_ev['descripcion'],
                            },
                        )

                        cal = CalificacionTributaria.objects.create(
                            evento=evento_obj,
                            corredor=corredor,
                            creado_por=request.user,
                            origen=OrigenChoices.CORREDOR,
                            fuente_ingreso=FuenteIngresoChoices.MANUAL,
                            tipo_ingreso=d_ev['tipo_ingreso'],
                            es_isfut=d_ev['es_isfut'],
                            factor_actualizacion=d_ev['factor_actualizacion'],
                            activo=True,
                        )

                        if d_ev['tipo_ingreso'] == TipoCargaChoices.MONTOS:
                            montos_dec = wizard.get('montos_decimal') or {}
                            MontoCalificacion.objects.bulk_create(
                                [
                                    MontoCalificacion(
                                        calificacion=cal,
                                        numero_columna=col,
                                        valor=Decimal(montos_dec.get(str(col), '0.00')),
                                    )
                                    for col in COLUMNAS_DJ1948
                                ]
                            )

                        FactorCalificacion.objects.bulk_create(
                            [
                                FactorCalificacion(
                                    calificacion=cal,
                                    numero_columna=col,
                                    valor=factores_validados[col],
                                )
                                for col in COLUMNAS_DJ1948
                            ]
                        )

                        suma_final = suma_factores_8_a_19(factores_validados)
                        valor_despues = _serializar_estado_calificacion(cal)
                        registrar_log(
                            usuario=request.user,
                            accion=AccionLogChoices.INGRESO,
                            fuente=FuenteIngresoChoices.MANUAL,
                            calificacion_id=cal.id_calificacion,
                            corredor_id=corredor.id_corredor,
                            detalle=(
                                f'Ingreso manual ({d_ev["tipo_ingreso"]}) para evento '
                                f'{evento_obj.ejercicio} / {evento_obj.mercado} / {evento_obj.instrumento} '
                                f'(Sec. {evento_obj.secuencia}).'
                            ),
                            valor_anterior=None,
                            valor_nuevo=valor_despues,
                        )
                        suma_str = _formatear_factor_vista(suma_final)
                        mensaje_exito = (
                            f'Calificación #{cal.id_calificacion} grabada para '
                            f'{evento_obj.instrumento} (Sec. {evento_obj.secuencia}) - '
                            f'Suma factores 8 a 19: {suma_str}'
                        )

                request.session.pop(session_key, None)
                messages.success(request, mensaje_exito)
                return redirect('mantenedor')
            except (ErrorCalculoTributario, IntegrityError) as exc:
                error_paso3 = str(exc)
    else:
        for col in COLUMNAS_DJ1948:
            valores_form[col] = str(factores_sesion.get(str(col), '0,00000000'))

    suma_vista = CERO
    suma_valida_num = True
    for col in COLUMNAS_BASE_8_19:
        try:
            suma_vista += Decimal(valores_form[col].replace(',', '.'))
        except Exception:
            suma_valida_num = False
            break

    suma_vista_coma = _formatear_factor_vista(suma_vista) if suma_valida_num else '-'
    excede_uno = suma_valida_num and suma_vista > UNO
    if excede_uno and not error_paso3:
        alerta_redondeo = (
            f'La suma actual de las columnas 8 a 19 es {suma_vista_coma} (supera 1,00000000). '
            f'Ajuste al menos uno de los factores base antes de grabar.'
        )

    campos_base = [{'col': col, 'valor': valores_form[col]} for col in COLUMNAS_BASE_8_19]
    campos_creditos = [{'col': col, 'valor': valores_form[col]} for col in range(20, 38)]

    return render(
        request,
        'calificaciones/ingresar_paso3_factores.html',
        {
            'evento': evento,
            'modo_edicion': modo_edicion,
            'calificacion_edicion': calificacion_edicion,
            'denominador_coma': str(denominador_str).replace('.', ',') if denominador_str else None,
            'campos_base': campos_base,
            'campos_creditos': campos_creditos,
            'suma_vista_coma': suma_vista_coma,
            'excede_uno': excede_uno,
            'alerta_redondeo': alerta_redondeo,
            'error_paso3': error_paso3,
            'url_post_paso3': url_post_paso3,
            'url_volver_anterior': url_volver_anterior,
            'nav_activo': nav_activo,
        },
    )


@rol_requerido(RolChoices.CORREDOR)
def cancelar_ingreso_view(request):
    request.session.pop(SESSION_KEY_WIZARD, None)
    return redirect('mantenedor')


@rol_requerido(RolChoices.CORREDOR)
@require_POST
def eliminar_calificacion_view(request, id_calificacion: int):
    cal = obtener_calificacion_propia_o_403(request, id_calificacion)
    corredor = request.user.perfil.corredor

    with transaction.atomic():
        valor_antes = _serializar_estado_calificacion(cal)
        cal.activo = False
        cal.save(update_fields=['activo', 'fecha_ultima_modificacion'])
        registrar_log(
            usuario=request.user,
            accion=AccionLogChoices.ELIMINACION,
            fuente=FuenteIngresoChoices.MANUAL,
            calificacion_id=cal.id_calificacion,
            corredor_id=corredor.id_corredor,
            detalle=(
                f'Eliminación de calificación #{cal.id_calificacion} '
                f'({cal.evento.ejercicio} / {cal.evento.mercado} / {cal.evento.instrumento} '
                f'/ Sec. {cal.evento.secuencia}).'
            ),
            valor_anterior=valor_antes,
            valor_nuevo={'id_calificacion': cal.id_calificacion, 'activo': False},
        )

    messages.success(
        request,
        f'Calificación #{cal.id_calificacion} ({cal.evento.instrumento}, Sec. {cal.evento.secuencia}) eliminada.',
    )
    return redirect('mantenedor')


@rol_requerido(RolChoices.CORREDOR)
def detalle_calificacion_view(request, id_calificacion: int):
    calificacion = obtener_calificacion_visible_o_403(request, id_calificacion)
    factores_qs = calificacion.factores.all().order_by('numero_columna')
    factores = [
        {
            'numero_columna': f.numero_columna,
            'valor': f.valor,
            'valor_coma': _formatear_factor_vista(f.valor),
        }
        for f in factores_qs
    ]
    return render(
        request,
        'calificaciones/detalle.html',
        {
            'calificacion': calificacion,
            'factores': factores,
            'nav_activo': 'mantenedor',
        },
    )


@rol_requerido(RolChoices.CORREDOR)
@require_http_methods(['GET', 'POST'])
def carga_masiva_view(request):
    corredor = request.user.perfil.corredor
    error_estructura = None
    vista_previa = None
    carga_actual = None
    modo_tipo_carga = 'SEGUN_ARCHIVO'

    if request.method == 'POST':
        form = SubirCsvForm(request.POST, request.FILES)
        if form.is_valid():
            archivo = form.cleaned_data['archivo_csv']
            modo_tipo_carga = form.cleaned_data['modo_tipo_carga']
            try:
                contenido_bytes = archivo.read()
                analisis = analizar_bytes_csv(
                    nombre_archivo=archivo.name,
                    contenido_bytes=contenido_bytes,
                    modo_tipo_carga=modo_tipo_carga,
                )
                carga_actual = registrar_vista_previa_carga(
                    usuario=request.user,
                    corredor=corredor,
                    analisis=analisis,
                )

                existentes = set(
                    CalificacionTributaria.objects.filter(
                        corredor=corredor,
                        origen=OrigenChoices.CORREDOR,
                        activo=True,
                    ).values_list(
                        'evento__ejercicio',
                        'evento__mercado',
                        'evento__instrumento',
                        'evento__secuencia',
                    )
                )
                filas_preview = []
                for fv in analisis.validas:
                    es_actualizacion = (
                        fv.ejercicio,
                        fv.mercado,
                        fv.instrumento,
                        fv.secuencia,
                    ) in existentes
                    filas_preview.append(
                        {
                            'fila': fv.fila,
                            'tipo_carga': fv.tipo_carga,
                            'ejercicio': fv.ejercicio,
                            'mercado': fv.mercado,
                            'instrumento': fv.instrumento,
                            'secuencia': fv.secuencia,
                            'fecha_pago': fv.fecha_pago,
                            'descripcion': fv.descripcion,
                            'suma_8_19_coma': _formatear_factor_vista(fv.suma_8_19),
                            'accion_esperada': 'Actualizar existente' if es_actualizacion else 'Crear nueva',
                        }
                    )
                vista_previa = {
                    'total_filas': analisis.total_filas,
                    'total_validas': len(analisis.validas),
                    'total_errores': len(analisis.errores),
                    'filas_validas': filas_preview,
                    'errores': analisis.errores,
                    'sha256': analisis.sha256,
                }
            except ErrorEstructuraCsv as exc:
                error_estructura = str(exc)
    else:
        form = SubirCsvForm()

    historial_cargas = CargaMasiva.objects.filter(corredor=corredor).order_by('-fecha_hora')[:15]

    return render(
        request,
        'calificaciones/carga_masiva.html',
        {
            'form': form,
            'error_estructura': error_estructura,
            'vista_previa': vista_previa,
            'carga_actual': carga_actual,
            'modo_tipo_carga': modo_tipo_carga,
            'historial_cargas': historial_cargas,
            'nav_activo': 'carga',
        },
    )


@rol_requerido(RolChoices.CORREDOR)
@require_POST
def confirmar_carga_masiva_view(request, id_carga: int):
    corredor = request.user.perfil.corredor
    carga = get_object_or_404(CargaMasiva, id_carga=id_carga, corredor=corredor)

    if carga.estado != EstadoCargaChoices.VALIDADA or carga.filas_validas <= 0:
        messages.error(request, 'Esta carga masiva ya fue procesada o no contiene filas válidas para grabar.')
        return redirect('carga_masiva')

    modo_tipo_carga = request.POST.get('modo_tipo_carga', 'SEGUN_ARCHIVO')
    creadas, actualizadas = confirmar_grabacion_carga(
        carga=carga,
        usuario=request.user,
        modo_tipo_carga=modo_tipo_carga,
    )
    messages.success(
        request,
        (
            f'Carga #{carga.id_carga} ({carga.nombre_archivo}) completada: '
            f'{creadas} creada(s), {actualizadas} actualizada(s) y '
            f'{carga.filas_error} fila(s) con error descartada(s).'
        ),
    )
    return redirect('mantenedor')


@rol_requerido(RolChoices.CORREDOR)
def descargar_ejemplo_csv_view(request):
    ruta_ejemplo = Path(settings.BASE_DIR) / 'datos_prueba' / 'carga_valida_3_filas.csv'
    contenido = ruta_ejemplo.read_text(encoding='utf-8')
    response = HttpResponse('\ufeff' + contenido, content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="ejemplo_carga_masiva_nuam.csv"'
    return response


@rol_requerido(RolChoices.ADMINISTRADOR)
def usuarios_roles_view(request):
    perfiles = PerfilUsuario.objects.select_related('user', 'corredor').order_by('user__username')
    return render(
        request,
        'calificaciones/usuarios.html',
        {
            'perfiles': perfiles,
            'ahora': timezone.now(),
            'nav_activo': 'usuarios',
        },
    )


@rol_requerido(RolChoices.ADMINISTRADOR)
@require_POST
def desbloquear_usuario_view(request, perfil_id: int):
    perfil_obj = get_object_or_404(PerfilUsuario.objects.select_related('user'), pk=perfil_id)
    perfil_obj.intentos_fallidos = 0
    perfil_obj.bloqueado_hasta = None
    perfil_obj.save(update_fields=['intentos_fallidos', 'bloqueado_hasta'])
    messages.success(
        request,
        f'Se restableció el bloqueo de acceso para el usuario "{perfil_obj.user.username}".',
    )
    return redirect('usuarios_roles')


@rol_requerido(RolChoices.CORREDOR, RolChoices.ADMINISTRADOR)
def auditoria_view(request):
    perfil = request.user.perfil
    es_admin = perfil.rol == RolChoices.ADMINISTRADOR

    if es_admin:
        registros = list(OutboxLog.objects.all()[:200])
        eventos = []
        for ev in registros:
            payload_seguro = dict(ev.payload or {})
            payload_seguro.pop('valor_anterior', None)
            payload_seguro.pop('valor_nuevo', None)
            eventos.append(
                {
                    'evento_uuid': ev.evento_uuid,
                    'creado_en': ev.creado_en,
                    'accion': ev.accion,
                    'fuente': ev.fuente,
                    'payload': payload_seguro,
                }
            )
    else:
        eventos = list(
            OutboxLog.objects.filter(corredor_id_ref=perfil.corredor_id)[:200]
        )

    return render(
        request,
        'calificaciones/auditoria.html',
        {
            'eventos': eventos,
            'es_admin': es_admin,
            'nav_activo': 'auditoria',
        },
    )


def error_403_view(request, exception=None):
    mensaje = str(exception) if exception else None
    return render(
        request,
        '403.html',
        {'exception': mensaje},
        status=403,
    )
