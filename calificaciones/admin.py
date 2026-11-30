from django.contrib import admin
from .models import (
    CalificacionTributaria,
    CargaMasiva,
    Corredor,
    ErrorCarga,
    EventoCapital,
    OutboxLog,
    PerfilUsuario,
)

admin.site.register(Corredor)
admin.site.register(PerfilUsuario)
admin.site.register(EventoCapital)
admin.site.register(CalificacionTributaria)
admin.site.register(CargaMasiva)
admin.site.register(ErrorCarga)
admin.site.register(OutboxLog)
