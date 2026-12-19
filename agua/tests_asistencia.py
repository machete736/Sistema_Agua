"""Pruebas del control de asistencia (views_asistencia.py y los modelos de asistencia)."""
import io
import json
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from . import tenant
from .models import (Asistencia, Cobro, EventoAsistencia, IngresoExtra, Junta, Lectura, Medidor,
                     MultaAsistencia, Socio, Tarifa, Usuario)


def foto():
    buffer = io.BytesIO()
    Image.new('RGB', (1200, 900), 'blue').save(buffer, format='JPEG')
    return SimpleUploadedFile('foto.jpg', buffer.getvalue(), content_type='image/jpeg')


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class BaseAsistencia(TestCase):
    multas_en = Junta.MULTAS_EN_RECIBO

    def setUp(self):
        self.junta = Junta.objects.create(nombre='Calvario', slug='calvario-test', asistencia=True,
                                          asis_multa_falta=Decimal('20'), asis_multa_atraso=Decimal('5'),
                                          asis_multas_en=self.multas_en)
        self.tesorero = Usuario.objects.create_user('teso_asis', password='x', rol='tesorero', junta=self.junta)
        with tenant.en_junta(self.junta):
            Tarifa.objects.create(nombre='T', costo_por_cubo=Decimal('1'), cuota_fija=Decimal('10'), activa=True)
            self.ana = Socio.objects.create(ci='111', nombre_completo='Ana Mamani')
            self.beto = Socio.objects.create(ci='222', nombre_completo='Beto Quispe')
            self.carla = Socio.objects.create(ci='333', nombre_completo='Carla Flores')
            Socio.objects.create(ci='444', nombre_completo='Retirado', estado='RETIRADO')
        self.client.force_login(self.tesorero)

    def crear_evento(self, empezo_hace_min=5, **extra):
        inicio = timezone.localtime() - timedelta(minutes=empezo_hace_min)
        datos = {'tipo': 'reunion', 'titulo': 'Asamblea', 'fecha': inicio.strftime('%Y-%m-%d'),
                 'hora_inicio': inicio.strftime('%H:%M'), 'tolerancia': '15',
                 'multa_falta': '20', 'multa_atraso': '5', 'multas_en': self.multas_en}
        datos.update(extra)
        r = self.client.post(reverse('asistencia_evento_crear'), datos)
        self.assertEqual(r.status_code, 302)
        return EventoAsistencia.todos.latest('pk')

    def marcar(self, evento, tipo='entrada', **datos):
        r = self.client.post(reverse('asistencia_marcar', args=[evento.pk]),
                             json.dumps(dict(datos, tipo=tipo)), content_type='application/json')
        self.assertEqual(r.status_code, 200)
        return r.json()

    def cerrar(self, evento, **decisiones):
        return self.client.post(reverse('asistencia_cerrar', args=[evento.pk]), decisiones)


