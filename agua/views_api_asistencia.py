"""
API de asistencia para la app de las juntas nuevas (app_juntas). Rutas nuevas
bajo /api/socio/asistencia/: la app de Paraíso no las usa.

- GET  socio/asistencia/                         carnet (QR), foto, historial y multas
- POST socio/asistencia/foto/                     sube su foto (espera la aprobación del admin)
- POST socio/asistencia/multas/<id>/qr-banco/     QR del banco para una multa que se cobra aparte
- GET  socio/asistencia/multas/<id>/estado-qr-banco/   ¿ya se pagó?
- GET  socio/asistencia/revisar-pagos/            pagos de multas confirmados (aviso en segundo plano)
"""
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import pagos_banco
from .models import Asistencia, EventoAsistencia, Junta, MultaAsistencia, QRBancoMulta
from .views_api import validar_usuario_socio
from .views_asistencia import preparar_foto


def _socio_con_asistencia(request):
    socio, error = validar_usuario_socio(request)
    if error:
        return None, error
    if not socio.junta.tiene('asistencia'):
        return None, Response({'error': 'Tu junta no usa el control de asistencia.'}, status=403)
    return socio, None


def _fecha_hora(valor):
    return timezone.localtime(valor).isoformat() if valor else None


def _url(request, archivo):
    """Ruta "/media/..." (la app le antepone la dirección del servidor, como en los comprobantes)."""
    return archivo.url if archivo else ''


def _multa_json(multa):
    return {
        'id': multa.pk,
        'descripcion': multa.descripcion,
        'evento': multa.evento.titulo,
        'fecha_evento': multa.evento.fecha.isoformat(),
        'motivo': multa.motivo,
        'motivo_nombre': multa.get_motivo_display(),
        'monto': str(multa.monto),
        'destino': multa.destino,
        'estado': multa.estado,
        'estado_nombre': multa.get_estado_display(),
        'numero_recibo': multa.recibo.numero_recibo if multa.recibo_id else None,
        'pagada_en': _fecha_hora(multa.pagada_en),
        'metodo_pago': multa.metodo_pago,
        'se_paga_aparte': multa.estado == MultaAsistencia.PENDIENTE and multa.destino == Junta.MULTAS_APARTE,
    }


def _qr_multa_json(qr):
    return {
        'id': qr.pk,
        'id_multa': qr.multa_id,
        'descripcion': qr.multa.descripcion,
        'monto': str(qr.monto),
        'qr_base64': qr.imagen,
        'vence': qr.vence.isoformat(),
        'estado': qr.estado,
        'pagado': qr.estado == QRBancoMulta.PAGADO,
        'estado_multa': qr.multa.estado,
        'pago': {
            'fecha': _fecha_hora(qr.confirmado_en),
            'monto': str(qr.monto_pagado if qr.monto_pagado is not None else qr.monto),
            'pagador': qr.pagador,
            'documento': qr.documento_pagador,
            'transaccion': qr.transaccion,
            'duplicado': qr.duplicado,
        } if qr.estado == QRBancoMulta.PAGADO else None,
    }


class AsistenciaSocioAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        socio, error = _socio_con_asistencia(request)
        if error:
            return error
        junta = socio.junta
        # De paso se confirman los pagos de multas que esperaban al banco.
        pagos_banco.revisar_pendientes(QRBancoMulta.todos.filter(multa__socio=socio), maximo=5)

        asistencias = (Asistencia.todos.filter(socio=socio).select_related('evento')
                       .order_by('-evento__fecha', '-evento__hora_inicio')[:60])
        multas = {m.asistencia_id: m for m in MultaAsistencia.todos.filter(socio=socio).select_related('evento', 'recibo')}
        historial = []
        resumen = {estado: 0 for estado, _ in Asistencia.ESTADO_CHOICES}
        for a in asistencias:
            if not a.evento.abierto:
                resumen[a.estado] += 1
            multa = multas.get(a.pk)
            historial.append({
                'evento_id': a.evento_id,
                'titulo': a.evento.titulo,
                'tipo': a.evento.tipo,
                'tipo_nombre': a.evento.get_tipo_display(),
                'fecha': a.evento.fecha.isoformat(),
                'hora_inicio': a.evento.hora_inicio.strftime('%H:%M'),
                'lugar': a.evento.lugar,
                'abierto': a.evento.abierto,
                'estado': a.estado,
                'estado_nombre': a.get_estado_display(),
                'entrada': _fecha_hora(a.entrada),
                'salida': _fecha_hora(a.salida),
                'observacion': a.observacion,
                'multa': _multa_json(multa) if multa and multa.estado != MultaAsistencia.ANULADA else None,
            })

        proximos = EventoAsistencia.todos.filter(junta=junta, estado=EventoAsistencia.ABIERTO,
                                                 fecha__gte=timezone.localdate()).order_by('fecha', 'hora_inicio')[:5]
        lista_multas = [m for m in sorted(multas.values(), key=lambda m: m.creado, reverse=True)
                        if m.estado != MultaAsistencia.ANULADA]
        por_pagar_aparte = sum((m.monto for m in lista_multas
                                if m.estado == MultaAsistencia.PENDIENTE and m.destino == Junta.MULTAS_APARTE),
                               Decimal('0.00'))
        return Response({
            'activa': True,
            'cobro_qr': junta.cobro_qr,
            'codigo_qr': socio.codigo_qr(),
            'nombre': socio.nombre_completo,
            'ci': socio.ci,
            'codigo_cliente': socio.codigo_cliente or '',
            'foto_url': _url(request, socio.foto),
            'foto_pendiente_url': _url(request, socio.foto_pendiente),
            'foto_pendiente_en': _fecha_hora(socio.foto_pendiente_en),
            'tolerancia': junta.asis_tolerancia,
            'resumen': resumen,
            'proximos': [{
                'id': e.pk,  # la app lo usa para no repetir el aviso de la misma reunión
                'titulo': e.titulo, 'tipo_nombre': e.get_tipo_display(), 'fecha': e.fecha.isoformat(),
                'hora_inicio': e.hora_inicio.strftime('%H:%M'), 'lugar': e.lugar,
                'tolerancia': e.tolerancia,
            } for e in proximos],
            'historial': historial,
            'multas': [_multa_json(m) for m in lista_multas],
            'multas_por_pagar_aparte': str(por_pagar_aparte),
        })


