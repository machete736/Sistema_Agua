"""Pruebas de la API privada que usa la plataforma central (views_central.py)."""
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
