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


@override_settings(CENTRAL_API_CLAVE=CLAVE)
class EntrarDesdeLaCentralTests(TestCase):
    def pase(self, clave=CLAVE, numero=None):
        import secrets
        from django.core import signing
        return signing.dumps({'n': numero or secrets.token_urlsafe(16)}, key=clave, salt='central-entrar')

    def test_entra_a_la_plataforma_sin_contrasena(self):
        r = self.client.post('/central-api/entrar/', {'pase': self.pase()})
        self.assertRedirects(r, '/plataforma/', fetch_redirect_response=False)
        self.assertEqual(self.client.get('/plataforma/').status_code, 200)
        usuario = Usuario.todos.get(username='central.dueno')
        self.assertTrue(usuario.is_superuser)
        self.assertFalse(usuario.has_usable_password())  # no se puede entrar con él por la pantalla de ingreso

    def test_el_pase_sirve_una_sola_vez(self):
        pase = self.pase()
        self.client.post('/central-api/entrar/', {'pase': pase})
        self.client.logout()
        self.assertEqual(self.client.post('/central-api/entrar/', {'pase': pase}).status_code, 403)

    def test_pase_vencido_o_falso_no_entra(self):
        import time
        from unittest import mock
        pase = self.pase()
        with mock.patch('django.core.signing.time.time', return_value=time.time() + 120):
            self.assertEqual(self.client.post('/central-api/entrar/', {'pase': pase}).status_code, 403)
        self.assertEqual(self.client.post('/central-api/entrar/', {'pase': self.pase(clave='x' * 40)}).status_code, 403)
        self.assertEqual(self.client.post('/central-api/entrar/', {'pase': 'cualquier-cosa'}).status_code, 403)
        self.assertEqual(self.client.get('/central-api/entrar/').status_code, 405)
        self.assertNotIn('_auth_user_id', self.client.session)

    @override_settings(CENTRAL_API_CLAVE='')
    def test_sin_clave_no_existe(self):
        self.assertEqual(self.client.post('/central-api/entrar/', {'pase': 'x'}).status_code, 404)


@override_settings(CENTRAL_API_CLAVE=CLAVE)
class NuevaClaveDesdeLaCentralTests(TestCase):
    def setUp(self):
        self.junta = Junta.objects.create(nombre='Junta A', slug='junta-a')
        self.otra = Junta.objects.create(nombre='Junta B', slug='junta-b')
        self.admin = Usuario.objects.create_user('admin_a', password='vieja-clave-123', rol='admin', junta=self.junta)
        self.tesorero = Usuario.objects.create_user('teso_a', password='x' * 12, rol='tesorero', junta=self.junta)
        self.admin_b = Usuario.objects.create_user('admin_b', password='x' * 12, rol='admin', junta=self.otra)
        self.auth = {'HTTP_AUTHORIZATION': f'Bearer {CLAVE}'}

    def pedir(self, slug, usuario, **extra):
        return self.client.post(f'/central-api/clientes/{slug}/clave/', json.dumps({'usuario': usuario}),
                                content_type='application/json', **(extra or self.auth))

    def test_estado_trae_el_ingreso_y_los_administradores(self):
        r = self.client.get('/central-api/estado/', **self.auth)
        junta = next(c for c in r.json()['clientes'] if c['id'] == 'junta-a')
        self.assertEqual(junta['acceso'], {'ingreso': '/junta-a/', 'usuarios': ['admin_a']})

    def test_pone_una_clave_nueva_y_la_devuelve(self):
        r = self.pedir('junta-a', 'admin_a')
        self.assertEqual(r.status_code, 200)
        datos = r.json()
        self.assertEqual((datos['usuario'], datos['ingreso']), ('admin_a', '/junta-a/'))
        self.assertRegex(datos['clave'], r'^[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}$')
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password(datos['clave']))
        self.assertFalse(self.admin.check_password('vieja-clave-123'))
        self.assertNotEqual(self.pedir('junta-a', 'admin_a').json()['clave'], datos['clave'])

    def test_solo_administradores_de_esa_junta(self):
        for slug, usuario in [('junta-a', 'teso_a'), ('junta-a', 'admin_b'), ('junta-a', ''), ('junta-a', 'nadie')]:
            self.assertEqual(self.pedir(slug, usuario).status_code, 400, usuario)
        self.admin_b.refresh_from_db()
        self.assertTrue(self.admin_b.check_password('x' * 12))

    def test_sin_clave_de_la_central_no(self):
        self.assertEqual(self.pedir('junta-a', 'admin_a', HTTP_AUTHORIZATION='Bearer otra').status_code, 401)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password('vieja-clave-123'))


@override_settings(CENTRAL_API_CLAVE=CLAVE)
class EntrarAUnaJuntaTests(TestCase):
    def setUp(self):
        self.junta = Junta.objects.create(nombre='Junta A', slug='junta-a')
        self.ana = Usuario.objects.create_user('ana', password='x' * 12, rol='admin', junta=self.junta)
        self.zoe = Usuario.objects.create_user('zoe', password='x' * 12, rol='admin', junta=self.junta)
        self.teso = Usuario.objects.create_user('teso', password='x' * 12, rol='tesorero', junta=self.junta)

    def pase(self, **datos):
        import secrets
        from django.core import signing
        return signing.dumps({'n': secrets.token_urlsafe(16), **datos}, key=CLAVE, salt='central-entrar')

    def test_entra_a_la_junta_como_su_administrador(self):
        r = self.client.post('/central-api/entrar/', {'pase': self.pase(c='junta-a')})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.ana.pk)
        self.assertEqual(self.client.get(r.url, follow=True).status_code, 200)

    def test_puede_elegir_cual_administrador(self):
        self.client.post('/central-api/entrar/', {'pase': self.pase(c='junta-a', u='zoe')})
        self.assertEqual(int(self.client.session['_auth_user_id']), self.zoe.pk)

    def test_no_entra_como_quien_no_es_administrador(self):
        r = self.client.post('/central-api/entrar/', {'pase': self.pase(c='junta-a', u='teso')})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_junta_suspendida_o_inexistente(self):
        self.assertEqual(self.client.post('/central-api/entrar/', {'pase': self.pase(c='no-hay')}).status_code, 403)
        self.junta.activa = False
        self.junta.save()
        self.assertEqual(self.client.post('/central-api/entrar/', {'pase': self.pase(c='junta-a')}).status_code, 403)
        self.assertNotIn('_auth_user_id', self.client.session)
