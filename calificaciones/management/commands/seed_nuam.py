from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from calificaciones.calculadora import COLUMNAS_DJ1948, calcular_factores_desde_montos
from calificaciones.models import (
    CalificacionTributaria,
    Corredor,
    EventoCapital,
    FactorCalificacion,
    FuenteIngresoChoices,
    MercadoChoices,
    MontoCalificacion,
    OrigenChoices,
    PerfilUsuario,
    RolChoices,
    TipoCargaChoices,
)


class Command(BaseCommand):
    help = 'Carga corredoras, usuarios por rol y calificaciones iniciales de prueba.'

    @transaction.atomic
    def handle(self, *args, **options):
        User = get_user_model()

        c1, _ = Corredor.objects.get_or_create(razon_social='Corredora Andina S.A.')
        c2, _ = Corredor.objects.get_or_create(razon_social='Corredora Pacífico Ltda.')

        usuarios_demo = [
            ('corredor1', 'Marco', 'Contreras', 'marco.contreras11@inacapmail.cl', '#NuamCorredor1!', RolChoices.CORREDOR, c1),
            ('corredor2', 'Francisco', 'Santander', 'francisco.santander16@inacapmail.cl', '#NuamCorredor2!', RolChoices.CORREDOR, c2),
            ('admin_nuam', 'Administrador', 'TI nuam', 'soporte.ti@nuam-demo.cl', '#NuamAdmin2026!', RolChoices.ADMINISTRADOR, None),
        ]

        users_map = {}
        for uname, fname, lname, email, pwd, rol, corr in usuarios_demo:
            u, created = User.objects.get_or_create(
                username=uname,
                defaults={'first_name': fname, 'last_name': lname, 'email': email},
            )
            if created or not u.check_password(pwd):
                u.set_password(pwd)
                u.first_name = fname
                u.last_name = lname
                u.email = email
                u.save()
            PerfilUsuario.objects.update_or_create(
                user=u,
                defaults={'rol': rol, 'corredor': corr, 'intentos_fallidos': 0, 'bloqueado_hasta': None},
            )
            users_map[uname] = u

        ev_hdu, _ = EventoCapital.objects.update_or_create(
            ejercicio=2025,
            mercado=MercadoChoices.ACN,
            instrumento='EMPRESA-HDU',
            secuencia=10001,
            defaults={
                'numero_dividendo': 290,
                'fecha_pago': date(2025, 5, 15),
                'valor_historico': Decimal('48.50'),
                'descripcion': 'Dividendo definitivo N°290',
            },
        )

        ev_cfi, _ = EventoCapital.objects.update_or_create(
            ejercicio=2025,
            mercado=MercadoChoices.CFI,
            instrumento='CFI-RENTA-LOCAL',
            secuencia=10008,
            defaults={
                'numero_dividendo': 244,
                'fecha_pago': date(2025, 12, 21),
                'valor_historico': Decimal('827.66'),
                'descripcion': 'Reparto trimestral CFI',
            },
        )

        ev_c2, _ = EventoCapital.objects.update_or_create(
            ejercicio=2025,
            mercado=MercadoChoices.ACN,
            instrumento='MINERA-NORTE',
            secuencia=10002,
            defaults={
                'numero_dividendo': 294,
                'fecha_pago': date(2025, 12, 8),
                'valor_historico': Decimal('435.73'),
                'descripcion': 'Dividendo definitivo N°294',
            },
        )

        cal_bolsa_hdu, _ = CalificacionTributaria.objects.update_or_create(
            evento=ev_hdu,
            origen=OrigenChoices.BOLSA,
            activo=True,
            defaults={
                'corredor': None,
                'fuente_ingreso': FuenteIngresoChoices.SISTEMA,
                'tipo_ingreso': TipoCargaChoices.FACTORES,
            },
        )
        self._guardar_30_factores(cal_bolsa_hdu, {8: Decimal('0.50000000'), 9: Decimal('0.50000000')})

        montos_hdu_raw = {8: 192770580, 9: 64161878, 10: 0, 11: 111812860, 25: 71298705, 30: 15837333}
        montos_hdu, factores_hdu, _ = calcular_factores_desde_montos(montos_hdu_raw)
        cal_c1_hdu, _ = CalificacionTributaria.objects.update_or_create(
            evento=ev_hdu,
            corredor=c1,
            origen=OrigenChoices.CORREDOR,
            activo=True,
            defaults={
                'creado_por': users_map['corredor1'],
                'fuente_ingreso': FuenteIngresoChoices.MANUAL,
                'tipo_ingreso': TipoCargaChoices.MONTOS,
            },
        )
        self._guardar_30_montos(cal_c1_hdu, montos_hdu)
        self._guardar_30_factores(cal_c1_hdu, factores_hdu)

        cal_bolsa_cfi, _ = CalificacionTributaria.objects.update_or_create(
            evento=ev_cfi,
            origen=OrigenChoices.BOLSA,
            activo=True,
            defaults={
                'corredor': None,
                'fuente_ingreso': FuenteIngresoChoices.SISTEMA,
                'tipo_ingreso': TipoCargaChoices.FACTORES,
            },
        )
        self._guardar_30_factores(cal_bolsa_cfi, {12: Decimal('0.32432432'), 14: Decimal('0.40055559'), 16: Decimal('0.27512009')})

        montos_c2, factores_c2, _ = calcular_factores_desde_montos({13: 132731000})
        cal_c2, _ = CalificacionTributaria.objects.update_or_create(
            evento=ev_c2,
            corredor=c2,
            origen=OrigenChoices.CORREDOR,
            activo=True,
            defaults={
                'creado_por': users_map['corredor2'],
                'fuente_ingreso': FuenteIngresoChoices.MANUAL,
                'tipo_ingreso': TipoCargaChoices.MONTOS,
            },
        )
        self._guardar_30_montos(cal_c2, montos_c2)
        self._guardar_30_factores(cal_c2, factores_c2)

        self.stdout.write(self.style.SUCCESS(
            'Datos iniciales cargados: corredor1, corredor2 y admin_nuam.'
        ))

    def _guardar_30_montos(self, calificacion: CalificacionTributaria, montos: dict[int, Decimal]):
        MontoCalificacion.objects.filter(calificacion=calificacion).delete()
        MontoCalificacion.objects.bulk_create([
            MontoCalificacion(calificacion=calificacion, numero_columna=col, valor=montos.get(col, Decimal('0.00')))
            for col in COLUMNAS_DJ1948
        ])

    def _guardar_30_factores(self, calificacion: CalificacionTributaria, factores: dict[int, Decimal]):
        FactorCalificacion.objects.filter(calificacion=calificacion).delete()
        FactorCalificacion.objects.bulk_create([
            FactorCalificacion(calificacion=calificacion, numero_columna=col, valor=factores.get(col, Decimal('0.00000000')))
            for col in COLUMNAS_DJ1948
        ])
