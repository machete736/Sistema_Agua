"""Pruebas de la API privada que usa la plataforma central (views_central.py)."""
import json
from django.test import TestCase, override_settings

from . import tenant
from .models import Bitacora, Junta, Usuario

CLAVE = 'c' * 40


@override_settings(CENTRAL_API_CLAVE=CLAVE)
class CentralApiTests(TestCase):
    def setUp(self):
        self.junta = Junta.objects.create(nombre='Junta A', slug='junta-a')
        self.admin = Usuario.objects.create_user('admin_a', password='clave123', rol='admin', junta=self.junta)
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {CLAVE}'}

    def test_sin_clave_o_con_clave_mala_no_entra(self):
        self.assertEqual(self.client.get('/central-api/estado/').status_code, 401)
        r = self.client.get('/central-api/estado/', HTTP_AUTHORIZATION='Bearer otra')
        self.assertEqual(r.status_code, 401)
        r = self.client.post('/central-api/clientes/junta-a/suspender/', HTTP_AUTHORIZATION='Bearer otra')
        self.assertEqual(r.status_code, 401)
        self.junta.refresh_from_db()
        self.assertTrue(self.junta.activa)

    @override_settings(CENTRAL_API_CLAVE='')
    def test_sin_clave_configurada_la_api_no_existe(self):
        self.assertEqual(self.client.get('/central-api/estado/', **self.auth).status_code, 404)

    def test_estado_lista_las_juntas(self):
        r = self.client.get('/central-api/estado/', **self.auth)
        self.assertEqual(r.status_code, 200)
        junta = r.json()['clientes'][0]
        self.assertEqual((junta['id'], junta['activo']), ('junta-a', True))

    def test_suspender_y_activar(self):
        r = self.client.post('/central-api/clientes/junta-a/suspender/', **self.auth)
        self.assertEqual(r.json(), {'id': 'junta-a', 'activo': False})
        self.junta.refresh_from_db()
        self.assertFalse(self.junta.activa)
        with tenant.en_junta(self.junta):
            self.assertTrue(Bitacora.objects.filter(detalles__contains='Suspendida').exists())
        # Con la junta suspendida, su administrador ya no puede entrar.
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get('/'), '/login/', fetch_redirect_response=False)
        self.client.logout()

        r = self.client.post('/central-api/clientes/junta-a/activar/', **self.auth)
        self.assertEqual(r.json(), {'id': 'junta-a', 'activo': True})

    def test_get_no_suspende_y_junta_inexistente_da_404(self):
        self.assertEqual(self.client.get('/central-api/clientes/junta-a/suspender/', **self.auth).status_code, 405)
        self.assertEqual(self.client.post('/central-api/clientes/no-existe/suspender/', **self.auth).status_code, 404)


@override_settings(CENTRAL_API_CLAVE=CLAVE)
class CentralFuncionesTests(TestCase):
    def setUp(self):
        self.junta = Junta.objects.create(nombre='Junta A', slug='junta-a', asistencia=False, cobro_qr='manual')
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {CLAVE}'}
        self.url = '/central-api/clientes/junta-a/funciones/'

    def post(self, datos, **extra):
        return self.client.post(self.url, json.dumps(datos), content_type='application/json', **{**self.auth, **extra})

    def test_estado_trae_las_funciones(self):
        junta = self.client.get('/central-api/estado/', **self.auth).json()['clientes'][0]
        funciones = {f['id']: f['valor'] for f in junta['funciones']}
        self.assertEqual(funciones['asistencia'], False)
        self.assertEqual(funciones['cobro_qr'], 'manual')
        self.assertIsNone(junta['plan'])

    def test_cambiar_funciones(self):
        r = self.post({'funciones': {'asistencia': True, 'cobro_qr': 'ninguno'}})
        self.assertEqual(r.status_code, 200)
        self.junta.refresh_from_db()
        self.assertTrue(self.junta.asistencia)
        self.assertEqual(self.junta.cobro_qr, 'ninguno')
        with tenant.en_junta(self.junta):
            self.assertTrue(Bitacora.objects.filter(detalles__contains='plataforma central').exists())

    def test_banco_sin_datos_avisa(self):
        r = self.post({'funciones': {'cobro_qr': 'banco'}})
        cobro = [f for f in r.json()['funciones'] if f['id'] == 'cobro_qr'][0]
        self.assertIn('Faltan los datos del banco', cobro['aviso'])

    def test_valor_malo_no_cambia_nada(self):
        r = self.post({'funciones': {'asistencia': True, 'cobro_qr': 'gratis'}})
        self.assertEqual(r.status_code, 400)
        self.junta.refresh_from_db()
        self.assertFalse(self.junta.asistencia)  # tampoco la que sí era válida
        self.assertEqual(self.post({'funciones': {'activa': False}}).status_code, 400)  # suspender no va por aquí
        self.assertEqual(self.post({'funciones': {'asistencia': 'si'}}).status_code, 400)

    def test_sin_clave_no_entra(self):
        r = self.client.post(self.url, json.dumps({'funciones': {'asistencia': True}}),
                             content_type='application/json')
        self.assertEqual(r.status_code, 401)
