"""
Revisa con el banco los QR que siguen esperando el pago, de todas las juntas
que cobran con banco. La app y el panel ya revisan solos; esto es por si un
socio pagó y nadie volvió a abrir nada (se puede correr con un cron, por
ejemplo cada 15 minutos).
"""
from django.core.management.base import BaseCommand

from agua.models import Junta, QRBanco, QRBancoMulta
from agua.pagos_banco import revisar_pendientes


class Command(BaseCommand):
    help = 'Confirma con el banco los pagos con QR que siguen esperando.'

    def handle(self, *args, **options):
        total = 0
        for junta in Junta.objects.filter(activa=True, cobro_qr=Junta.COBRO_BANCO):
            pagados = revisar_pendientes(QRBanco.todos.filter(junta=junta), maximo=200)
            total += len(pagados)
            for qr in pagados:
                self.stdout.write(f'{junta.slug}: recibo {qr.recibo.numero_recibo} pagado (Bs {qr.monto_pagado}).')
            multas = revisar_pendientes(QRBancoMulta.todos.filter(junta=junta), maximo=200)
            total += len(multas)
            for qr in multas:
                self.stdout.write(f'{junta.slug}: multa de asistencia {qr.multa_id} pagada (Bs {qr.monto_pagado}).')
        self.stdout.write(self.style.SUCCESS(f'Listo: {total} pago(s) confirmados.'))