def foto_bien_iluminada(contenido):
    """Comprobación del servidor para las fotos que la app ya revisó: tamaño y luz razonables.
    Devuelve el motivo del rechazo o '' si está bien."""
    from io import BytesIO
    from PIL import Image, ImageStat
    imagen = Image.open(BytesIO(contenido)).convert('L')
    if min(imagen.size) < 300:
        return 'La foto es muy chica. Tómala de nuevo más de cerca.'
    brillo = ImageStat.Stat(imagen).mean[0]
    if brillo < 45:
        return 'La foto está muy oscura. Busca un lugar con más luz.'
    if brillo > 225:
        return 'La foto tiene demasiada luz. Evita el sol o el flash de frente.'
    return ''


class AsistenciaFotoAPIView(APIView):
    """El socio sube su foto. Si la app ya comprobó que se ve bien la cara (verificada=1), queda en el carnet
    al instante; si no (app antigua), espera a que el admin o el tesorero la apruebe. El admin la puede
    cambiar siempre desde la web."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        socio, error = _socio_con_asistencia(request)
        if error:
            return error
        archivo = request.FILES.get('foto')
        if not archivo:
            return Response({'error': 'Envía la foto.'}, status=400)
        try:
            nueva = preparar_foto(archivo)
        except ValidationError as e:
            return Response({'error': e.messages[0]}, status=400)
        if request.data.get('verificada') in ('1', 'true', True):
            contenido = nueva.read()
            nueva.seek(0)
            motivo = foto_bien_iluminada(contenido)
            if motivo:
                return Response({'error': motivo}, status=400)
            if socio.foto:
                socio.foto.delete(save=False)
            if socio.foto_pendiente:
                socio.foto_pendiente.delete(save=False)
            socio.foto = nueva
            socio.foto_pendiente = None
            socio.foto_pendiente_en = None
            socio.save(update_fields=['foto', 'foto_pendiente', 'foto_pendiente_en'])
            return Response({
                'exitoso': True,
                'aprobada': True,
                'mensaje': 'Listo, tu foto ya está en tu carnet.',
                'foto_url': _url(request, socio.foto),
            })
        if socio.foto_pendiente:
            socio.foto_pendiente.delete(save=False)
        socio.foto_pendiente = nueva
        socio.foto_pendiente_en = timezone.now()
        socio.save(update_fields=['foto_pendiente', 'foto_pendiente_en'])
        return Response({
            'exitoso': True,
            'mensaje': 'Foto enviada. La junta la revisará antes de usarla en tu carnet.',
            'foto_pendiente_url': _url(request, socio.foto_pendiente),
        })


def _multa_del_socio(request, pk):
    socio, error = _socio_con_asistencia(request)
    if error:
        return None, error
    multa = MultaAsistencia.todos.select_related('evento', 'junta').filter(socio=socio, pk=pk).first()
    if multa is None:
        return None, Response({'error': 'Multa no encontrada.'}, status=404)
    return multa, None


class MultaQRBancoAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        multa, error = _multa_del_socio(request, pk)
        if error:
            return error
        try:
            qr = pagos_banco.qr_para_multa(multa, request.user)
        except pagos_banco.QRError as e:
            return Response({'error': str(e)}, status=400)
        return Response(_qr_multa_json(qr))


class MultaEstadoQRBancoAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        multa, error = _multa_del_socio(request, pk)
        if error:
            return error
        qrs = QRBancoMulta.todos.filter(multa=multa)
        if not qrs.exists():
            return Response({'error': 'Esta multa no tiene un QR del banco.'}, status=404)
        aviso = ''
        for pendiente in qrs.filter(estado=QRBancoMulta.ESPERANDO):
            _, aviso = pagos_banco.revisar(pendiente)
        qr = (qrs.filter(estado=QRBancoMulta.PAGADO).order_by('-confirmado_en').first()
              or qrs.order_by('-creado').first())
        datos = _qr_multa_json(qr)
        datos['aviso'] = aviso
        return Response(datos)


class AsistenciaRevisarPagosAPIView(APIView):
    """La app lo llama en segundo plano: multas pagadas con el banco en los últimos 7 días."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        socio, error = _socio_con_asistencia(request)
        if error:
            return error
        mios = QRBancoMulta.todos.filter(multa__socio=socio).select_related('multa__evento')
        pagos_banco.revisar_pendientes(mios, maximo=10)
        desde = timezone.now() - timedelta(days=7)
        return Response({'confirmados': [_qr_multa_json(qr) for qr in
                                         mios.filter(estado=QRBancoMulta.PAGADO, confirmado_en__gte=desde)]})
