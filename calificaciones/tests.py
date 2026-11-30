import time
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .auditoria import registrar_log
from .calculadora import (
    ErrorCalculoTributario,
    calcular_factores_desde_montos,
    parsear_factor,
    suma_factores_8_a_19,
    validar_factores,
)
from .forms import EventoPaso1Form
from .models import (
    AccionLogChoices,
    CalificacionTributaria,
    CargaMasiva,
    EstadoCargaChoices,
    EventoCapital,
    FuenteIngresoChoices,
    OrigenChoices,
    OutboxLog,
    PerfilUsuario,
)


class CalculadoraTests(TestCase):

    def test_calculo_factores_ejemplo_hdu(self):
        montos_hdu = {
            8: 192770580,
            9: 64161878,
            10: 0,
            11: 111812860,
            25: 71298705,
            30: 15837333,
        }
        _, factores, denominador = calcular_factores_desde_montos(montos_hdu)
        self.assertEqual(denominador, Decimal('368745318.00'))
        self.assertEqual(factores[8], Decimal('0.52277431'))
        self.assertEqual(factores[9], Decimal('0.17400052'))
        self.assertEqual(factores[11], Decimal('0.30322517'))
        self.assertEqual(factores[25], Decimal('0.19335488'))
        self.assertEqual(factores[30], Decimal('0.04294924'))
        self.assertEqual(suma_factores_8_a_19(factores), Decimal('1.00000000'))

    def test_ajuste_residuo_redondeo_en_montos(self):
        _, factores, _ = calcular_factores_desde_montos(
            {12: 126616000, 14: 148849000, 16: 243806000, 19: 135466000}
        )
        self.assertEqual(suma_factores_8_a_19(factores), Decimal('1.00000000'))

    def test_rechaza_denominador_cero_y_float(self):
        with self.assertRaises(ErrorCalculoTributario):
            calcular_factores_desde_montos({8: 0, 9: 0})
        with self.assertRaises(ErrorCalculoTributario):
            calcular_factores_desde_montos({8: 100.5})


class AutenticacionYPermisosTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        call_command('seed_nuam', verbosity=0)

    def test_ruta_protegida_sin_sesion_redirige_a_login(self):
        resp = self.client.get(reverse('mantenedor'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse('login'), resp['Location'])

    def test_aislamiento_y_prevalencia_entre_corredoras(self):
        resp_login = self.client.post(
            reverse('login'),
            {'username': 'corredor1', 'password': '#NuamCorredor1!'},
        )
        self.assertRedirects(resp_login, reverse('mantenedor'))

        resp_m1 = self.client.get(reverse('mantenedor'))
        self.assertEqual(resp_m1.status_code, 200)
        contenido_m1 = resp_m1.content.decode('utf-8')

        self.assertIn('EMPRESA-HDU', contenido_m1)
        self.assertIn('CFI-RENTA-LOCAL', contenido_m1)
        self.assertNotIn('MINERA-NORTE', contenido_m1)

        calificaciones_ctx = list(resp_m1.context['calificaciones'])
        hdu_visibles = [c for c in calificaciones_ctx if c.evento.instrumento == 'EMPRESA-HDU']
        self.assertEqual(len(hdu_visibles), 1)
        self.assertEqual(hdu_visibles[0].origen, OrigenChoices.CORREDOR)

    def test_acceso_directo_a_otro_corredor_retorna_403_y_audita(self):
        cal_corredor2 = CalificacionTributaria.objects.get(
            evento__instrumento='MINERA-NORTE',
            origen=OrigenChoices.CORREDOR,
        )
        self.client.login(username='corredor1', password='#NuamCorredor1!')

        antes = OutboxLog.objects.filter(accion=AccionLogChoices.ACCESO_DENEGADO).count()
        resp = self.client.get(
            reverse('detalle_calificacion', args=[cal_corredor2.id_calificacion])
        )
        self.assertEqual(resp.status_code, 403)
        self.assertIn('Acceso denegado', resp.content.decode('utf-8'))
        despues = OutboxLog.objects.filter(accion=AccionLogChoices.ACCESO_DENEGADO).count()
        self.assertEqual(despues, antes + 1)

    def test_permisos_administrador_y_visibilidad_log(self):
        perfil_c1 = PerfilUsuario.objects.select_related('user').get(user__username='corredor1')
        registrar_log(
            usuario=perfil_c1.user,
            accion=AccionLogChoices.MODIFICACION,
            corredor_id=perfil_c1.corredor_id,
            detalle='Actualización de factores',
            valor_anterior={'c8': '0,50000000'},
            valor_nuevo={'c8': '0,52277431'},
        )

        resp_login = self.client.post(
            reverse('login'),
            {'username': 'admin_nuam', 'password': '#NuamAdmin2026!'},
        )
        self.assertRedirects(resp_login, reverse('usuarios_roles'))

        resp_mantenedor = self.client.get(reverse('mantenedor'))
        self.assertEqual(resp_mantenedor.status_code, 403)

        resp_aud = self.client.get(reverse('auditoria'))
        self.assertEqual(resp_aud.status_code, 200)
        html_admin = resp_aud.content.decode('utf-8')
        self.assertIn('Actualización de factores', html_admin)
        self.assertNotIn('0,52277431', html_admin)
        self.assertNotIn('0,50000000', html_admin)

        self.client.logout()
        self.client.login(username='corredor1', password='#NuamCorredor1!')
        resp_aud_c1 = self.client.get(reverse('auditoria'))
        html_c1 = resp_aud_c1.content.decode('utf-8')
        self.assertIn('0,52277431', html_c1)

    def test_bloqueo_tras_5_intentos_fallidos_y_desbloqueo(self):
        url_login = reverse('login')
        for _ in range(5):
            self.client.post(url_login, {'username': 'corredor2', 'password': 'ClaveIncorrecta123'})

        perfil_c2 = PerfilUsuario.objects.get(user__username='corredor2')
        self.assertEqual(perfil_c2.intentos_fallidos, 5)
        self.assertIsNotNone(perfil_c2.bloqueado_hasta)
        self.assertGreater(perfil_c2.bloqueado_hasta, timezone.now())

        resp_sexto = self.client.post(
            url_login,
            {'username': 'corredor2', 'password': '#NuamCorredor2!'},
        )
        self.assertEqual(resp_sexto.status_code, 200)
        self.assertIn('bloqueada temporalmente', resp_sexto.content.decode('utf-8'))
        self.assertFalse(resp_sexto.wsgi_request.user.is_authenticated)

        self.client.login(username='admin_nuam', password='#NuamAdmin2026!')
        resp_unlock = self.client.post(reverse('desbloquear_usuario', args=[perfil_c2.id]))
        self.assertRedirects(resp_unlock, reverse('usuarios_roles'))
        self.client.logout()

        resp_ok = self.client.post(
            url_login,
            {'username': 'corredor2', 'password': '#NuamCorredor2!'},
        )
        self.assertRedirects(resp_ok, reverse('mantenedor'))

    def test_redireccion_externa_en_login_es_ignorada(self):
        resp = self.client.post(
            reverse('login'),
            {
                'username': 'corredor1',
                'password': '#NuamCorredor1!',
                'next': 'https://ejemplo-externo.org/login',
            },
        )
        self.assertRedirects(resp, reverse('mantenedor'))


class MantenedorEIngresoTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        call_command('seed_nuam', verbosity=0)

    def test_ingreso_manual_tres_pasos_y_visualizacion_en_grilla(self):
        self.client.login(username='corredor1', password='#NuamCorredor1!')

        r1 = self.client.post(
            reverse('ingresar_paso1'),
            {
                'mercado': 'ACN',
                'instrumento': 'CAP-ACERO',
                'ejercicio': 2025,
                'secuencia': 10999,
                'fecha_pago': '2025-05-15',
                'numero_dividendo': 290,
                'valor_historico': '48,50',
                'descripcion': 'Dividendo anual',
                'tipo_ingreso': 'MONTOS',
                'factor_actualizacion': '1,00000000',
            },
        )
        self.assertRedirects(r1, reverse('ingresar_paso2'))

        datos_montos = {f'c{col}': '0' for col in range(8, 38)}
        datos_montos.update(
            {
                'c8': '192770580',
                'c9': '64161878',
                'c10': '0',
                'c11': '111812860',
                'c25': '71298705',
                'c30': '15837333',
            }
        )
        r2 = self.client.post(reverse('ingresar_paso2'), datos_montos)
        self.assertRedirects(r2, reverse('ingresar_paso3'))

        r3_get = self.client.get(reverse('ingresar_paso3'))
        html_p3 = r3_get.content.decode('utf-8')
        self.assertIn('0,52277431', html_p3)
        self.assertIn('0,17400052', html_p3)
        self.assertIn('0,30322517', html_p3)
        self.assertIn('0,19335488', html_p3)
        self.assertIn('0,04294924', html_p3)

        datos_factores = {f'f{col}': '0,00000000' for col in range(8, 38)}
        datos_factores.update(
            {
                'f8': '0,52277431',
                'f9': '0,17400052',
                'f11': '0,30322517',
                'f25': '0,19335488',
                'f30': '0,04294924',
            }
        )
        r3_post = self.client.post(reverse('ingresar_paso3'), datos_factores)
        self.assertRedirects(r3_post, reverse('mantenedor'))

        r_grilla = self.client.get(reverse('mantenedor'), {'instrumento': 'CAP-ACERO'})
        html_grilla = r_grilla.content.decode('utf-8')
        self.assertIn('CAP-ACERO', html_grilla)
        self.assertIn('0,52277431', html_grilla)
        self.assertIn('0,19335488', html_grilla)
        self.assertTrue(
            OutboxLog.objects.filter(
                accion=AccionLogChoices.INGRESO,
                payload__detalle__icontains='CAP-ACERO',
            ).exists()
        )

    def test_suma_factores_mayor_a_1_es_rechazada(self):
        self.client.login(username='corredor1', password='#NuamCorredor1!')

        r1 = self.client.post(
            reverse('ingresar_paso1'),
            {
                'mercado': 'ACN',
                'instrumento': 'PRUEBA-SUMA',
                'ejercicio': 2025,
                'secuencia': 10888,
                'fecha_pago': '2025-06-10',
                'numero_dividendo': 1,
                'valor_historico': '100,00',
                'tipo_ingreso': 'FACTORES',
                'factor_actualizacion': '1,00000000',
            },
        )
        self.assertRedirects(r1, reverse('ingresar_paso3'))

        datos_factores = {f'f{col}': '0,00000000' for col in range(8, 38)}
        datos_factores['f8'] = '0,60000000'
        datos_factores['f9'] = '0,50000000'

        antes = CalificacionTributaria.objects.count()
        r3 = self.client.post(reverse('ingresar_paso3'), datos_factores)
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(CalificacionTributaria.objects.count(), antes)
        self.assertIn('1,10000000', r3.content.decode('utf-8'))

    def test_secuencia_menor_o_igual_a_10000_es_rechazada(self):
        self.client.login(username='corredor1', password='#NuamCorredor1!')
        resp = self.client.post(
            reverse('ingresar_paso1'),
            {
                'mercado': 'ACN',
                'instrumento': 'SEC-BAJA',
                'ejercicio': 2025,
                'secuencia': 9999,
                'fecha_pago': '2025-06-10',
                'tipo_ingreso': 'MONTOS',
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn('secuencia', resp.context['form'].errors)
        self.assertIn('10.000', resp.content.decode('utf-8'))

    def test_evento_duplicado_mismo_corredor_es_rechazado(self):
        self.client.login(username='corredor1', password='#NuamCorredor1!')
        antes = CalificacionTributaria.objects.count()

        resp = self.client.post(
            reverse('ingresar_paso1'),
            {
                'mercado': 'ACN',
                'instrumento': 'EMPRESA-HDU',
                'ejercicio': 2025,
                'secuencia': 10001,
                'fecha_pago': '2025-05-15',
                'tipo_ingreso': 'MONTOS',
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(CalificacionTributaria.objects.count(), antes)
        self.assertIn('Ya existe una calificación activa', resp.content.decode('utf-8'))

    def test_aislamiento_en_busqueda_entre_corredoras(self):
        self.client.login(username='corredor1', password='#NuamCorredor1!')
        self.client.post(
            reverse('ingresar_paso1'),
            {
                'mercado': 'FM',
                'instrumento': 'FM-ANDINO-PRIV',
                'ejercicio': 2025,
                'secuencia': 10777,
                'fecha_pago': '2025-07-01',
                'tipo_ingreso': 'FACTORES',
            },
        )
        datos_factores = {f'f{col}': '0,00000000' for col in range(8, 38)}
        datos_factores['f8'] = '1,00000000'
        self.client.post(reverse('ingresar_paso3'), datos_factores)
        self.client.logout()

        self.client.login(username='corredor2', password='#NuamCorredor2!')
        resp_c2 = self.client.get(reverse('mantenedor'), {'instrumento': 'FM-ANDINO-PRIV'})
        self.assertEqual(resp_c2.status_code, 200)
        html_c2 = resp_c2.content.decode('utf-8')
        self.assertNotIn('<strong>FM-ANDINO-PRIV</strong>', html_c2)
        self.assertIn('No se encontraron registros para los filtros seleccionados', html_c2)

    def test_filtros_mantenedor_y_parametros_invalidos(self):
        self.client.login(username='corredor1', password='#NuamCorredor1!')

        r_cfi = self.client.get(reverse('mantenedor'), {'mercado': 'CFI'})
        self.assertEqual(r_cfi.status_code, 200)
        self.assertIn('<strong>CFI-RENTA-LOCAL</strong>', r_cfi.content.decode('utf-8'))
        self.assertNotIn('<strong>EMPRESA-HDU</strong>', r_cfi.content.decode('utf-8'))

        r_vacio = self.client.get(reverse('mantenedor'), {'ejercicio': '2099'})
        self.assertEqual(r_vacio.status_code, 200)
        self.assertIn('No se encontraron registros para los filtros seleccionados', r_vacio.content.decode('utf-8'))

        r_invalido = self.client.get(reverse('mantenedor'), {'mercado': 'BONOS'})
        self.assertEqual(r_invalido.status_code, 200)
        self.assertIn('No se encontraron registros para los filtros seleccionados', r_invalido.content.decode('utf-8'))


class EdicionYCargaMasivaTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        call_command('seed_nuam', verbosity=0)

    def test_modificar_propia_recalcula_y_guarda_antes_despues_en_log(self):
        cal_c1 = CalificacionTributaria.objects.get(
            evento__instrumento='EMPRESA-HDU',
            origen=OrigenChoices.CORREDOR,
        )
        hora_previa = cal_c1.fecha_ultima_modificacion

        self.client.login(username='corredor1', password='#NuamCorredor1!')

        r1 = self.client.post(
            reverse('modificar_paso1', args=[cal_c1.id_calificacion]),
            {
                'fecha_pago': '2025-05-15',
                'numero_dividendo': 290,
                'valor_historico': '48,50',
                'descripcion': 'Dividendo rectificado',
                'tipo_ingreso': 'MONTOS',
                'factor_actualizacion': '1,00000000',
            },
        )
        self.assertRedirects(r1, reverse('modificar_paso2', args=[cal_c1.id_calificacion]))

        montos = {f'c{col}': '0' for col in range(8, 38)}
        montos['c8'] = '192770580'
        montos['c9'] = '192770580'
        r2 = self.client.post(reverse('modificar_paso2', args=[cal_c1.id_calificacion]), montos)
        self.assertRedirects(r2, reverse('modificar_paso3', args=[cal_c1.id_calificacion]))

        factores = {f'f{col}': '0,00000000' for col in range(8, 38)}
        factores['f8'] = '0,50000000'
        factores['f9'] = '0,50000000'
        r3 = self.client.post(reverse('modificar_paso3', args=[cal_c1.id_calificacion]), factores)
        self.assertRedirects(r3, reverse('mantenedor'))

        cal_c1.refresh_from_db()
        self.assertGreaterEqual(cal_c1.fecha_ultima_modificacion, hora_previa)
        f9_nuevo = cal_c1.factores.get(numero_columna=9).valor
        self.assertEqual(f9_nuevo, Decimal('0.50000000'))

        log_mod = OutboxLog.objects.filter(
            accion=AccionLogChoices.MODIFICACION,
            calificacion_id_ref=cal_c1.id_calificacion,
        ).first()
        self.assertIsNotNone(log_mod)
        self.assertEqual(log_mod.payload['valor_anterior']['factores_no_cero']['c9'], '0,17400052')
        self.assertEqual(log_mod.payload['valor_nuevo']['factores_no_cero']['c9'], '0,50000000')

    def test_modificar_o_eliminar_ajena_o_bolsa_retorna_403(self):
        cal_c1 = CalificacionTributaria.objects.get(
            evento__instrumento='EMPRESA-HDU',
            origen=OrigenChoices.CORREDOR,
        )
        cal_bolsa = CalificacionTributaria.objects.get(
            evento__instrumento='CFI-RENTA-LOCAL',
            origen=OrigenChoices.BOLSA,
        )

        self.client.login(username='corredor2', password='#NuamCorredor2!')
        r_mod_ajena = self.client.get(reverse('modificar_paso1', args=[cal_c1.id_calificacion]))
        self.assertEqual(r_mod_ajena.status_code, 403)

        r_del_ajena = self.client.post(reverse('eliminar_calificacion', args=[cal_c1.id_calificacion]))
        self.assertEqual(r_del_ajena.status_code, 403)

        r_mod_bolsa = self.client.get(reverse('modificar_paso1', args=[cal_bolsa.id_calificacion]))
        self.assertEqual(r_mod_bolsa.status_code, 403)

        cal_c1.refresh_from_db()
        self.assertTrue(cal_c1.activo)

    def test_eliminar_logico_por_post_y_retorno_calificacion_bolsa(self):
        cal_c1 = CalificacionTributaria.objects.get(
            evento__instrumento='EMPRESA-HDU',
            origen=OrigenChoices.CORREDOR,
        )
        self.client.login(username='corredor1', password='#NuamCorredor1!')

        r_get = self.client.get(reverse('eliminar_calificacion', args=[cal_c1.id_calificacion]))
        self.assertEqual(r_get.status_code, 405)

        r_post = self.client.post(reverse('eliminar_calificacion', args=[cal_c1.id_calificacion]))
        self.assertRedirects(r_post, reverse('mantenedor'))

        cal_c1.refresh_from_db()
        self.assertFalse(cal_c1.activo)

        r_grilla = self.client.get(reverse('mantenedor'), {'instrumento': 'EMPRESA-HDU'})
        califs_visibles = list(r_grilla.context['calificaciones'])
        self.assertEqual(len(califs_visibles), 1)
        self.assertEqual(califs_visibles[0].origen, OrigenChoices.BOLSA)

        self.assertTrue(
            OutboxLog.objects.filter(
                accion=AccionLogChoices.ELIMINACION,
                calificacion_id_ref=cal_c1.id_calificacion,
            ).exists()
        )

    def test_carga_csv_valida_y_recarga_sin_duplicados(self):
        ruta_3 = Path(settings.BASE_DIR) / 'datos_prueba' / 'carga_valida_3_filas.csv'
        raw_bytes = ruta_3.read_bytes()

        self.client.login(username='corredor2', password='#NuamCorredor2!')
        archivo_1 = SimpleUploadedFile('carga_valida_3_filas.csv', raw_bytes, content_type='text/csv')
        r_prev = self.client.post(
            reverse('carga_masiva'),
            {'archivo_csv': archivo_1, 'modo_tipo_carga': 'SEGUN_ARCHIVO'},
        )
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.context['vista_previa']['total_validas'], 3)
        self.assertEqual(r_prev.context['vista_previa']['total_errores'], 0)
        carga_1 = r_prev.context['carga_actual']

        r_conf1 = self.client.post(reverse('confirmar_carga_masiva', args=[carga_1.id_carga]))
        self.assertRedirects(r_conf1, reverse('mantenedor'))

        conteo_tras_primera = CalificacionTributaria.objects.filter(
            corredor__razon_social='Corredora Pacífico Ltda.',
            activo=True,
        ).count()
        self.assertEqual(conteo_tras_primera, 4)
        self.assertEqual(
            CalificacionTributaria.objects.filter(
                corredor__razon_social='Corredora Pacífico Ltda.',
                fuente_ingreso=FuenteIngresoChoices.ARCHIVO,
                activo=True,
            ).count(),
            3,
        )

        archivo_2 = SimpleUploadedFile('carga_valida_3_filas.csv', raw_bytes, content_type='text/csv')
        r_prev2 = self.client.post(
            reverse('carga_masiva'),
            {'archivo_csv': archivo_2, 'modo_tipo_carga': 'SEGUN_ARCHIVO'},
        )
        carga_2 = r_prev2.context['carga_actual']
        self.client.post(reverse('confirmar_carga_masiva', args=[carga_2.id_carga]))

        conteo_tras_segunda = CalificacionTributaria.objects.filter(
            corredor__razon_social='Corredora Pacífico Ltda.',
            activo=True,
        ).count()
        self.assertEqual(conteo_tras_segunda, conteo_tras_primera)

    def test_carga_csv_con_validas_y_errores_por_fila(self):
        ruta_prueba = Path(settings.BASE_DIR) / 'datos_prueba' / 'carga_masiva_prueba_nuam.csv'
        raw_bytes = ruta_prueba.read_bytes()

        self.client.login(username='corredor1', password='#NuamCorredor1!')
        upload = SimpleUploadedFile('carga_masiva_prueba_nuam.csv', raw_bytes, content_type='text/csv')
        r_prev = self.client.post(
            reverse('carga_masiva'),
            {'archivo_csv': upload, 'modo_tipo_carga': 'SEGUN_ARCHIVO'},
        )
        self.assertEqual(r_prev.status_code, 200)
        vp = r_prev.context['vista_previa']
        self.assertEqual(vp['total_filas'], 33)
        self.assertEqual(vp['total_validas'], 21)
        self.assertEqual(vp['total_errores'], 12)

        filas_rechazadas = [e.fila for e in vp['errores']]
        self.assertEqual(filas_rechazadas, list(range(23, 35)))

        html = r_prev.content.decode('utf-8')
        self.assertIn('1,05000000', html)
        self.assertIn('10.000', html)

        carga_obj: CargaMasiva = r_prev.context['carga_actual']
        r_conf = self.client.post(reverse('confirmar_carga_masiva', args=[carga_obj.id_carga]))
        self.assertRedirects(r_conf, reverse('mantenedor'))

        carga_obj.refresh_from_db()
        self.assertEqual(carga_obj.estado, EstadoCargaChoices.PARCIAL)
        self.assertTrue(carga_obj.contenido_csv.startswith('tipo_carga;'))
        self.assertEqual(len(carga_obj.sha256), 64)

        ev_22 = EventoCapital.objects.get(instrumento='BANCO-ANDINO', secuencia=10021)
        self.assertTrue(ev_22.descripcion.startswith("'=HYPERLINK"))

        ev_19 = EventoCapital.objects.get(instrumento='VINA-VALLE', secuencia=10018)
        self.assertIn('Compañía Viña Valle', ev_19.descripcion)

        self.assertFalse(EventoCapital.objects.filter(secuencia__in=[10028, 10029, 10030, 10031]).exists())

    def test_rechaza_archivo_binario_renombrado_a_csv(self):
        self.client.login(username='corredor1', password='#NuamCorredor1!')
        archivo_binario = SimpleUploadedFile(
            'planilla.csv',
            b'PK\x03\x04\x14\x00\x06\x00contenido_xlsx',
            content_type='text/csv',
        )
        resp = self.client.post(
            reverse('carga_masiva'),
            {'archivo_csv': archivo_binario, 'modo_tipo_carga': 'SEGUN_ARCHIVO'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn('documento binario', resp.content.decode('utf-8'))


class PruebasDeBordeTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        call_command('seed_nuam', verbosity=0)

    def test_borde_secuencia_exacta_10000_rechazada_y_10001_aceptada(self):
        base = {
            'mercado': 'ACN',
            'instrumento': 'BORDE-SEC',
            'ejercicio': 2025,
            'fecha_pago': '2025-05-15',
            'tipo_ingreso': 'MONTOS',
        }
        form_10000 = EventoPaso1Form({**base, 'secuencia': 10000})
        self.assertFalse(form_10000.is_valid())
        self.assertIn('secuencia', form_10000.errors)

        form_10001 = EventoPaso1Form({**base, 'secuencia': 10001})
        self.assertTrue(form_10001.is_valid())

    def test_borde_ejercicio_limites_2000_y_2100(self):
        base = {
            'mercado': 'ACN',
            'instrumento': 'BORDE-ANIO',
            'secuencia': 10050,
            'fecha_pago': '2025-05-15',
            'tipo_ingreso': 'MONTOS',
        }
        self.assertFalse(EventoPaso1Form({**base, 'ejercicio': 1999}).is_valid())
        self.assertTrue(EventoPaso1Form({**base, 'ejercicio': 2000}).is_valid())
        self.assertTrue(EventoPaso1Form({**base, 'ejercicio': 2100}).is_valid())
        self.assertFalse(EventoPaso1Form({**base, 'ejercicio': 2101}).is_valid())

    def test_borde_suma_factores_exacta_1_00000000_vs_1_00000001(self):
        exacto = validar_factores({8: '0,50000000', 9: '0,50000000'})
        self.assertEqual(suma_factores_8_a_19(exacto), Decimal('1.00000000'))

        with self.assertRaises(ErrorCalculoTributario):
            validar_factores({8: '0,50000000', 9: '0,50000001'})

    def test_borde_precision_8_decimales_vs_9_decimales(self):
        self.assertEqual(parsear_factor('0,12345678', 8), Decimal('0.12345678'))
        with self.assertRaises(ErrorCalculoTributario):
            parsear_factor('0,123456789', 8)

    def test_borde_cuatro_intentos_fallidos_aun_permite_acceso(self):
        url_login = reverse('login')
        for _ in range(4):
            self.client.post(url_login, {'username': 'corredor1', 'password': 'ClaveErronea'})

        resp_quinto_correcto = self.client.post(
            url_login,
            {'username': 'corredor1', 'password': '#NuamCorredor1!'},
        )
        self.assertRedirects(resp_quinto_correcto, reverse('mantenedor'))
        perfil = PerfilUsuario.objects.get(user__username='corredor1')
        self.assertEqual(perfil.intentos_fallidos, 0)


class PruebasDeEstresYVolumenTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        call_command('seed_nuam', verbosity=0)

    def test_estres_2000_calculos_consecutivos_en_memoria(self):
        inicio = time.perf_counter()
        for i in range(2000):
            _, factores, _ = calcular_factores_desde_montos(
                {
                    8: 150000000 + i,
                    9: 75000000,
                    11: 90000000,
                    25: 35000000,
                }
            )
            self.assertLessEqual(suma_factores_8_a_19(factores), Decimal('1.00000000'))
        duracion = time.perf_counter() - inicio
        self.assertLess(duracion, 3.0)

    def test_estres_carga_csv_lote_300_eventos_y_consulta_paginada(self):
        encabezado = (
            'tipo_carga;ejercicio;mercado;instrumento;fecha_pago;secuencia;'
            'numero_dividendo;valor_historico;descripcion;'
            + ';'.join(f'c{c}' for c in range(8, 38))
        )
        lineas = [encabezado]
        ceros_28 = ';'.join(['0'] * 28)
        for idx in range(300):
            sec = 20001 + idx
            lineas.append(
                f'MONTOS;2025;ACN;LOTE-ESTRES-{idx % 15};15-05-2025;{sec};1;100,00;'
                f'Evento masivo {idx};60000000;40000000;{ceros_28}'
            )
        csv_bytes = '\n'.join(lineas).encode('utf-8')

        self.client.login(username='corredor2', password='#NuamCorredor2!')
        t0 = time.perf_counter()
        archivo = SimpleUploadedFile('lote_300.csv', csv_bytes, content_type='text/csv')
        r_prev = self.client.post(
            reverse('carga_masiva'),
            {'archivo_csv': archivo, 'modo_tipo_carga': 'SEGUN_ARCHIVO'},
        )
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.context['vista_previa']['total_validas'], 300)

        carga = r_prev.context['carga_actual']
        r_conf = self.client.post(reverse('confirmar_carga_masiva', args=[carga.id_carga]))
        self.assertRedirects(r_conf, reverse('mantenedor'))
        duracion_carga = time.perf_counter() - t0
        self.assertLess(duracion_carga, 10.0)

        # Consulta filtrada y paginada sin consultas N+1 (cantidad constante de queries SQL)
        t_busqueda = time.perf_counter()
        with self.assertNumQueries(11):
            r_mant = self.client.get(reverse('mantenedor'), {'mercado': 'ACN', 'page': 2})
        duracion_busqueda = time.perf_counter() - t_busqueda
        self.assertEqual(r_mant.status_code, 200)
        self.assertEqual(len(r_mant.context['filas']), 25)
        self.assertLess(duracion_busqueda, 1.0)

    def test_comando_procesar_outbox_reintenta_pendientes(self):
        from io import StringIO
        from unittest.mock import MagicMock, patch

        from calificaciones.auditoria import registrar_log
        from django.contrib.auth.models import User

        usuario = User.objects.get(username='corredor1')
        registrar_log(
            usuario=usuario,
            accion='INGRESO',
            detalle='Prueba de cola outbox pendiente',
        )
        pendientes_iniciales = OutboxLog.objects.filter(enviado_en__isnull=True).count()
        self.assertGreaterEqual(pendientes_iniciales, 1)

        salida_sin_uri = StringIO()
        with patch.dict('os.environ', {'MONGO_URI': ''}, clear=False):
            call_command('procesar_outbox', limite=50, stdout=salida_sin_uri)
        self.assertIn('MONGO_URI no configurado', salida_sin_uri.getvalue())
        self.assertEqual(
            OutboxLog.objects.filter(enviado_en__isnull=True).count(),
            pendientes_iniciales,
        )

        cliente_falso = MagicMock()
        coleccion_falsa = cliente_falso.__getitem__.return_value.__getitem__.return_value
        salida_con_uri = StringIO()
        with (
            patch.dict(
                'os.environ',
                {'MONGO_URI': 'mongodb://127.0.0.1:27017', 'MONGO_DB': 'nuam_test'},
                clear=False,
            ),
            patch('calificaciones.auditoria.MongoClient', return_value=cliente_falso),
        ):
            call_command('procesar_outbox', limite=50, stdout=salida_con_uri)
            self.assertEqual(OutboxLog.objects.filter(enviado_en__isnull=True).count(), 0)
            self.assertEqual(coleccion_falsa.update_one.call_count, pendientes_iniciales)

            salida_idempotente = StringIO()
            call_command('procesar_outbox', limite=50, stdout=salida_idempotente)
            self.assertIn('0/0 enviados', salida_idempotente.getvalue())