class AsistenciaTests(BaseAsistencia):
    def test_escanear_entrada_y_salida(self):
        evento = self.crear_evento()
        r = self.marcar(evento, codigo=self.ana.codigo_qr())
        self.assertTrue(r['ok'])
        self.assertEqual(r['accion'], 'entrada')
        self.assertEqual(r['socio']['nombre'], 'Ana Mamani')
        asistencia = Asistencia.todos.get(socio=self.ana)
        self.assertEqual(asistencia.estado, Asistencia.PRESENTE)
        self.assertEqual(asistencia.junta, self.junta)

        # Salida enseguida: se toma como el mismo carnet leído dos veces.
        self.assertFalse(self.marcar(evento, 'salida', codigo=self.ana.codigo_qr())['ok'])
        Asistencia.todos.filter(pk=asistencia.pk).update(entrada=timezone.now() - timedelta(minutes=30))
        r = self.marcar(evento, 'salida', codigo=self.ana.codigo_qr())
        self.assertEqual(r['accion'], 'salida')
        self.assertIsNotNone(Asistencia.todos.get(pk=asistencia.pk).salida)

    def test_entrada_repetida_no_cambia_la_hora(self):
        evento = self.crear_evento()
        self.marcar(evento, codigo=self.ana.codigo_qr())
        primera = Asistencia.todos.get(socio=self.ana).entrada
        r = self.marcar(evento, codigo=self.ana.codigo_qr())
        self.assertTrue(r['repetido'])
        self.assertEqual(Asistencia.todos.get(socio=self.ana).entrada, primera)

    def test_despues_de_la_tolerancia_es_atraso(self):
        evento = self.crear_evento(empezo_hace_min=40)
        r = self.marcar(evento, codigo=self.ana.codigo_qr())
        self.assertEqual(r['estado'], Asistencia.ATRASO)

    def test_qr_desconocido_o_anulado(self):
        evento = self.crear_evento()
        viejo = self.ana.codigo_qr()
        self.ana.codigo_qr(nuevo=True)
        self.assertFalse(self.marcar(evento, codigo=viejo)['ok'])
        self.assertFalse(self.marcar(evento, codigo='CUALQUIER-COSA')['ok'])
        self.assertFalse(Asistencia.todos.exists())

    def test_qr_de_otra_junta_no_sirve(self):
        otra = Junta.objects.create(nombre='Otra', slug='otra-asis', asistencia=True)
        with tenant.en_junta(otra):
            ajeno = Socio.objects.create(ci='999', nombre_completo='Ajeno')
        evento = self.crear_evento()
        self.assertFalse(self.marcar(evento, codigo=ajeno.codigo_qr())['ok'])

    def test_marcar_a_mano(self):
        evento = self.crear_evento()
        r = self.marcar(evento, socio=str(self.beto.pk))
        self.assertTrue(r['ok'])
        self.assertTrue(Asistencia.todos.get(socio=self.beto).manual)

    def test_buscar_socio(self):
        evento = self.crear_evento()
        r = self.client.get(reverse('asistencia_buscar', args=[evento.pk]), {'q': 'beto'})
        self.assertEqual([s['nombre'] for s in r.json()['socios']], ['Beto Quispe'])

    def test_cerrar_crea_faltas_y_multas_en_el_proximo_recibo(self):
        evento = self.crear_evento()
        self.marcar(evento, codigo=self.ana.codigo_qr())               # vino y no marcó salida
        Asistencia.todos.create(evento=evento, socio=self.beto, entrada=timezone.now(),
                                estado=Asistencia.ATRASO)                # llegó tarde
        ana = Asistencia.todos.get(socio=self.ana)
        self.cerrar(evento, **{f'sin_salida_{ana.pk}': 'cuenta'})

        evento.refresh_from_db()
        self.assertEqual(evento.estado, EventoAsistencia.CERRADO)
        self.assertEqual(Asistencia.todos.get(socio=self.carla).estado, Asistencia.FALTA)
        self.assertFalse(Asistencia.todos.filter(socio__estado='RETIRADO').exists())
        multas = {m.socio_id: m for m in MultaAsistencia.todos.all()}
        self.assertEqual(set(multas), {self.beto.pk, self.carla.pk})
        self.assertEqual(multas[self.carla.pk].monto, Decimal('20'))
        self.assertEqual(multas[self.beto.pk].monto, Decimal('5'))

        # El próximo recibo de Carla trae la multa sumada.
        with tenant.en_junta(self.junta):
            medidor = Medidor.objects.create(socio=self.carla, numero_medidor='M-9')
            Lectura.objects.create(medidor=medidor, periodo=timezone.localdate().strftime('%Y-%m'),
                                   lectura_anterior=Decimal('0'), lectura_actual=Decimal('3'))
        recibo = Cobro.todos.get(socio=self.carla)
        self.assertEqual(recibo.multas_asistencia, Decimal('20'))
        self.assertEqual(recibo.monto_total, Decimal('30'))
        multa = MultaAsistencia.todos.get(socio=self.carla)
        self.assertEqual((multa.estado, multa.recibo_id), (MultaAsistencia.EN_RECIBO, recibo.pk))

        # Justificar después: se anula la multa y se resta del recibo.
        self.client.post(reverse('asistencia_justificar', args=[evento.pk]),
                         {'socio': str(self.carla.pk), 'motivo': 'Enferma'})
        recibo.refresh_from_db()
        self.assertEqual(recibo.multas_asistencia, Decimal('0'))
        self.assertEqual(recibo.monto_total, Decimal('10'))
        self.assertEqual(MultaAsistencia.todos.get(socio=self.carla).estado, MultaAsistencia.ANULADA)

    def test_sin_salida_puede_no_contar(self):
        evento = self.crear_evento()
        self.marcar(evento, codigo=self.ana.codigo_qr())
        ana = Asistencia.todos.get(socio=self.ana)
        self.cerrar(evento, **{f'sin_salida_{ana.pk}': 'falta'})
        ana.refresh_from_db()
        self.assertEqual(ana.estado, Asistencia.FALTA)
        self.assertEqual(MultaAsistencia.todos.get(socio=self.ana).motivo, MultaAsistencia.FALTA)

    def test_justificado_antes_de_cerrar_no_paga(self):
        evento = self.crear_evento()
        self.client.post(reverse('asistencia_justificar', args=[evento.pk]),
                         {'socio': str(self.ana.pk), 'motivo': 'De viaje'})
        self.cerrar(evento)
        self.assertEqual(Asistencia.todos.get(socio=self.ana).estado, Asistencia.JUSTIFICADO)
        self.assertFalse(MultaAsistencia.todos.filter(socio=self.ana).exists())

    def test_evento_cerrado_no_acepta_escaneos(self):
        evento = self.crear_evento()
        self.cerrar(evento)
        self.assertFalse(self.marcar(evento, codigo=self.ana.codigo_qr())['ok'])

    def test_multa_en_recibo_pagado_no_se_anula(self):
        evento = self.crear_evento()
        self.cerrar(evento)
        with tenant.en_junta(self.junta):
            medidor = Medidor.objects.create(socio=self.ana, numero_medidor='M-1')
            Lectura.objects.create(medidor=medidor, periodo=timezone.localdate().strftime('%Y-%m'),
                                   lectura_anterior=Decimal('0'), lectura_actual=Decimal('1'))
        Cobro.todos.filter(socio=self.ana).update(estado_pago='Cancelado')
        multa = MultaAsistencia.todos.get(socio=self.ana)
        self.client.post(reverse('asistencia_multa_anular', args=[multa.pk]), {'motivo': 'x'})
        self.assertEqual(MultaAsistencia.todos.get(pk=multa.pk).estado, MultaAsistencia.EN_RECIBO)


