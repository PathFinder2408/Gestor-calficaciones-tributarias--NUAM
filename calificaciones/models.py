from decimal import Decimal
from django.conf import settings
from django.db import models
from django.db.models import Q


class RolChoices(models.TextChoices):
    CORREDOR = 'CORREDOR', 'Corredor'
    ADMINISTRADOR = 'ADMINISTRADOR', 'Administrador'


class MercadoChoices(models.TextChoices):
    ACN = 'ACN', 'ACN · Acciones'
    CFI = 'CFI', 'CFI · Cuotas de Fondos de Inversión'
    FM = 'FM', 'FM · Fondos Mutuos'


class OrigenChoices(models.TextChoices):
    BOLSA = 'BOLSA', 'Bolsa (Oficial)'
    CORREDOR = 'CORREDOR', 'Corredor (Propia)'


class FuenteIngresoChoices(models.TextChoices):
    MANUAL = 'MANUAL', 'Manual'
    ARCHIVO = 'ARCHIVO', 'Archivo CSV'
    SISTEMA = 'SISTEMA', 'Sistema Bolsa'


class TipoCargaChoices(models.TextChoices):
    MONTOS = 'MONTOS', 'Montos DJ 1948'
    FACTORES = 'FACTORES', 'Factores directos'


class EstadoCargaChoices(models.TextChoices):
    VALIDADA = 'VALIDADA', 'Validada'
    CONFIRMADA = 'CONFIRMADA', 'Confirmada'
    PARCIAL = 'PARCIAL', 'Confirmada parcial (solo filas válidas)'
    RECHAZADA = 'RECHAZADA', 'Rechazada'


class AccionLogChoices(models.TextChoices):
    INGRESO = 'INGRESO', 'Ingreso'
    MODIFICACION = 'MODIFICACION', 'Modificación'
    ELIMINACION = 'ELIMINACION', 'Eliminación'
    CARGA = 'CARGA', 'Carga masiva'
    ACCESO_DENEGADO = 'ACCESO_DENEGADO', 'Acceso denegado'


class Corredor(models.Model):
    id_corredor = models.AutoField(primary_key=True)
    razon_social = models.CharField(max_length=150, unique=True)

    class Meta:
        db_table = 'corredor'
        ordering = ['razon_social']

    def __str__(self) -> str:
        return self.razon_social


class PerfilUsuario(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='perfil',
    )
    rol = models.CharField(max_length=20, choices=RolChoices.choices)
    corredor = models.ForeignKey(
        Corredor,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        db_column='corredor_id',
        related_name='usuarios',
    )
    intentos_fallidos = models.PositiveSmallIntegerField(default=0)
    bloqueado_hasta = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'perfil_usuario'
        constraints = [
            models.CheckConstraint(
                condition=Q(rol__in=['CORREDOR', 'ADMINISTRADOR']),
                name='chk_perfil_rol_valido',
            ),
            models.CheckConstraint(
                condition=(
                    Q(rol='ADMINISTRADOR', corredor__isnull=True)
                    | Q(rol='CORREDOR', corredor__isnull=False)
                ),
                name='chk_perfil_rol_corredor',
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} ({self.rol})"


class EventoCapital(models.Model):
    id_evento = models.AutoField(primary_key=True)
    ejercicio = models.SmallIntegerField()
    mercado = models.CharField(max_length=10, choices=MercadoChoices.choices)
    instrumento = models.CharField(max_length=40)
    secuencia = models.IntegerField()
    numero_dividendo = models.IntegerField(default=0)
    fecha_pago = models.DateField()
    valor_historico = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=Decimal('0.00'),
    )
    descripcion = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        db_table = 'evento_capital'
        ordering = ['-ejercicio', 'mercado', 'instrumento', 'secuencia']
        indexes = [
            models.Index(fields=['ejercicio', 'mercado', 'instrumento'], name='idx_evento_filtros'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['ejercicio', 'mercado', 'instrumento', 'secuencia'],
                name='uq_evento_capital',
            ),
            models.CheckConstraint(
                condition=Q(ejercicio__gte=2000, ejercicio__lte=2100),
                name='chk_evento_ejercicio',
            ),
            models.CheckConstraint(
                condition=Q(mercado__in=['ACN', 'CFI', 'FM']),
                name='chk_evento_mercado',
            ),
            models.CheckConstraint(
                condition=Q(secuencia__gt=10000),
                name='chk_evento_secuencia_gt_10000',
            ),
            models.CheckConstraint(
                condition=Q(numero_dividendo__gte=0),
                name='chk_evento_num_dividendo_gte_0',
            ),
            models.CheckConstraint(
                condition=Q(valor_historico__gte=Decimal('0.00')),
                name='chk_evento_valor_hist_gte_0',
            ),
        ]

    def __str__(self) -> str:
        return f"{self.ejercicio} - {self.mercado} - {self.instrumento} (Sec. {self.secuencia})"


