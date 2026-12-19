"""Íconos de cada junta (PC, celular, tableta) sacados de su logo."""
import shutil
import tempfile
from io import BytesIO

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from .models import Junta, Usuario

MEDIA = tempfile.mkdtemp()


def png(ancho, alto, color=(200, 0, 0, 255), formato='PNG'):
    buf = BytesIO()
    img = Image.new('RGBA', (ancho, alto), color)
    (img.convert('RGB') if formato == 'JPEG' else img).save(buf, formato)
    return buf.getvalue()


def abrir(respuesta):
    return Image.open(BytesIO(b''.join(respuesta.streaming_content) if respuesta.streaming else respuesta.content))


@override_settings(MEDIA_ROOT=MEDIA)
class IconosTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.junta = Junta.objects.create(nombre='Junta Vecinal Calvario Alto', slug='calvario')
        # Logo ancho (300x100): debe quedar centrado sin deformarse, con transparente arriba y abajo.
        self.junta.logo = SimpleUploadedFile('logo.png', png(300, 100), content_type='image/png')
        self.junta.save()

    def test_todos_los_tamanos(self):
        for nombre, lado in [('favicon-16x16.png', 16), ('favicon-32x32.png', 32), ('apple-touch-icon.png', 180),
                             ('icon-192.png', 192), ('icon-512.png', 512), ('icon-maskable-512.png', 512)]:
            r = self.client.get(f'/pwa/calvario/{nombre}')
            self.assertEqual(r.status_code, 200, nombre)
            self.assertEqual(r['Content-Type'], 'image/png')
            self.assertEqual(abrir(r).size, (lado, lado), nombre)
        r = self.client.get('/pwa/calvario/favicon.ico')
        self.assertEqual(r['Content-Type'], 'image/x-icon')
        self.assertEqual(abrir(r).format, 'ICO')

    def test_logo_ancho_centrado_y_transparente(self):
        img = abrir(self.client.get('/pwa/calvario/icon-512.png')).convert('RGBA')
        self.assertEqual(img.getpixel((256, 256)), (200, 0, 0, 255))   # el logo, al centro
        self.assertEqual(img.getpixel((0, 256))[:3], (200, 0, 0))     # ocupa todo el ancho
        self.assertEqual(img.getpixel((256, 10))[3], 0)                # arriba sobra: transparente
        self.assertEqual(img.getchannel('A').getbbox(), (0, 170, 512, 341))  # 3:1 sin deformar

    def test_iphone_y_maskable_con_fondo_blanco_y_margen(self):
        for nombre in ['apple-touch-icon.png', 'icon-maskable-512.png']:
            img = abrir(self.client.get(f'/pwa/calvario/{nombre}')).convert('RGBA')
            self.assertEqual(img.getpixel((1, 1)), (255, 255, 255, 255), nombre)
            centro = img.width // 2
            self.assertEqual(img.getpixel((centro, centro)), (200, 0, 0, 255), nombre)
            self.assertEqual(img.getpixel((2, centro)), (255, 255, 255, 255), nombre)  # margen a los lados

    def test_logo_pequeno_se_agranda_y_jpg_sirve(self):
        self.junta.logo = SimpleUploadedFile('chico.jpg', png(40, 40, formato='JPEG'), content_type='image/jpeg')
        self.junta.save()
        img = abrir(self.client.get('/pwa/calvario/icon-512.png')).convert('RGBA')
        self.assertEqual(img.getchannel('A').getbbox(), (0, 0, 512, 512))

    def test_sin_logo_o_logo_danado_usa_la_gota(self):
        otra = Junta.objects.create(nombre='Sin logo', slug='sin-logo')
        gota = abrir(self.client.get('/pwa/sin-logo/icon-512.png')).convert('RGBA')
        self.assertEqual(gota.getpixel((256, 330))[:3], (0x1a, 0x6f, 0xa8))  # azul de la gota
        self.assertEqual(gota.getpixel((5, 5))[3], 0)
        otra.logo = SimpleUploadedFile('roto.png', b'no es una imagen', content_type='image/png')
        otra.save()
        cache.clear()
        self.assertEqual(self.client.get('/pwa/sin-logo/icon-512.png').status_code, 200)
        self.assertEqual(self.client.get('/pwa/icon-512.png').status_code, 200)  # genérico, sin junta

    def test_logo_para_la_app_con_su_forma(self):
        img = abrir(self.client.get('/pwa/calvario/logo-app.png'))
        self.assertEqual(img.size, (300, 100))

    def test_nombre_o_junta_que_no_existe(self):
        self.assertEqual(self.client.get('/pwa/calvario/otro.png').status_code, 404)
        self.assertEqual(self.client.get('/pwa/no-existe/icon-512.png').status_code, 404)

    def test_manifiesto_con_nombre_e_iconos_de_la_junta(self):
        r = self.client.get('/pwa/calvario/manifest.json')
        self.assertEqual(r['Content-Type'], 'application/manifest+json')
        datos = r.json()
        self.assertEqual(datos['name'], 'Junta Vecinal Calvario Alto')
        self.assertEqual(datos['short_name'], 'Calvario Alto')
        self.assertEqual(datos['start_url'], '/calvario/')
        self.assertEqual([i['purpose'] for i in datos['icons']], ['any', 'any', 'maskable'])
        self.assertTrue(all(i['src'].startswith('/pwa/calvario/') for i in datos['icons']))

    def test_paginas_usan_los_iconos_de_su_junta(self):
        r = self.client.get('/calvario/')
        self.assertContains(r, '/pwa/calvario/manifest.json?v=')
        self.assertContains(r, '/pwa/calvario/apple-touch-icon.png?v=')
        self.assertNotContains(r, 'pwa/manifest.json"')
        Usuario.objects.create_user('admin_c', password='clave-buena-123', rol='admin', junta=self.junta)
        self.client.login(username='admin_c', password='clave-buena-123')
        r = self.client.get('/')
        self.assertContains(r, '/pwa/calvario/favicon-32x32.png?v=')
        self.assertContains(r, 'content="Junta Vecinal Calvario Alto"')
        self.assertContains(self.client.get('/login/', follow=True), '/pwa/calvario/')

    def test_nuevo_logo_cambia_la_version(self):
        antes = self.client.get('/calvario/').content.decode()
        self.junta.logo = SimpleUploadedFile('otro.png', png(50, 50, (0, 0, 255, 255)), content_type='image/png')
        self.junta.save()
        despues = self.client.get('/calvario/').content.decode()
        self.assertNotEqual(antes, despues)
        img = abrir(self.client.get('/pwa/calvario/icon-192.png')).convert('RGBA')
        self.assertEqual(img.getpixel((96, 96)), (0, 0, 255, 255))


class NombreCortoTests(TestCase):
    def test_quita_prefijos_y_comillas(self):
        from .iconos import nombre_corto
        self.assertEqual(nombre_corto('Junta Vecinal "Paraíso"'), 'Paraíso')
        self.assertEqual(nombre_corto('Comité de Agua Potable Los Pinos'), 'Los Pinos')
        self.assertEqual(nombre_corto('Calvario'), 'Calvario')
        self.assertEqual(nombre_corto('Urbanización Nueva Esperanza'), 'Urbanización N…')
        self.assertEqual(nombre_corto('Junta'), 'Junta')
