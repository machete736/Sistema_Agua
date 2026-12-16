"""
Cobro con QR del banco desde el panel (juntas con cobro_qr = 'banco').

- En oficina, el tesorero muestra en su pantalla el QR del banco de un recibo
  y el socio lo paga con su celular; la pantalla se actualiza sola cuando el
  banco confirma.
- "Pagos con banco": todos los QR del banco de la junta, con los pagos
  duplicados (el banco cobró un recibo que ya estaba pagado) para resolverlos.

La lógica (generar el QR, preguntar al banco, registrar el pago) está en
pagos_banco.py; aquí solo están las pantallas.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import pagos_banco
from .models import Cobro, QRBanco
from .views_web import es_admin_o_tesorero, requiere


@login_required
@es_admin_o_tesorero
@requiere('qr_banco')
def cobro_banco(request, pk):
    """Muestra el QR del banco por el saldo del recibo (lo genera si no hay uno vigente)."""
    cobro = get_object_or_404(Cobro.objects.select_related('socio', 'lectura', 'lectura__medidor'), pk=pk)
    try:
        qr = pagos_banco.qr_para_recibo(cobro, request.user)
    except pagos_banco.QRError as error:
        messages.error(request, str(error))
        return redirect('cobro_detalle', pk=cobro.pk)
    return render(request, 'cobros/qr_banco.html', {'cobro': cobro, 'qr': qr})


@login_required
@es_admin_o_tesorero
@requiere('qr_banco')
def cobro_banco_estado(request, pk):
    """La pantalla del QR pregunta esto cada pocos segundos: ¿ya pagó?"""
    qr = get_object_or_404(QRBanco.objects.select_related('recibo'), pk=pk)
    qr, aviso = pagos_banco.revisar(qr)
    qr.recibo.refresh_from_db()
    return JsonResponse({
        'estado': qr.estado,
        'pagado': qr.estado == QRBanco.PAGADO,
        'duplicado': qr.duplicado,
        'estado_recibo': qr.recibo.estado_pago,
        'pagador': qr.pagador,
        'aviso': aviso,
    })


@login_required
@es_admin_o_tesorero
@requiere('qr_banco')
def pagos_banco_lista(request):
    # Al abrir la lista se confirman los QR que siguen esperando (unos pocos por vez).
    pagos_banco.revisar_pendientes(QRBanco.objects.all(), maximo=10)
    qrs = QRBanco.objects.select_related('recibo', 'recibo__socio', 'recibo__lectura')
    return render(request, 'pagos/banco.html', {
        'duplicados': qrs.filter(duplicado=True, duplicado_resuelto=False),
        'qrs': qrs[:150],
    })


@login_required
@es_admin_o_tesorero
@requiere('qr_banco')
@require_POST
def pago_banco_resuelto(request, pk):
    """La junta ya devolvió el dinero (o lo acordó con el socio): deja de mostrarse como pendiente."""
    qr = get_object_or_404(QRBanco.objects, pk=pk, duplicado=True)
    qr.duplicado_resuelto = True
    qr.save(update_fields=['duplicado_resuelto'])
    messages.success(request, f'Pago duplicado del recibo N° {qr.recibo.numero_recibo} marcado como resuelto.')
    return redirect('pagos_banco')