class CalificacionTributaria(models.Model):
    id_calificacion = models.AutoField(primary_key=True)
    evento = models.ForeignKey(
        EventoCapital,
        on_delete=models.PROTECT,
        db_column='evento_id',
        related_name='calificaciones',
    )
    corredor = models.ForeignKey(
        Corredor,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        db_column='corredor_id',
        related_name='calificaciones',
    )
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='calificaciones_registradas',
    )
    origen = models.CharField(max_length=15, choices=OrigenChoices.choices)
    fuente_ingreso = models.CharField(max_length=15, choices=FuenteIngresoChoices.choices)
    tipo_ingreso = models.CharField(
        max_length=15,
        choices=TipoCargaChoices.choices,
        default=TipoCargaChoices.MONTOS,
    )
    es_isfut = models.BooleanField(default=False)
    factor_actualizacion = models.DecimalField(
        max_digits=12,
        decimal_places=8,
        default=Decimal('1.00000000'),
    )
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    fecha_ultima_modificacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'calificacion'
        ordering = ['-evento__ejercicio', 'evento__instrumento', 'evento__secuencia']
        indexes = [
            models.Index(fields=['corredor', 'origen', 'activo'], name='idx_calif_corredor_activo'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(origen__in=['BOLSA', 'CORREDOR']),
                name='chk_calificacion_origen',
            ),
            models.CheckConstraint(
                condition=Q(fuente_ingreso__in=['MANUAL', 'ARCHIVO', 'SISTEMA']),
                name='chk_calificacion_fuente',
            ),
            models.CheckConstraint(
                condition=Q(tipo_ingreso__in=['MONTOS', 'FACTORES']),
                name='chk_calificacion_tipo_ingreso',
            ),
            models.CheckConstraint(
                condition=Q(factor_actualizacion__gte=Decimal('0.00000000')),
                name='chk_calificacion_factor_act',
            ),
            models.CheckConstraint(
                condition=(
                    Q(origen='BOLSA', corredor__isnull=True)
                    | Q(origen='CORREDOR', corredor__isnull=False)
                ),
                name='chk_calificacion_origen_corredor',
            ),
            models.UniqueConstraint(
                fields=['evento'],
                condition=Q(origen='BOLSA', activo=True),
                name='uq_calificacion_bolsa_activa',
            ),
            models.UniqueConstraint(
                fields=['corredor', 'evento'],
                condition=Q(origen='CORREDOR', activo=True),
                name='uq_calificacion_corredor_activa',
            ),
        ]

    def __str__(self) -> str:
        return f"Calificación #{self.id_calificacion} ({self.origen}) · {self.evento}"


class MontoCalificacion(models.Model):
    calificacion = models.ForeignKey(
        CalificacionTributaria,
        on_delete=models.CASCADE,
        db_column='id_calificacion',
        related_name='montos',
    )
    numero_columna = models.SmallIntegerField()
    valor = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        db_table = 'monto_calificacion'
        ordering = ['numero_columna']
        constraints = [
            models.UniqueConstraint(
                fields=['calificacion', 'numero_columna'],
                name='uq_monto_calificacion_col',
            ),
            models.CheckConstraint(
                condition=Q(numero_columna__gte=8, numero_columna__lte=37),
                name='chk_monto_columna_8_37',
            ),
            models.CheckConstraint(
                condition=Q(valor__gte=Decimal('0.00')),
                name='chk_monto_valor_no_negativo',
            ),
        ]


