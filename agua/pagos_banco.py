"""
Cobro de recibos con QR del banco (juntas con cobro_qr = 'banco').

1. `qr_para_recibo`: el socio (desde la app) o el tesorero (en oficina) pide
   el QR de un recibo. Se le pide al banco un QR de un solo uso por lo que
   falta pagar de ese recibo (consumo + recargos + reconexión, lo mismo que
   muestra el sistema), válido hasta la medianoche.
2. `revisar`: se le pregunta al banco si ya se pagó. Mientras la pantalla de
   pago está abierta se pregunta cada pocos segundos; la app además revisa
   cada 15 minutos en segundo plano, y el comando `revisar_pagos_banco` puede
   correr desde un cron.
3. Cuando el banco confirma, se registra el pago ("QR del banco", aprobado) y
   el recibo queda Cancelado solo, sin revisión del tesorero. Si el recibo ya
   estaba pagado (por ejemplo, en efectivo), no se registra otro pago: queda
   marcado como "pago duplicado" para que la junta lo arregle.

El QR no se anula nunca: si se paga, el pago cuenta.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from . import baneco
from .models import (BancoJunta, CategoriaIngreso, Cobro, IngresoExtra, Junta, MultaAsistencia, Pago,
                     QRBanco, QRBancoMulta)

CADA = timedelta(seconds=3)  # no se le pregunta al banco más seguido que esto por cada QR


class QRError(Exception):
    """No se pudo generar el QR (mensaje para mostrar al socio o al tesorero)."""


def banco_de(junta):
    """Los datos del banco de la junta, si cobra con banco y están completos."""
    if not junta.tiene('qr_banco'):
        return None
    conf = BancoJunta.objects.filter(junta=junta).first()
    return conf if conf and conf.configurado else None


def fin_del_dia(ahora=None):
    """La medianoche de hoy (hora de Bolivia): hasta ahí vale el QR."""
    hoy = timezone.localtime(ahora or timezone.now()).date()
    return timezone.make_aware(datetime.combine(hoy + timedelta(days=1), time.min))


def saldo(recibo):
    """Lo que falta pagar del recibo (por si ya pagó una parte en oficina)."""
    return max(recibo.monto_total - recibo.total_pagado_aprobado(), Decimal('0.00'))


def _actualizar_montos(recibo):
    """Suma los recargos y la reconexión que correspondan hoy, para cobrar el monto al día."""
    recibo.aplicar_recargo_automatico()
    if recibo.lectura_id:
        Cobro.aplicar_reconexion_automatica(recibo.lectura.medidor_id)
    recibo.refresh_from_db()


def qr_para_recibo(recibo, usuario=None, ahora=None):
    """El QR del banco para pagar este recibo: el que ya está vigente por el mismo monto, o uno nuevo."""
    ahora = ahora or timezone.now()
    conf = banco_de(recibo.junta)
    if conf is None:
        raise QRError('El pago con QR del banco todavía no está habilitado en tu junta. Paga en oficina.')

    # Antes de generar otro, ver si alguno de los QR de este recibo ya se pagó.
    for anterior in QRBanco.todos.filter(recibo=recibo, estado=QRBanco.ESPERANDO):
        revisar(anterior, ahora)

    _actualizar_montos(recibo)
    if recibo.estado_pago == 'Cancelado':
        raise QRError('Este recibo ya está pagado.')
    if recibo.estado_pago == 'En Revision':
        raise QRError('Este recibo tiene un comprobante en revisión; espera a que la junta lo revise.')
    monto = saldo(recibo)
    if monto <= 0:
        raise QRError('Este recibo no tiene saldo por pagar.')

    vigente = QRBanco.todos.filter(recibo=recibo, estado=QRBanco.ESPERANDO, monto=monto,
                                   vence__gt=ahora).exclude(imagen='').first()
    if vigente:
        return vigente

    qr = QRBanco.todos.create(junta_id=recibo.junta_id, recibo=recibo, monto=monto, creado=ahora,
                              vence=fin_del_dia(ahora), creado_por=usuario)
    qr.transaccion = f'AG{recibo.junta_id}-{recibo.numero_recibo}-{qr.pk}'
    periodo = recibo.lectura.periodo if recibo.lectura_id else ''
    descripcion = f'Agua recibo {recibo.numero_recibo} {periodo}'.strip()
    try:
        qr.qr_id, qr.imagen = baneco.generar_qr(conf, qr.transaccion, monto, descripcion,
                                                timezone.localtime(ahora).date())
    except baneco.BancoError as e:
        qr.delete()
        BancoJunta.objects.filter(pk=conf.pk).update(ultimo_error=str(e)[:300])
        raise QRError(f'{e} Intenta de nuevo en unos minutos o paga en oficina.') from e
    qr.save(update_fields=['transaccion', 'qr_id', 'imagen'])
    return qr


def qr_para_multa(multa, usuario=None, ahora=None):
    """El QR del banco para pagar una multa de asistencia que se cobra aparte."""
    ahora = ahora or timezone.now()
    conf = banco_de(multa.junta)
    if conf is None:
        raise QRError('El pago con QR del banco todavía no está habilitado en tu junta. Paga en oficina.')
    for anterior in QRBancoMulta.todos.filter(multa=multa, estado=QRBancoMulta.ESPERANDO):
        revisar(anterior, ahora)
    multa.refresh_from_db()
    if multa.estado == MultaAsistencia.PAGADA:
        raise QRError('Esta multa ya está pagada.')
    if multa.estado != MultaAsistencia.PENDIENTE or multa.destino != Junta.MULTAS_APARTE:
        raise QRError('Esta multa no se paga aparte.')

    vigente = QRBancoMulta.todos.filter(multa=multa, estado=QRBancoMulta.ESPERANDO, monto=multa.monto,
                                        vence__gt=ahora).exclude(imagen='').first()
    if vigente:
        return vigente

    qr = QRBancoMulta.todos.create(junta_id=multa.junta_id, multa=multa, monto=multa.monto, creado=ahora,
                                   vence=fin_del_dia(ahora), creado_por=usuario)
    qr.transaccion = f'AM{multa.junta_id}-{multa.pk}-{qr.pk}'
    descripcion = f'Multa {multa.get_motivo_display().lower()} {multa.evento.fecha:%d/%m/%Y}'
    try:
        qr.qr_id, qr.imagen = baneco.generar_qr(conf, qr.transaccion, multa.monto, descripcion,
                                                timezone.localtime(ahora).date())
    except baneco.BancoError as e:
        qr.delete()
        BancoJunta.objects.filter(pk=conf.pk).update(ultimo_error=str(e)[:300])
        raise QRError(f'{e} Intenta de nuevo en unos minutos o paga en oficina.') from e
    qr.save(update_fields=['transaccion', 'qr_id', 'imagen'])
    return qr


def _completar_multa(qr):
    """La multa queda pagada y entra como ingreso extra (o el QR queda duplicado)."""
    multa = MultaAsistencia.todos.select_for_update().select_related('socio', 'evento').get(pk=qr.multa_id)
    if multa.estado in (MultaAsistencia.PAGADA, MultaAsistencia.ANULADA):
        qr.duplicado = True
    else:
        categoria, _ = CategoriaIngreso.todos.get_or_create(junta_id=multa.junta_id, nombre='Multas de asistencia')
        multa.ingreso = IngresoExtra.todos.create(
            junta_id=multa.junta_id, categoria=categoria, descripcion=f'{multa.descripcion} (QR del banco)'[:255],
            recibido_de=multa.socio.nombre_completo, metodo='qr', monto=qr.monto_pagado)
        multa.estado = MultaAsistencia.PAGADA
        multa.pagada_en = qr.confirmado_en
        multa.metodo_pago = 'qr_banco'
        multa.save()
    qr.save()


def _completar(qr, pagado, ahora):
    """El banco dice que está pagado: registra el pago (o lo marca duplicado). Dentro de una transacción."""
    qr.estado, qr.confirmado_en = QRBanco.PAGADO, ahora
    qr.pagador = (pagado.get('pagador') or '')[:150]
    qr.documento_pagador = (pagado.get('documento') or '')[:40]
    monto = pagado.get('monto') or Decimal('0')
    qr.monto_pagado = monto if monto > 0 else qr.monto
    if isinstance(qr, QRBancoMulta):
        return _completar_multa(qr)

    recibo = Cobro.todos.select_for_update().get(pk=qr.recibo_id)
    if recibo.estado_pago == 'Cancelado':
        qr.duplicado = True
    else:
        # Pago.save() recalcula el estado del recibo: si cubre el total, queda Cancelado.
        qr.pago = Pago.todos.create(
            junta_id=recibo.junta_id, recibo=recibo, monto_pagado=qr.monto_pagado,
            metodo_pago='qr_banco', estado='Aprobado', nro_transaccion=qr.transaccion,
            fecha_revision=ahora)
    qr.save()


def revisar(qr, ahora=None, forzar=False):
    """
    Le pregunta al banco cómo va el QR (como mucho cada 3 segundos) y lo da
    por pagado o por vencido. Devuelve (qr actualizado, mensaje de error del
    banco o '').
    """
    ahora = ahora or timezone.now()
    if qr.estado != QRBanco.ESPERANDO:
        return qr, ''
    if not forzar and qr.ultimo_chequeo and ahora - qr.ultimo_chequeo < CADA:
        return qr, ''
    conf = BancoJunta.objects.filter(junta_id=qr.junta_id).first()
    if conf is None or not conf.configurado:
        return qr, 'Falta configurar los datos del banco de la junta.'

    with transaction.atomic():
        qr = type(qr).todos.select_for_update().get(pk=qr.pk)
        if qr.estado != QRBanco.ESPERANDO:  # otro pedido lo resolvió mientras tanto
            return qr, ''
        qr.ultimo_chequeo = ahora
        try:
            pagado = baneco.estado_qr(conf, qr.qr_id) if qr.qr_id else {'pagado': False}
        except baneco.BancoError as e:
            qr.save(update_fields=['ultimo_chequeo'])
            return qr, str(e)
        if pagado.get('pagado'):
            _completar(qr, pagado, ahora)  # aunque ya haya vencido: si pagó, cuenta
        elif qr.vence <= ahora:
            qr.estado = QRBanco.VENCIDO
            qr.save(update_fields=['estado', 'ultimo_chequeo'])
        else:
            qr.save(update_fields=['ultimo_chequeo'])
    return qr, ''


def revisar_pendientes(qrs, ahora=None, maximo=30):
    """Revisa los QR que siguen esperando (de un socio, de una junta o de todas). Devuelve los que se pagaron."""
    ahora = ahora or timezone.now()
    pagados = []
    for qr in qrs.filter(estado=QRBanco.ESPERANDO).order_by('creado')[:maximo]:
        qr, _ = revisar(qr, ahora)
        if qr.estado == QRBanco.PAGADO:
            pagados.append(qr)
    return pagados