class MultasAparteTests(BaseAsistencia):
    multas_en = Junta.MULTAS_APARTE

    def test_cobrar_multa_aparte_queda_como_ingreso_extra(self):
        evento = self.crear_evento()
        self.cerrar(evento)
        multa = MultaAsistencia.todos.get(socio=self.ana)
        self.assertEqual(multa.destino, Junta.MULTAS_APARTE)
        self.client.post(reverse('asistencia_multa_cobrar', args=[multa.pk]))
        multa.refresh_from_db()
        self.assertEqual(multa.estado, MultaAsistencia.PAGADA)
        ingreso = IngresoExtra.todos.get(pk=multa.ingreso_id)
        self.assertEqual(ingreso.monto, Decimal('20'))
        self.assertEqual(ingreso.categoria.nombre, 'Multas de asistencia')
        self.assertEqual(ingreso.junta, self.junta)

        # Un recibo nuevo no la suma: se cobra aparte.
        with tenant.en_junta(self.junta):
            medidor = Medidor.objects.create(socio=self.beto, numero_medidor='M-2')
            Lectura.objects.create(medidor=medidor, periodo=timezone.localdate().strftime('%Y-%m'),
                                   lectura_anterior=Decimal('0'), lectura_actual=Decimal('1'))
        self.assertEqual(Cobro.todos.get(socio=self.beto).multas_asistencia, Decimal('0'))


