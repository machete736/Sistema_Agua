"""
Pruebas del SaaS: cada junta ve solo sus datos, funciones por junta, juntas
suspendidas, ingreso de la app por junta y el panel /plataforma/.
"""
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from . import tenant
from .middleware_junta import SESION_JUNTA
from .models import Cobro, Junta, Lectura, Medidor, Socio, Tarifa, Usuario


class BaseSaaS(TestCase):
    """Dos juntas (A y B), cada una con su administrador, tarifa y un socio."""

    def setUp(self):
        self.a = Junta.objects.create(nombre='Junta A', slug='junta-a', ocr_lecturas=True)
        self.b = Junta.objects.create(nombre='Junta B', slug='junta-b', ocr_lecturas=True)
        self.admin_a = Usuario.objects.create_user('admin_a', password='clave123', rol='admin', junta=self.a)
        self.admin_b = Usuario.objects.create_user('admin_b', password='clave123', rol='admin', junta=self.b)
        self.socio_a = self.crear_socio(self.a, '1234567', 'Ana de A', multa='5.00')
        self.socio_b = self.crear_socio(self.b, '1234567', 'Beto de B', multa='9.00')  # mismo CI

    def crear_socio(self, junta, ci, nombre, multa='0'):
        with tenant.en_junta(junta):
            Tarifa.objects.create(nombre='T', costo_por_cubo=Decimal('2'), cuota_fija=Decimal('20'),
                                  multa_atraso=Decimal(multa), activa=True)
            socio = Socio.objects.create(ci=ci, nombre_completo=nombre)
            medidor = Medidor.objects.create(socio=socio, numero_medidor='M-1')  # mismo número en ambas
            Lectura.objects.create(medidor=medidor, periodo='2025-01',
                                   lectura_anterior=Decimal('0'), lectura_actual=Decimal('5'))
        return socio


class AislamientoTests(BaseSaaS):
    def test_cada_junta_ve_solo_sus_socios(self):
        self.client.force_login(self.admin_a)
        respuesta = self.client.get(reverse('socios_lista'))
        self.assertContains(respuesta, 'Ana de A')
        self.assertNotContains(respuesta, 'Beto de B')

    def test_no_se_puede_abrir_un_socio_de_otra_junta(self):
        self.client.force_login(self.admin_a)
        respuesta = self.client.get(reverse('socio_detalle', args=[self.socio_b.pk]))
        self.assertEqual(respuesta.status_code, 404)

    def test_cobros_de_otra_junta_no_aparecen(self):
        self.client.force_login(self.admin_b)
        respuesta = self.client.get(reverse('cobros_lista'))
        self.assertContains(respuesta, 'Beto de B')
        self.assertNotContains(respuesta, 'Ana de A')

    def test_mismo_ci_medidor_y_numero_de_recibo_en_juntas_distintas(self):
        cobro_a = Cobro.todos.get(socio=self.socio_a)
        cobro_b = Cobro.todos.get(socio=self.socio_b)
        # Cada junta numera sus recibos desde 1.
        self.assertEqual(cobro_a.numero_recibo, 1)
        self.assertEqual(cobro_b.numero_recibo, 1)
        self.assertEqual(cobro_a.junta, self.a)
        self.assertEqual(cobro_b.junta, self.b)

    def test_cada_cobro_usa_la_tarifa_de_su_junta_aun_sin_junta_activa(self):
        # El comando corre sin junta activa (como en un cron).
        call_command('aplicar_recargos', stdout=StringIO())
        cobro_a = Cobro.todos.get(socio=self.socio_a)
        cobro_b = Cobro.todos.get(socio=self.socio_b)
        meses = cobro_a.calcular_meses_atraso()
        self.assertGreater(meses, 0)
        self.assertEqual(cobro_a.recargo_falta_pago, Decimal('5.00') * meses)
        self.assertEqual(cobro_b.recargo_falta_pago, Decimal('9.00') * meses)

    def test_usuarios_de_otra_junta_no_aparecen(self):
        self.client.force_login(self.admin_a)
        respuesta = self.client.get(reverse('usuarios_lista'))
        self.assertContains(respuesta, 'admin_a')
        self.assertNotContains(respuesta, 'admin_b')


