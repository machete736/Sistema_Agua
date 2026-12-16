"""Freno a quien prueba contraseñas: login web y login de la app móvil."""
from django.core.cache import cache
from django.test import TestCase

from .models import Junta, Usuario


class IntentosTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.junta = Junta.objects.create(nombre='Junta A', slug='junta-a')
        Usuario.objects.create_user('admin_a', password='clave-buena-123', rol='admin', junta=self.junta)

    def web(self, clave, ip='200.1.1.1'):
        return self.client.post('/login/', {'username': 'admin_a', 'password': clave}, HTTP_X_FORWARDED_FOR=f'9.9.9.9, {ip}')

    def app(self, clave, ip='200.1.1.1'):
        return self.client.post('/api/token/', {'username': 'admin_a', 'password': clave, 'junta': 'junta-a'},
                                HTTP_X_FORWARDED_FOR=f'9.9.9.9, {ip}')

    def test_web_cinco_fallos_bloquean(self):
        for _ in range(5):
            self.web('mala')
        r = self.web('clave-buena-123')
        self.assertContains(r, 'Demasiados intentos')
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self.web('clave-buena-123', ip='200.2.2.2').status_code, 302)  # otra conexión sí

    def test_app_cinco_fallos_bloquean(self):
        for _ in range(5):
            self.assertEqual(self.app('mala').status_code, 401)
        r = self.app('clave-buena-123')
        self.assertEqual(r.status_code, 429)
        self.assertIn('Demasiados intentos', r.json()['detail'])
        self.assertEqual(self.app('clave-buena-123', ip='200.2.2.2').status_code, 200)

    def test_entrar_bien_limpia_los_fallos(self):
        for _ in range(4):
            self.app('mala')
        self.assertEqual(self.app('clave-buena-123').status_code, 200)
        for _ in range(4):
            self.app('mala')
        self.assertEqual(self.app('clave-buena-123').status_code, 200)