class FotosYPermisosTests(BaseAsistencia):
    def test_tesorero_sube_foto_achicada(self):
        self.client.post(reverse('asistencia_foto_subir', args=[self.ana.pk]), {'foto': foto()})
        self.ana.refresh_from_db()
        self.assertTrue(self.ana.foto)
        with Image.open(self.ana.foto.path) as imagen:
            self.assertLessEqual(max(imagen.size), 600)

    def test_aprobar_foto_que_subio_el_socio(self):
        Socio.todos.filter(pk=self.ana.pk).update(foto_pendiente='socios/fotos_pendientes/x.jpg',
                                                  foto_pendiente_en=timezone.now())
        self.client.post(reverse('asistencia_foto_revisar', args=[self.ana.pk]), {'accion': 'aprobar'})
        self.ana.refresh_from_db()
        self.assertEqual(self.ana.foto.name, 'socios/fotos_pendientes/x.jpg')
        self.assertFalse(self.ana.foto_pendiente)

    def test_carnets(self):
        r = self.client.get(reverse('asistencia_carnets'))
        self.assertContains(r, 'Ana Mamani')
        self.assertContains(r, Socio.todos.get(pk=self.ana.pk).codigo_asistencia)

    def test_un_carnet_por_medidor_con_manzano_y_parcela(self):
        with tenant.en_junta(self.junta):
            Medidor.objects.create(socio=self.ana, numero_medidor='M-10', manzano='12', parcela='4')
            Medidor.objects.create(socio=self.ana, numero_medidor='M-11', manzano='12', parcela='5')
            Medidor.objects.create(socio=self.ana, numero_medidor='M-99', estado='Dado de baja')
        r = self.client.get(reverse('asistencia_carnets') + f'?socio={self.ana.pk}')
        self.assertEqual(len(r.context['carnets']), 2)
        self.assertContains(r, 'Medidor Nº: <strong>M-10</strong>')
        self.assertContains(r, 'Mz. 12 · Parcela 5')
        self.assertNotContains(r, 'M-99')
        self.assertContains(r, 'CI: <strong>111</strong>')
        codigo = Socio.todos.get(pk=self.ana.pk).codigo_asistencia
        self.assertContains(r, f'data-codigo="{codigo}"', count=2)  # el mismo QR en los dos
        r = self.client.get(reverse('asistencia_carnets') + f'?socio={self.beto.pk}')
        self.assertEqual(len(r.context['carnets']), 1)  # sin medidor: un carnet igual

    def test_pantallas_abren(self):
        evento = self.crear_evento()
        for nombre, args in [('asistencia_eventos', []), ('asistencia_evento', [evento.pk]),
                             ('asistencia_escanear', [evento.pk]), ('asistencia_cerrar', [evento.pk]),
                             ('asistencia_multas', []), ('asistencia_fotos', []),
                             ('asistencia_evento_editar', [evento.pk])]:
            self.assertEqual(self.client.get(reverse(nombre, args=args)).status_code, 200, nombre)

    def test_ajustes_solo_admin(self):
        self.assertEqual(self.client.get(reverse('asistencia_ajustes')).status_code, 302)
        admin = Usuario.objects.create_user('admin_asis', password='x', rol='admin', junta=self.junta)
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse('asistencia_ajustes')).status_code, 200)

    def test_junta_sin_asistencia_no_entra(self):
        Junta.objects.filter(pk=self.junta.pk).update(asistencia=False)
        r = self.client.get(reverse('asistencia_eventos'))
        self.assertEqual(r.status_code, 302)


# =============================================================
# API de la app de las juntas
# =============================================================
from unittest import mock  # noqa: E402

from rest_framework.test import APIClient  # noqa: E402

from . import cifrado  # noqa: E402
from .models import BancoJunta, QRBancoMulta  # noqa: E402
from .tests_banco import BancoSimulado, pagado  # noqa: E402