class AccesoTests(BaseSaaS):
    def test_junta_suspendida_cierra_la_sesion(self):
        self.client.force_login(self.admin_a)
        Junta.objects.filter(pk=self.a.pk).update(activa=False)
        respuesta = self.client.get(reverse('dashboard'))
        self.assertRedirects(respuesta, reverse('login'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_pagina_de_una_junta_no_deja_entrar_a_usuarios_de_otra(self):
        url = reverse('login_junta', args=['junta-a'])
        respuesta = self.client.post(url, {'username': 'admin_b', 'password': 'clave123'})
        self.assertNotIn('_auth_user_id', self.client.session)
        respuesta = self.client.post(url, {'username': 'admin_a', 'password': 'clave123'})
        self.assertEqual(int(self.client.session['_auth_user_id']), self.admin_a.pk)

    def test_pagina_de_junta_inexistente_da_404(self):
        self.assertEqual(self.client.get('/no-existe/').status_code, 404)

    def test_la_direccion_no_puede_tapar_una_pantalla(self):
        from django.core.exceptions import ValidationError
        junta = Junta(nombre='Socios', slug='socios')
        with self.assertRaises(ValidationError):
            junta.clean()


class FuncionesDeLaJuntaTests(BaseSaaS):
    def test_sin_limite_de_socios(self):
        self.client.force_login(self.admin_a)
        self.client.post(reverse('socio_crear'), {'ci': '999', 'nombre_completo': 'Nuevo', 'estado': 'ACTIVO'})
        self.assertTrue(Socio.todos.filter(ci='999', junta=self.a).exists())

    def test_usuario_unico_en_todo_el_sistema(self):
        self.client.force_login(self.admin_a)
        self.client.post(reverse('usuario_crear'), {'username': 'admin_b', 'password': 'x12345',
                                                     'rol': 'tesorero', 'activo': 'on'})
        self.assertEqual(Usuario.todos.filter(username='admin_b').count(), 1)

    def test_qr_manual_no_disponible_si_la_junta_cobra_con_banco(self):
        self.a.cobro_qr = Junta.COBRO_BANCO
        self.a.save()
        self.client.force_login(self.admin_a)
        respuesta = self.client.get(reverse('qrs_lista'))
        self.assertEqual(respuesta.status_code, 302)


class AppMovilTests(BaseSaaS):
    def setUp(self):
        super().setUp()
        # Socio de una junta nueva: su usuario es "<junta>.<CI>".
        self.usuario_b = Usuario.objects.create_user(
            self.b.usuario_socio('1234567'), password='1234567', rol='socio', junta=self.b)
        self.socio_b.usuario = self.usuario_b
        self.socio_b.save()
        # Junta "legado" (como Paraíso): su usuario es el CI solo, y la app no manda la junta.
        self.a.app_legado = True
        self.a.save()
        self.usuario_a = Usuario.objects.create_user('1234567', password='1234567', rol='socio', junta=self.a)
        self.socio_a.usuario = self.usuario_a
        self.socio_a.save()
        self.api = APIClient()

    def token(self, **datos):
        return self.api.post('/api/token/', datos, format='json')

    def test_app_antigua_sin_junta_sigue_funcionando(self):
        respuesta = self.token(username='1234567', password='1234567')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)

    def test_app_nueva_entra_con_su_ci_y_la_junta(self):
        respuesta = self.token(junta='junta-b', username='1234567', password='1234567')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.api.credentials(HTTP_AUTHORIZATION='Bearer ' + respuesta.data['access'])
        perfil = self.api.get('/api/socio/perfil/')
        self.assertEqual(perfil.status_code, 200)
        self.assertIn('Beto de B', str(perfil.data))

    def test_no_entra_con_la_junta_equivocada(self):
        respuesta = self.token(junta='junta-a', username='junta-b.1234567', password='1234567')
        self.assertEqual(respuesta.status_code, 401)

    def test_junta_sin_app_no_deja_entrar(self):
        self.b.app_movil = False
        self.b.save()
        respuesta = self.token(junta='junta-b', username='1234567', password='1234567')
        self.assertEqual(respuesta.status_code, 401)

    def test_junta_suspendida_corta_la_app(self):
        respuesta = self.token(junta='junta-b', username='1234567', password='1234567')
        self.api.credentials(HTTP_AUTHORIZATION='Bearer ' + respuesta.data['access'])
        Junta.objects.filter(pk=self.b.pk).update(activa=False)
        self.assertEqual(self.api.get('/api/socio/perfil/').status_code, 401)


class PlataformaTests(BaseSaaS):
    def setUp(self):
        super().setUp()
        self.dueno = Usuario.objects.create_superuser('dueno', password='clave123')

    def test_el_dueno_no_tiene_junta_y_trabaja_como_admin(self):
        self.assertIsNone(self.dueno.junta)
        self.assertTrue(self.dueno.es_dueno_saas)
        self.assertEqual(self.dueno.rol, 'admin')

    def test_solo_el_dueno_entra_a_la_plataforma(self):
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse('plataforma')).status_code, 302)
        self.client.force_login(self.dueno)
        respuesta = self.client.get(reverse('plataforma'))
        self.assertContains(respuesta, 'Junta A')
        self.assertContains(respuesta, 'Junta B')

    def test_un_superusuario_de_una_junta_no_entra_al_admin_de_django(self):
        Usuario.todos.filter(pk=self.admin_a.pk).update(is_superuser=True, is_staff=True)
        self.client.force_login(Usuario.todos.get(pk=self.admin_a.pk))
        self.assertEqual(self.client.get('/django-admin/').status_code, 302)

    def test_crear_junta_con_su_administrador_y_categorias(self):
        self.client.force_login(self.dueno)
        respuesta = self.client.post(reverse('plataforma_junta_crear'), {
            'nombre': 'Junta Vecinal "Los Pinos"', 'slug': 'los-pinos', 'app_movil': 'on', 'cobro_qr': 'manual',
            'admin_usuario': 'pinos_admin', 'admin_nombre': 'Rosa', 'admin_clave': 'clave123',
        })
        self.assertRedirects(respuesta, reverse('plataforma'))
        junta = Junta.objects.get(slug='los-pinos')
        admin = Usuario.todos.get(username='pinos_admin')
        self.assertEqual(admin.junta, junta)
        self.assertEqual(admin.rol, 'admin')
        with tenant.en_junta(junta):
            from .models import CategoriaEgreso, CategoriaIngreso
            self.assertTrue(CategoriaEgreso.objects.filter(nombre='Limpieza').exists())
            self.assertTrue(CategoriaIngreso.objects.filter(nombre='Donación').exists())
        # El nuevo administrador entra y ve su junta vacía.
        self.client.force_login(admin)
        self.assertNotContains(self.client.get(reverse('socios_lista')), 'Ana de A')

    def test_entrar_a_una_junta_y_volver(self):
        self.client.force_login(self.dueno)
        # Sin junta elegida, las pantallas de junta lo mandan a la plataforma.
        self.assertRedirects(self.client.get(reverse('socios_lista')), reverse('plataforma'),
                             fetch_redirect_response=False)
        self.client.post(reverse('plataforma_junta_entrar', args=[self.b.pk]))
        self.assertEqual(self.client.session[SESION_JUNTA], self.b.pk)
        respuesta = self.client.get(reverse('socios_lista'))
        self.assertContains(respuesta, 'Beto de B')
        self.assertNotContains(respuesta, 'Ana de A')
        self.client.get(reverse('plataforma_junta_salir'))
        self.assertNotIn(SESION_JUNTA, self.client.session)

    def test_suspender_una_junta(self):
        self.client.force_login(self.dueno)
        self.client.post(reverse('plataforma_junta_editar', args=[self.a.pk]), {
            'nombre': 'Junta A', 'slug': 'junta-a', 'cobro_qr': 'manual',  # sin 'activa' = suspendida
        })
        self.a.refresh_from_db()
        self.assertFalse(self.a.activa)


