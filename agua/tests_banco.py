"""
Pruebas del cobro con QR del banco (pagos_banco.py), con un banco simulado:
nunca se llama al banco de verdad.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from . import cifrado, pagos_banco, tenant
from .models import BancoJunta, Cobro, Junta, Lectura, Medidor, Pago, QRBanco, Socio, Tarifa, Usuario

IMAGEN = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
NO_PAGADO = {'pagado': False}


def pagado(monto='20.00'):
    return {'pagado': True, 'pagador': 'ANA PEREZ', 'documento': '1234567', 'monto': Decimal(monto)}


def periodo_actual():
    return timezone.localdate().strftime('%Y-%m')


class BancoSimulado:
    """Reemplaza las llamadas al banco: cuenta los QR pedidos y responde lo que se le diga."""

    def __init__(self):
        self.generados = 0
        self.respuesta = NO_PAGADO

    def generar_qr(self, conf, transaccion, monto, descripcion, vence):
        self.generados += 1
        return f'QR-{self.generados}', IMAGEN

    def estado_qr(self, conf, qr_id):
        return self.respuesta


class BaseBanco(TestCase):
    def setUp(self):
        self.banco = BancoSimulado()
        for nombre in ('generar_qr', 'estado_qr'):
            parche = mock.patch(f'agua.baneco.{nombre}', side_effect=getattr(self.banco, nombre))
            parche.start()
            self.addCleanup(parche.stop)

        self.junta = Junta.objects.create(nombre='Junta Banco', slug='junta-banco', cobro_qr=Junta.COBRO_BANCO)
        BancoJunta.objects.create(junta=self.junta, usuario='usuario_banco',
                                  clave_cifrada=cifrado.cifrar('clave'), llave_cifrada=cifrado.cifrar('llave'),
                                  cuenta_cifrada=cifrado.cifrar('1234567890'))
        self.tesorero = Usuario.objects.create_user('teso_banco', password='clave123', rol='tesorero', junta=self.junta)
        self.usuario_socio = Usuario.objects.create_user(self.junta.usuario_socio('555'), password='555',
                                                         rol='socio', junta=self.junta)
        with tenant.en_junta(self.junta):
            Tarifa.objects.create(nombre='T', costo_por_cubo=Decimal('2'), cuota_fija=Decimal('20'),
                                  multa_atraso=Decimal('5'), activa=True)
            self.socio = Socio.objects.create(ci='555', nombre_completo='Ana Pérez', usuario=self.usuario_socio)
            self.medidor = Medidor.objects.create(socio=self.socio, numero_medidor='M-1')
            Lectura.objects.create(medidor=self.medidor, periodo=periodo_actual(),
                                   lectura_anterior=Decimal('0'), lectura_actual=Decimal('5'))
        self.recibo = Cobro.todos.get(socio=self.socio)
        self.api = APIClient()
        self.api.force_authenticate(self.usuario_socio)

    def url(self, accion, recibo=None):
        return f'/api/mi-cuenta/{(recibo or self.recibo).pk}/{accion}/'

    def pedir_qr(self):
        return self.api.post(self.url('qr-banco'))


class QRDelBancoTests(BaseBanco):
    def test_qr_por_el_monto_exacto_valido_hasta_medianoche(self):
        r = self.pedir_qr()
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(Decimal(r.data['monto']), Decimal('20.00'))
        self.assertEqual(r.data['qr_base64'], IMAGEN)
        qr = QRBanco.todos.get()
        self.assertEqual(qr.vence, pagos_banco.fin_del_dia())
        self.assertEqual(qr.junta, self.junta)

    def test_si_ya_hay_un_qr_vigente_no_pide_otro_al_banco(self):
        primero = self.pedir_qr().data['id']
        segundo = self.pedir_qr().data['id']
        self.assertEqual(primero, segundo)
        self.assertEqual(self.banco.generados, 1)

    def test_el_monto_incluye_los_recargos_por_atraso(self):
        with tenant.en_junta(self.junta):
            Lectura.objects.create(medidor=self.medidor, periodo='2020-01',
                                   lectura_anterior=Decimal('5'), lectura_actual=Decimal('6'))
        viejo = Cobro.todos.get(lectura__periodo='2020-01')
        r = self.pedir_qr_de(viejo)
        viejo.refresh_from_db()
        self.assertGreater(viejo.recargo_falta_pago, 0)
        self.assertEqual(Decimal(r.data['monto']), viejo.monto_total)

    def pedir_qr_de(self, recibo):
        return self.api.post(self.url('qr-banco', recibo))

    def test_el_banco_confirma_y_el_recibo_queda_cancelado(self):
        self.pedir_qr()
        self.banco.respuesta = pagado()
        r = self.api.get(self.url('estado-qr-banco'))
        self.assertTrue(r.data['pagado'])
        self.assertEqual(r.data['estado_recibo'], 'Cancelado')
        self.assertEqual(r.data['pago']['pagador'], 'ANA PEREZ')
        self.recibo.refresh_from_db()
        self.assertEqual(self.recibo.estado_pago, 'Cancelado')
        pago = Pago.todos.get(recibo=self.recibo)
        self.assertEqual((pago.metodo_pago, pago.estado, pago.monto_pagado), ('qr_banco', 'Aprobado', Decimal('20.00')))
        # La lista de recibos de la app trae el comprobante del banco.
        recibos = self.api.get('/api/socio/recibos/').data
        self.assertEqual(recibos[0]['pago_banco']['pagador'], 'ANA PEREZ')
        self.assertEqual(recibos[0]['metodo_pago'], 'qr_banco')

    def test_mientras_no_paga_sigue_esperando(self):
        self.pedir_qr()
        r = self.api.get(self.url('estado-qr-banco'))
        self.assertFalse(r.data['pagado'])
        self.assertEqual(r.data['estado'], 'esperando')
        self.recibo.refresh_from_db()
        self.assertEqual(self.recibo.estado_pago, 'Pendiente')

    def test_un_recibo_pagado_no_genera_otro_qr(self):
        self.pedir_qr()
        self.banco.respuesta = pagado()
        r = self.pedir_qr()  # antes de generar otro revisa el anterior: ya estaba pagado
        self.assertEqual(r.status_code, 400)
        self.assertIn('ya está pagado', r.data['error'])

    def test_pago_doble_queda_como_duplicado(self):
        self.pedir_qr()
        with tenant.en_junta(self.junta):  # pagó también en efectivo en oficina
            Pago.objects.create(recibo=self.recibo, monto_pagado=Decimal('20.00'), metodo_pago='efectivo')
        self.banco.respuesta = pagado()
        pagos_banco.revisar(QRBanco.todos.get(), forzar=True)
        qr = QRBanco.todos.get()
        self.assertTrue(qr.duplicado)
        self.assertIsNone(qr.pago)
        self.assertEqual(Pago.todos.filter(recibo=self.recibo).count(), 1)

    def test_qr_vencido_sin_pagar(self):
        self.pedir_qr()
        QRBanco.todos.update(vence=timezone.now() - timedelta(minutes=1))
        pagos_banco.revisar(QRBanco.todos.get(), forzar=True)
        self.assertEqual(QRBanco.todos.get().estado, QRBanco.VENCIDO)

    def test_si_paga_justo_al_vencer_igual_cuenta(self):
        self.pedir_qr()
        QRBanco.todos.update(vence=timezone.now() - timedelta(minutes=1))
        self.banco.respuesta = pagado()
        pagos_banco.revisar(QRBanco.todos.get(), forzar=True)
        self.recibo.refresh_from_db()
        self.assertEqual(self.recibo.estado_pago, 'Cancelado')

    def test_revision_en_segundo_plano_avisa_los_pagos_confirmados(self):
        self.pedir_qr()
        self.assertEqual(self.api.get('/api/mi-cuenta/revisar-pagos-banco/').data['confirmados'], [])
        self.banco.respuesta = pagado()
        QRBanco.todos.update(ultimo_chequeo=None)
        confirmados = self.api.get('/api/mi-cuenta/revisar-pagos-banco/').data['confirmados']
        self.assertEqual(len(confirmados), 1)
        self.assertEqual(confirmados[0]['id_recibo'], str(self.recibo.pk))

    def test_foto_del_comprobante_opcional_no_cambia_nada(self):
        self.pedir_qr()
        self.banco.respuesta = pagado()
        self.api.get(self.url('estado-qr-banco'))
        foto = SimpleUploadedFile('c.png', b'\x89PNG\r\n\x1a\n' + b'0' * 50, content_type='image/png')
        with mock.patch('django.core.files.storage.FileSystemStorage._save', return_value='pagos/comprobantes/c.png'):
            r = self.api.post(self.url('foto-comprobante-banco'), {'comprobante': foto}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.recibo.refresh_from_db()
        self.assertEqual(self.recibo.estado_pago, 'Cancelado')

    def test_comando_revisa_todas_las_juntas(self):
        from io import StringIO
        from django.core.management import call_command
        self.pedir_qr()
        self.banco.respuesta = pagado()
        salida = StringIO()
        call_command('revisar_pagos_banco', stdout=salida)
        self.assertIn('1 pago(s)', salida.getvalue())
        self.recibo.refresh_from_db()
        self.assertEqual(self.recibo.estado_pago, 'Cancelado')


class ModoDeCobroTests(BaseBanco):
    def test_sin_datos_del_banco_no_genera_qr(self):
        BancoJunta.objects.all().delete()
        r = self.pedir_qr()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.banco.generados, 0)

    def test_junta_manual_no_usa_el_banco(self):
        Junta.objects.filter(pk=self.junta.pk).update(cobro_qr=Junta.COBRO_MANUAL)
        self.assertEqual(self.pedir_qr().status_code, 400)
        self.assertEqual(self.banco.generados, 0)

    def test_junta_con_banco_no_recibe_comprobantes_manuales(self):
        foto = SimpleUploadedFile('c.png', b'0' * 50, content_type='image/png')
        r = self.api.post(self.url('validar-pago-ocr'), {'comprobante': foto}, format='multipart')
        self.assertEqual(r.status_code, 403)

    def test_perfil_le_dice_a_la_app_como_cobra_la_junta(self):
        r = self.api.get('/api/socio/perfil/')
        self.assertEqual(r.data['junta']['cobro_qr'], 'banco')
        self.assertEqual(r.data['junta']['nombre'], 'Junta Banco')

    def test_perfil_trae_el_agua_consumida_en_total(self):
        with tenant.en_junta(self.junta):
            Lectura.objects.create(medidor=self.medidor, periodo='2020-01',
                                   lectura_anterior=Decimal('5'), lectura_actual=Decimal('12'))
        self.assertEqual(Decimal(str(self.api.get('/api/socio/perfil/').data['consumo_total'])), Decimal('12'))

    def test_socio_de_otra_junta_no_puede_pagar_este_recibo(self):
        otra = Junta.objects.create(nombre='Otra', slug='otra', cobro_qr=Junta.COBRO_BANCO)
        intruso = Usuario.objects.create_user('otra.1', password='1', rol='socio', junta=otra)
        with tenant.en_junta(otra):
            Socio.objects.create(ci='1', nombre_completo='Intruso', usuario=intruso)
        api = APIClient()
        api.force_authenticate(intruso)
        self.assertEqual(api.post(self.url('qr-banco')).status_code, 404)


class OficinaTests(BaseBanco):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.tesorero)

    def test_tesorero_muestra_el_qr_y_ve_cuando_pagan(self):
        r = self.client.get(reverse('cobro_banco', args=[self.recibo.pk]))
        self.assertContains(r, IMAGEN)
        qr = QRBanco.todos.get()
        self.assertEqual(qr.creado_por, self.tesorero)
        self.banco.respuesta = pagado()
        estado = self.client.get(reverse('cobro_banco_estado', args=[qr.pk])).json()
        self.assertTrue(estado['pagado'])
        self.assertEqual(estado['estado_recibo'], 'Cancelado')

    def test_detalle_del_recibo_ofrece_el_qr_del_banco(self):
        r = self.client.get(reverse('cobro_detalle', args=[self.recibo.pk]))
        self.assertContains(r, reverse('cobro_banco', args=[self.recibo.pk]))

    def test_lista_de_pagos_con_banco_y_duplicados(self):
        self.client.get(reverse('cobro_banco', args=[self.recibo.pk]))
        with tenant.en_junta(self.junta):
            Pago.objects.create(recibo=self.recibo, monto_pagado=Decimal('20.00'), metodo_pago='efectivo')
        self.banco.respuesta = pagado()
        r = self.client.get(reverse('pagos_banco'))
        self.assertContains(r, 'Pagos duplicados por resolver')
        qr = QRBanco.todos.get()
        self.client.post(reverse('pago_banco_resuelto', args=[qr.pk]))
        self.assertNotContains(self.client.get(reverse('pagos_banco')), 'Pagos duplicados por resolver')

    def test_junta_manual_no_ve_la_pantalla_del_banco(self):
        Junta.objects.filter(pk=self.junta.pk).update(cobro_qr=Junta.COBRO_MANUAL)
        self.assertEqual(self.client.get(reverse('pagos_banco')).status_code, 302)


class PlataformaBancoTests(TestCase):
    def setUp(self):
        self.junta = Junta.objects.create(nombre='Junta X', slug='junta-x', cobro_qr=Junta.COBRO_BANCO)
        self.dueno = Usuario.objects.create_superuser('dueno', password='clave123')
        self.client.force_login(self.dueno)
        self.url = reverse('plataforma_junta_banco', args=[self.junta.pk])

    def test_guarda_los_datos_cifrados_y_vacio_conserva(self):
        self.client.post(self.url, {'usuario': 'u1', 'clave': 'secreta', 'llave': 'llave1',
                                    'cuenta': '123-456', 'url': 'https://banco.test/'})
        conf = BancoJunta.objects.get(junta=self.junta)
        self.assertNotIn('secreta', conf.clave_cifrada)
        self.assertEqual((conf.clave, conf.llave, conf.cuenta), ('secreta', 'llave1', '123456'))
        self.assertTrue(conf.configurado)
        # Volver a guardar sin escribir los secretos no los borra.
        self.client.post(self.url, {'usuario': 'u2', 'url': 'https://banco.test/'})
        conf.refresh_from_db()
        self.assertEqual((conf.usuario, conf.clave), ('u2', 'secreta'))
        # La pantalla nunca muestra los secretos.
        self.assertNotContains(self.client.get(self.url), 'secreta')

    def test_probar_conexion(self):
        with mock.patch('agua.baneco.probar', return_value='Conexión correcta') as probar:
            self.client.post(self.url, {'usuario': 'u1', 'clave': 'c', 'llave': 'l', 'cuenta': '1',
                                        'url': 'https://banco.test/', 'probar': '1'})
        probar.assert_called_once()

    def test_un_administrador_de_junta_no_entra(self):
        admin = Usuario.objects.create_user('admin_x', password='clave123', rol='admin', junta=self.junta)
        self.client.force_login(admin)
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertFalse(BancoJunta.objects.exists())