class APIAsistenciaTests(BaseAsistencia):
    multas_en = Junta.MULTAS_APARTE

    def setUp(self):
        super().setUp()
        self.banco = BancoSimulado()
        for nombre in ('generar_qr', 'estado_qr'):
            parche = mock.patch(f'agua.baneco.{nombre}', side_effect=getattr(self.banco, nombre))
            parche.start()
            self.addCleanup(parche.stop)
        Junta.objects.filter(pk=self.junta.pk).update(cobro_qr=Junta.COBRO_BANCO)
        BancoJunta.objects.create(junta=self.junta, usuario='u', clave_cifrada=cifrado.cifrar('c'),
                                  llave_cifrada=cifrado.cifrar('l'), cuenta_cifrada=cifrado.cifrar('123'))
        self.usuario_ana = Usuario.objects.create_user('calvario-test.111', password='x', rol='socio', junta=self.junta)
        Socio.todos.filter(pk=self.ana.pk).update(usuario=self.usuario_ana)
        self.api = APIClient()
        self.api.force_authenticate(self.usuario_ana)

    def test_carnet_historial_y_multas(self):
        evento = self.crear_evento()
        self.cerrar(evento)
        r = self.api.get('/api/socio/asistencia/')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['codigo_qr'], Socio.todos.get(pk=self.ana.pk).codigo_asistencia)
        self.assertEqual(r.data['historial'][0]['estado'], 'falta')
        self.assertEqual(r.data['multas'][0]['monto'], '20.00')
        self.assertTrue(r.data['multas'][0]['se_paga_aparte'])
        self.assertEqual(r.data['multas_por_pagar_aparte'], '20.00')
        self.assertTrue(self.api.get('/api/socio/perfil/').data['junta']['asistencia'])

    def test_junta_sin_asistencia(self):
        Junta.objects.filter(pk=self.junta.pk).update(asistencia=False)
        self.assertEqual(self.api.get('/api/socio/asistencia/').status_code, 403)

    def test_socio_sube_foto_pendiente(self):
        r = self.api.post('/api/socio/asistencia/foto/', {'foto': foto()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        ana = Socio.todos.get(pk=self.ana.pk)
        self.assertTrue(ana.foto_pendiente)
        self.assertFalse(ana.foto)

    def test_foto_verificada_por_la_app_queda_en_el_carnet(self):
        buffer = io.BytesIO()
        Image.new('RGB', (900, 1200), (150, 130, 120)).save(buffer, format='JPEG')
        r = self.api.post('/api/socio/asistencia/foto/',
                          {'foto': SimpleUploadedFile('f.jpg', buffer.getvalue()), 'verificada': '1'}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data['aprobada'])
        ana = Socio.todos.get(pk=self.ana.pk)
        self.assertTrue(ana.foto)
        self.assertFalse(ana.foto_pendiente)
        self.assertIn(ana.foto.name.split('/')[-1], r.data['foto_url'])

    def test_foto_verificada_oscura_o_chica_se_rechaza(self):
        for color, lado, texto in [((10, 10, 10), 900, 'oscura'), ((250, 250, 250), 900, 'demasiada luz'),
                                   ((150, 130, 120), 200, 'chica')]:
            buffer = io.BytesIO()
            Image.new('RGB', (lado, lado), color).save(buffer, format='JPEG')
            r = self.api.post('/api/socio/asistencia/foto/',
                              {'foto': SimpleUploadedFile('f.jpg', buffer.getvalue()), 'verificada': '1'}, format='multipart')
            self.assertEqual(r.status_code, 400, texto)
            self.assertIn(texto, r.data['error'])
        self.assertFalse(Socio.todos.get(pk=self.ana.pk).foto)

    def test_perfil_trae_el_consumo_total(self):
        self.assertIn('consumo_total', self.api.get('/api/socio/perfil/').data)

    def test_pagar_multa_con_qr_del_banco(self):
        evento = self.crear_evento()
        self.cerrar(evento)
        multa = MultaAsistencia.todos.get(socio=self.ana)
        r = self.api.post(f'/api/socio/asistencia/multas/{multa.pk}/qr-banco/')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['monto'], '20.00')
        # El mismo QR mientras siga vigente.
        self.assertEqual(self.api.post(f'/api/socio/asistencia/multas/{multa.pk}/qr-banco/').data['id'], r.data['id'])
        self.assertEqual(self.banco.generados, 1)

        self.banco.respuesta = pagado('20.00')
        QRBancoMulta.todos.update(ultimo_chequeo=None)  # como si ya pasaran los 3 s entre preguntas
        r = self.api.get(f'/api/socio/asistencia/multas/{multa.pk}/estado-qr-banco/')
        self.assertTrue(r.data['pagado'])
        multa.refresh_from_db()
        self.assertEqual((multa.estado, multa.metodo_pago), (MultaAsistencia.PAGADA, 'qr_banco'))
        ingreso = IngresoExtra.todos.get(pk=multa.ingreso_id)
        self.assertEqual((ingreso.monto, ingreso.metodo, ingreso.junta_id), (Decimal('20.00'), 'qr', self.junta.pk))
        self.assertEqual(len(self.api.get('/api/socio/asistencia/revisar-pagos/').data['confirmados']), 1)
        self.assertEqual(self.api.post(f'/api/socio/asistencia/multas/{multa.pk}/qr-banco/').status_code, 400)

    def test_pago_del_banco_de_multa_ya_cobrada_es_duplicado(self):
        evento = self.crear_evento()
        self.cerrar(evento)
        multa = MultaAsistencia.todos.get(socio=self.ana)
        self.api.post(f'/api/socio/asistencia/multas/{multa.pk}/qr-banco/')
        self.client.post(reverse('asistencia_multa_cobrar', args=[multa.pk]))  # pagó en efectivo
        self.banco.respuesta = pagado('20.00')
        QRBancoMulta.todos.update(ultimo_chequeo=None)
        self.api.get(f'/api/socio/asistencia/multas/{multa.pk}/estado-qr-banco/')
        self.assertTrue(QRBancoMulta.todos.get().duplicado)
        self.assertEqual(IngresoExtra.todos.filter(categoria__nombre='Multas de asistencia').count(), 1)

    def test_multa_de_otro_socio_no(self):
        evento = self.crear_evento()
        self.cerrar(evento)
        ajena = MultaAsistencia.todos.get(socio=self.beto)
        self.assertEqual(self.api.post(f'/api/socio/asistencia/multas/{ajena.pk}/qr-banco/').status_code, 404)