class ApiRouterTests(BaseSaaS):
    """La API del router (/api/socios/, /api/recibos/...) tampoco cruza juntas."""

    def test_api_socios_y_recibos_solo_de_la_junta(self):
        api = APIClient()
        respuesta = api.post('/api/token/', {'username': 'admin_a', 'password': 'clave123'}, format='json')
        api.credentials(HTTP_AUTHORIZATION='Bearer ' + respuesta.data['access'])
        socios = str(api.get('/api/socios/').data)
        self.assertIn('Ana de A', socios)
        self.assertNotIn('Beto de B', socios)
        self.assertEqual(api.get(f'/api/socios/{self.socio_b.pk}/').status_code, 404)
        recibos = api.get('/api/recibos/').data
        recibos = recibos.get('results', recibos) if isinstance(recibos, dict) else recibos
        self.assertEqual(len(recibos), 1)
        usuarios = str(api.get('/api/usuarios/').data)
        self.assertNotIn('admin_b', usuarios)

    def test_no_se_puede_asignar_un_medidor_a_un_socio_de_otra_junta(self):
        api = APIClient()
        respuesta = api.post('/api/token/', {'username': 'admin_a', 'password': 'clave123'}, format='json')
        api.credentials(HTTP_AUTHORIZATION='Bearer ' + respuesta.data['access'])
        respuesta = api.post('/api/medidores/', {'socio': str(self.socio_b.pk), 'numero_medidor': 'X-9'}, format='json')
        self.assertEqual(respuesta.status_code, 400)
        self.assertFalse(Medidor.todos.filter(numero_medidor='X-9').exists())
