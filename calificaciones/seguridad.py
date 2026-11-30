from functools import wraps
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from .auditoria import registrar_log
from .models import AccionLogChoices, CalificacionTributaria, OrigenChoices, PerfilUsuario


def obtener_perfil(user) -> PerfilUsuario | None:
    if not user or not user.is_authenticated:
        return None
    return getattr(user, 'perfil', None)


def rol_requerido(*roles_permitidos: str):
    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            perfil = obtener_perfil(request.user)
            if perfil is None or perfil.rol not in roles_permitidos:
                registrar_log(
                    usuario=request.user,
                    accion=AccionLogChoices.ACCESO_DENEGADO,
                    detalle=f'Acceso denegado por rol ({getattr(perfil, "rol", "SIN_PERFIL")}) en {request.path}',
                )
                raise PermissionDenied('No tiene permisos para acceder a esta sección.')
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def obtener_calificacion_visible_o_403(request, id_calificacion: int) -> CalificacionTributaria:
    cal = get_object_or_404(
        CalificacionTributaria.objects.select_related('evento', 'corredor'),
        id_calificacion=id_calificacion,
        activo=True,
    )
    perfil = obtener_perfil(request.user)
    corredor_sesion_id = getattr(perfil, 'corredor_id', None)

    if cal.origen == OrigenChoices.CORREDOR and cal.corredor_id != corredor_sesion_id:
        registrar_log(
            usuario=request.user,
            accion=AccionLogChoices.ACCESO_DENEGADO,
            calificacion_id=cal.id_calificacion,
            detalle=(
                f'Intento de acceso bloqueado: corredor {corredor_sesion_id} '
                f'sobre calificación #{cal.id_calificacion} de otra corredora.'
            ),
        )
        raise PermissionDenied('No tiene permiso para acceder a calificaciones de otra corredora.')
    return cal


def obtener_calificacion_propia_o_403(request, id_calificacion: int) -> CalificacionTributaria:
    cal = obtener_calificacion_visible_o_403(request, id_calificacion)
    if cal.origen != OrigenChoices.CORREDOR:
        registrar_log(
            usuario=request.user,
            accion=AccionLogChoices.ACCESO_DENEGADO,
            calificacion_id=cal.id_calificacion,
            detalle=f'Intento de modificar calificación oficial de la Bolsa #{cal.id_calificacion}.',
        )
        raise PermissionDenied('Las calificaciones oficiales de la Bolsa son de solo lectura.')
    return cal