class FactorCalificacion(models.Model):
    calificacion = models.ForeignKey(
        CalificacionTributaria,
        on_delete=models.CASCADE,
        db_column='id_calificacion',
        related_name='factores',
    )
    numero_columna = models.SmallIntegerField()
    valor = models.DecimalField(max_digits=12, decimal_places=8)

    class Meta:
        db_table = 'factor_calificacion'
        ordering = ['numero_columna']
        constraints = [
            models.UniqueConstraint(
                fields=['calificacion', 'numero_columna'],
                name='uq_factor_calificacion_col',
            ),
            models.CheckConstraint(
                condition=Q(numero_columna__gte=8, numero_columna__lte=37),
                name='chk_factor_columna_8_37',
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        numero_columna__gte=8,
                        numero_columna__lte=19,
                        valor__gte=Decimal('0.00000000'),
                        valor__lte=Decimal('1.00000000'),
                    )
                    | Q(
                        numero_columna__gte=20,
                        numero_columna__lte=37,
                        valor__gte=Decimal('0.00000000'),
                    )
                ),
                name='chk_factor_rango_valido',
            ),
        ]


class CargaMasiva(models.Model):
    id_carga = models.AutoField(primary_key=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='cargas_masivas',
    )
    corredor = models.ForeignKey(
        Corredor,
        on_delete=models.PROTECT,
        related_name='cargas_masivas',
    )
    nombre_archivo = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    contenido_csv = models.TextField(blank=True, default='')
    fecha_hora = models.DateTimeField(auto_now_add=True)
    total_filas = models.IntegerField()
    filas_validas = models.IntegerField()
    filas_error = models.IntegerField(default=0)
    estado = models.CharField(max_length=15, choices=EstadoCargaChoices.choices)

    class Meta:
        db_table = 'carga_masiva'
        ordering = ['-fecha_hora']
        constraints = [
            models.CheckConstraint(
                condition=Q(estado__in=['VALIDADA', 'CONFIRMADA', 'PARCIAL', 'RECHAZADA']),
                name='chk_carga_estado',
            ),
            models.CheckConstraint(
                condition=Q(total_filas__gte=0, filas_validas__gte=0, filas_error__gte=0),
                name='chk_carga_contadores_positivos',
            ),
        ]


class ErrorCarga(models.Model):
    id_error = models.AutoField(primary_key=True)
    carga = models.ForeignKey(
        CargaMasiva,
        on_delete=models.CASCADE,
        db_column='carga_id',
        related_name='errores',
    )
    fila = models.IntegerField()
    columna = models.CharField(max_length=60, default='general')
    mensaje = models.TextField()

    class Meta:
        db_table = 'error_carga'
        ordering = ['fila', 'id_error']
        constraints = [
            models.CheckConstraint(condition=Q(fila__gte=1), name='chk_error_fila_positiva'),
        ]


class OutboxLog(models.Model):
    id = models.BigAutoField(primary_key=True)
    evento_uuid = models.CharField(max_length=64, unique=True)
    calificacion_id_ref = models.IntegerField(null=True, blank=True)
    usuario_id_ref = models.IntegerField()
    corredor_id_ref = models.IntegerField(null=True, blank=True)
    accion = models.CharField(max_length=25, choices=AccionLogChoices.choices)
    fuente = models.CharField(max_length=15, choices=FuenteIngresoChoices.choices)
    payload = models.JSONField()
    creado_en = models.DateTimeField(auto_now_add=True)
    enviado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'outbox_log'
        ordering = ['-creado_en']
        indexes = [
            models.Index(fields=['corredor_id_ref', '-creado_en'], name='idx_outbox_corredor_fecha'),
            models.Index(fields=['enviado_en', 'creado_en'], name='idx_outbox_pendientes'),
        ]
