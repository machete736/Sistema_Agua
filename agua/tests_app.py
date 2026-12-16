"""Pruebas de las actualizaciones de la app de cada junta (apk_info.py y views_app.py)."""
import io
import struct
import tempfile
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .apk_info import APKInvalido, leer_apk
from .models import Junta, Usuario, VersionApp


def _manifest(paquete, codigo, nombre):
    """Arma un AndroidManifest.xml binario mínimo (como el de un APK de verdad)."""
    cadenas = ['versionCode', 'versionName', 'package', 'manifest', nombre, paquete]
    datos_cadenas = b''
    offsets = []
    for c in cadenas:
        offsets.append(len(datos_cadenas))
        datos_cadenas += struct.pack('<H', len(c)) + c.encode('utf-16-le') + b'\x00\x00'
    datos_cadenas += b'\x00' * (-len(datos_cadenas) % 4)
    cabecera = 28
    inicio = cabecera + 4 * len(cadenas)
    pool = struct.pack('<HHIIIIII', 0x0001, cabecera, inicio + len(datos_cadenas), len(cadenas), 0, 0, inicio, 0)
    pool += struct.pack(f'<{len(cadenas)}I', *offsets) + datos_cadenas
    mapa = struct.pack('<HHI', 0x0180, 8, 16) + struct.pack('<II', 0x0101021B, 0x0101021C)
    atributos = [
        struct.pack('<IIIHBBI', 0xFFFFFFFF, 0, 0xFFFFFFFF, 8, 0, 0x10, codigo),
        struct.pack('<IIIHBBI', 0xFFFFFFFF, 1, 4, 8, 0, 0x03, 4),
        struct.pack('<IIIHBBI', 0xFFFFFFFF, 2, 5, 8, 0, 0x03, 5),
    ]
    elemento = struct.pack('<HHIII', 0x0102, 16, 36 + 20 * len(atributos), 1, 0xFFFFFFFF)
    elemento += struct.pack('<IIHHHHHH', 0xFFFFFFFF, 3, 20, 20, len(atributos), 0, 0, 0) + b''.join(atributos)
    cuerpo = pool + mapa + elemento
    return struct.pack('<HHI', 0x0003, 8, 8 + len(cuerpo)) + cuerpo


def apk(paquete='com.example.agua_juntas.calvario', codigo=2, nombre='1.0.1'):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as z:
        z.writestr('AndroidManifest.xml', _manifest(paquete, codigo, nombre))
        z.writestr('classes.dex', b'x' * 100)
    return SimpleUploadedFile('app.apk', buffer.getvalue(), content_type='application/vnd.android.package-archive')


class LeerAPKTests(TestCase):
    def test_lee_paquete_y_version(self):
        info = leer_apk(apk(codigo=7, nombre='1.2.0'))
        self.assertEqual(info, {'package': 'com.example.agua_juntas.calvario', 'version_code': 7, 'version_name': '1.2.0'})

    def test_archivo_que_no_es_apk(self):
        with self.assertRaises(APKInvalido):
            leer_apk(SimpleUploadedFile('x.apk', b'no soy un zip'))


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class VersionesAppTests(TestCase):
    def setUp(self):
        self.junta = Junta.objects.create(nombre='Calvario', slug='calvario')
        self.dueno = Usuario.objects.create_superuser('dueno', password='x')
        self.client.force_login(self.dueno)

    def subir(self, archivo, obligatoria=False):
        datos = {'apk': archivo, 'notas': 'Mejoras'}
        if obligatoria:
            datos['obligatoria'] = 'on'
        return self.client.post(f'/plataforma/juntas/{self.junta.pk}/app/', datos)

    def version(self):
        return self.client.get('/api/app/version/', {'junta': 'calvario'}).json()

    def test_subir_y_consultar_version(self):
        self.assertEqual(self.version(), {'ultima': None, 'minima': 0})
        self.subir(apk(codigo=2, nombre='1.0.1'))
        datos = self.version()
        self.assertEqual(datos['ultima']['codigo'], 2)
        self.assertEqual(datos['ultima']['url'], '/app/calvario/descargar/')
        self.assertEqual(datos['minima'], 0)

        self.subir(apk(codigo=3, nombre='1.0.2'), obligatoria=True)
        self.subir(apk(codigo=4, nombre='1.0.3'))
        datos = self.version()
        self.assertEqual((datos['ultima']['codigo'], datos['minima']), (4, 3))

    def test_no_acepta_apk_de_otra_junta_ni_version_repetida(self):
        self.subir(apk(paquete='com.example.agua_juntas.otra'))
        self.assertFalse(VersionApp.objects.exists())
        self.subir(apk(codigo=2))
        self.subir(apk(codigo=2))
        self.subir(apk(codigo=1))
        self.assertEqual(VersionApp.objects.count(), 1)

    def test_descarga_publica(self):
        self.assertEqual(self.client.get('/app/calvario/descargar/').status_code, 404)
        self.subir(apk(codigo=5))
        self.client.logout()
        r = self.client.get('/app/calvario/descargar/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/vnd.android.package-archive')
        self.assertIn('calvario.apk', r['Content-Disposition'])

    def test_consulta_de_version_ignora_un_token_vencido(self):
        self.client.logout()
        r = self.client.get('/api/app/version/', {'junta': 'calvario'}, HTTP_AUTHORIZATION='Bearer vencido')
        self.assertEqual(r.status_code, 200)

    def test_guarda_solo_los_ultimos_apks(self):
        for codigo in range(2, 7):
            self.subir(apk(codigo=codigo))
        con_archivo = [v.codigo for v in VersionApp.objects.all() if v.apk]
        self.assertEqual(con_archivo, [6, 5, 4])

    def test_hacer_obligatoria(self):
        self.subir(apk(codigo=2))
        v = VersionApp.objects.get()
        self.client.post(f'/plataforma/juntas/{self.junta.pk}/app/{v.pk}/obligatoria/')
        self.assertEqual(self.version()['minima'], 2)

    def test_solo_el_dueno(self):
        teso = Usuario.objects.create_user('teso_app', password='x', rol='tesorero', junta=self.junta)
        self.client.force_login(teso)
        self.subir(apk())
        self.assertFalse(VersionApp.objects.exists())
