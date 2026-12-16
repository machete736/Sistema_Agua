"""Pruebas del backup con fotos (respaldo_fotos.py)."""
import io
import os
import shutil
import tempfile
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from . import tenant
from .tests_saas import BaseSaaS

MEDIA_PRUEBA = tempfile.mkdtemp(prefix='media_prueba_')


@override_settings(MEDIA_ROOT=MEDIA_PRUEBA)
class RespaldoConFotosTests(BaseSaaS):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_PRUEBA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.poner_foto(self.socio_a, 'foto_de_ana.jpg', b'foto A')
        self.poner_foto(self.socio_b, 'foto_de_beto.jpg', b'foto B')

    def poner_foto(self, socio, nombre, contenido):
        with tenant.en_junta(socio.junta):
            socio.foto = SimpleUploadedFile(nombre, contenido, content_type='image/jpeg')
            socio.save()

    def bajar(self, **extra):
        self.client.force_login(self.admin_a)
        r = self.client.post(reverse('backup_excel'), {'password_confirmacion': 'clave123', **extra})
        self.assertEqual(r.status_code, 200)
        return r

    def test_zip_con_el_excel_y_solo_las_fotos_de_su_junta(self):
        r = self.bajar(incluir_fotos='1')
        self.assertEqual(r['Content-Type'], 'application/zip')
        zf = zipfile.ZipFile(io.BytesIO(b''.join(r.streaming_content)))
        nombres = zf.namelist()
        self.assertTrue(any(n.endswith('.xlsx') for n in nombres))
        fotos = [n for n in nombres if n.startswith('fotos/')]
        self.assertEqual(len(fotos), 1)
        self.assertIn('foto_de_ana', fotos[0])
        self.assertEqual(zf.read(fotos[0]), b'foto A')
        self.assertFalse(any('beto' in n for n in nombres))  # nunca fotos de otra junta

    def test_foto_borrada_del_servidor_queda_anotada(self):
        os.remove(self.socio_a.foto.path)
        r = self.bajar(incluir_fotos='1')
        zf = zipfile.ZipFile(io.BytesIO(b''.join(r.streaming_content)))
        self.assertIn('foto_de_ana', zf.read('fotos/FALTAN.txt').decode())

    def test_sin_marcar_sigue_bajando_solo_el_excel(self):
        r = self.bajar()
        self.assertIn('spreadsheetml', r['Content-Type'])
