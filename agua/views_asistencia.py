"""
Control de asistencia a reuniones y trabajos comunales (juntas con la
función 'asistencia', la activa el dueño del SaaS en /plataforma/).

Pantallas del admin y del tesorero:
- Eventos: crear, ver la lista de asistentes, escanear la entrada y la
  salida con la cámara del celular, marcar a mano, justificar y cerrar.
- Al cerrar, el que no vino queda con falta y se crean las multas (se suman
  al próximo recibo de agua o se cobran aparte, según el evento).
- Multas: cobrar en oficina las que van aparte (quedan como ingreso extra),
  anular, o mandar al cobro aparte una que esperaba un recibo.
- Fotos y carnets: subir o aprobar la foto del socio, imprimir carnets
  (15 x 8 cm) y cambiar el QR si alguien pierde el carnet.
- Ajustes: tolerancia, multas sugeridas y dónde se cobran las multas.

Los modelos están en models.py (EventoAsistencia, Asistencia, MultaAsistencia).
"""
import io
import json
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from PIL import Image, ImageOps

from .models import (Asistencia, CategoriaIngreso, EventoAsistencia, IngresoExtra,
                     Junta, MultaAsistencia, QRBancoMulta, Socio)
from .views_web import es_admin_o_tesorero, es_solo_admin, requiere

CATEGORIA_MULTAS = 'Multas de asistencia'
# Si se escanea la salida enseguida de la entrada, casi seguro fue el mismo
# carnet pasado dos veces: no se toma como salida.
MINUTOS_ENTRE_ENTRADA_Y_SALIDA = 2


def _dinero(texto, defecto=Decimal('0.00')):
    try:
        valor = Decimal(str(texto).replace(',', '.')).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return defecto
    return valor if valor >= 0 else defecto


def _entero(texto, defecto=0):
    try:
        return max(int(texto), 0)
    except (TypeError, ValueError):
        return defecto


def preparar_foto(archivo):
    """
    Achica la foto del socio (lado mayor 600 px, JPG) y la endereza según el
    celular. Nombre al azar: las fotos se sirven sin iniciar sesión.
    Devuelve un ContentFile o lanza ValidationError.
    """
    try:
        imagen = Image.open(archivo)
        imagen = ImageOps.exif_transpose(imagen).convert('RGB')
    except Exception:
        raise ValidationError('El archivo no es una foto válida.')
    imagen.thumbnail((600, 600))
    salida = io.BytesIO()
    imagen.save(salida, 'JPEG', quality=85)
    return ContentFile(salida.getvalue(), name=f'{uuid.uuid4().hex}.jpg')


def _uuid(texto):
    try:
        return uuid.UUID(str(texto))
    except (TypeError, ValueError):
        return None


def _volver(request, defecto):
    """Vuelve a la pantalla de donde vino el formulario (solo dentro del sistema)."""
    destino = request.POST.get('volver', '')
    if destino and url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()}):
        return redirect(destino)
    return redirect(defecto)


def socios_que_deben_asistir():
    """Todos los socios activos (aunque tengan el servicio cortado)."""
    return Socio.objects.filter(estado='ACTIVO')


def _datos_socio(socio):
    return {
        'id': str(socio.pk),
        'nombre': socio.nombre_completo,
        'ci': socio.ci,
        'codigo': socio.codigo_cliente or '',
        'foto': socio.foto.url if socio.foto else '',
    }


# =============================================================
# EVENTOS
# =============================================================

@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def eventos_lista(request):
    eventos = (EventoAsistencia.objects
               .annotate(presentes=Count('asistencias', filter=Q(asistencias__estado__in=['presente', 'atraso'])),
                         faltas=Count('asistencias', filter=Q(asistencias__estado='falta'))))
    fotos_por_aprobar = Socio.objects.filter(foto_pendiente__isnull=False).exclude(foto_pendiente='').count()
    multas_aparte = MultaAsistencia.objects.filter(destino='aparte', estado='pendiente').aggregate(
        n=Count('id'), total=Sum('monto'))
    return render(request, 'asistencia/eventos.html', {
        'eventos': eventos[:100],
        'fotos_por_aprobar': fotos_por_aprobar,
        'multas_aparte': multas_aparte,
    })


def _evento_desde_post(request, evento):
    errores = []
    evento.tipo = request.POST.get('tipo') if request.POST.get('tipo') in dict(EventoAsistencia.TIPO_CHOICES) else evento.tipo
    evento.titulo = request.POST.get('titulo', '').strip()
    evento.lugar = request.POST.get('lugar', '').strip()
    try:
        evento.fecha = datetime.strptime(request.POST.get('fecha', ''), '%Y-%m-%d').date()
    except ValueError:
        errores.append('Elige la fecha.')
    try:
        evento.hora_inicio = datetime.strptime(request.POST.get('hora_inicio', ''), '%H:%M').time()
    except ValueError:
        errores.append('Escribe la hora de inicio.')
    try:
        evento.hora_fin = datetime.strptime(request.POST.get('hora_fin', ''), '%H:%M').time()
    except ValueError:
        evento.hora_fin = None
    evento.tolerancia = _entero(request.POST.get('tolerancia'), evento.tolerancia)
    evento.multa_falta = _dinero(request.POST.get('multa_falta'))
    evento.multa_atraso = _dinero(request.POST.get('multa_atraso'))
    if request.POST.get('multas_en') in dict(Junta.MULTAS_EN_CHOICES):
        evento.multas_en = request.POST['multas_en']
    if not evento.titulo:
        errores.append('Escribe el título (ej.: Asamblea general de diciembre).')
    return errores


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def evento_crear(request):
    junta = request.junta
    evento = EventoAsistencia(tolerancia=junta.asis_tolerancia, multa_falta=junta.asis_multa_falta,
                              multa_atraso=junta.asis_multa_atraso, multas_en=junta.asis_multas_en)
    if request.method == 'POST':
        errores = _evento_desde_post(request, evento)
        if not errores:
            evento.creado_por = request.user
            evento.save()
            messages.success(request, 'Evento creado. Ya puedes escanear la asistencia.')
            return redirect('asistencia_evento', pk=evento.pk)
        for error in errores:
            messages.error(request, error)
    return render(request, 'asistencia/evento_form.html', {'evento': evento, 'nuevo': True,
                                                           'tipos': EventoAsistencia.TIPO_CHOICES,
                                                           'multas_en': Junta.MULTAS_EN_CHOICES})


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def evento_editar(request, pk):
    evento = get_object_or_404(EventoAsistencia, pk=pk)
    if not evento.abierto:
        messages.warning(request, 'El evento ya está cerrado: no se puede cambiar.')
        return redirect('asistencia_evento', pk=pk)
    if request.method == 'POST':
        errores = _evento_desde_post(request, evento)
        if not errores:
            evento.save()
            messages.success(request, 'Evento actualizado.')
            return redirect('asistencia_evento', pk=pk)
        for error in errores:
            messages.error(request, error)
    return render(request, 'asistencia/evento_form.html', {'evento': evento, 'nuevo': False,
                                                           'tipos': EventoAsistencia.TIPO_CHOICES,
                                                           'multas_en': Junta.MULTAS_EN_CHOICES})


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def evento_detalle(request, pk):
    evento = get_object_or_404(EventoAsistencia, pk=pk)
    asistencias = list(evento.asistencias.select_related('socio', 'marcado_por', 'multa'))
    conteo = {estado: 0 for estado, _ in Asistencia.ESTADO_CHOICES}
    for a in asistencias:
        conteo[a.estado] += 1
    sin_marcar = 0
    if evento.abierto:
        sin_marcar = socios_que_deben_asistir().exclude(asistencias__evento=evento).count()
    return render(request, 'asistencia/evento_detalle.html', {
        'evento': evento,
        'asistencias': asistencias,
        'conteo': conteo,
        'sin_marcar': sin_marcar,
        'sin_salida': sum(1 for a in asistencias if a.entrada and not a.salida),
        'multas_total': sum((a.multa.monto for a in asistencias
                             if hasattr(a, 'multa') and a.multa.estado != 'anulada'), Decimal('0.00')),
    })


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def evento_escanear(request, pk):
    """Pantalla para el celular: cámara, entrada/salida y búsqueda a mano."""
    evento = get_object_or_404(EventoAsistencia, pk=pk)
    if not evento.abierto:
        messages.warning(request, 'El evento ya está cerrado.')
        return redirect('asistencia_evento', pk=pk)
    return render(request, 'asistencia/escanear.html', {'evento': evento})


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def evento_buscar_socio(request, pk):
    """Búsqueda por nombre, CI o código para marcar a mano o justificar."""
    q = request.GET.get('q', '').strip()
    if len(q) < 2:
        return JsonResponse({'socios': []})
    socios = socios_que_deben_asistir().filter(
        Q(nombre_completo__icontains=q) | Q(ci__icontains=q) | Q(codigo_cliente__icontains=q))[:10]
    marcados = dict(Asistencia.objects.filter(evento_id=pk, socio__in=socios)
                    .values_list('socio_id', 'estado'))
    return JsonResponse({'socios': [
        dict(_datos_socio(s), estado=marcados.get(s.pk, '')) for s in socios
    ]})


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def evento_marcar(request, pk):
    """
    Marca la entrada o la salida de un socio (por el código del QR o, a mano,
    por su id). Responde JSON para la pantalla del escáner.
    """
    try:
        datos = json.loads(request.body or '{}')
    except ValueError:
        datos = {}
    tipo = datos.get('tipo', 'entrada')
    with transaction.atomic():
        evento = get_object_or_404(EventoAsistencia.objects.select_for_update(), pk=pk)
        if not evento.abierto:
            return JsonResponse({'ok': False, 'error': 'El evento ya está cerrado.'})

        codigo = (datos.get('codigo') or '').strip()
        manual = not codigo
        if codigo:
            socio = Socio.objects.filter(codigo_asistencia=codigo).first()
            if socio is None:
                return JsonResponse({'ok': False, 'error': 'Este QR no es de un socio de la junta (o es un carnet anulado).'})
        else:
            socio_id = _uuid(datos.get('socio'))
            socio = Socio.objects.filter(pk=socio_id).first() if socio_id else None
            if socio is None:
                return JsonResponse({'ok': False, 'error': 'Elige un socio.'})
        if socio.estado != 'ACTIVO':
            return JsonResponse({'ok': False, 'error': f'{socio.nombre_completo} no es un socio activo.',
                                 'socio': _datos_socio(socio)})

        ahora = timezone.now()
        asistencia = Asistencia.objects.filter(evento=evento, socio=socio).first()
        hora = timezone.localtime(ahora).strftime('%H:%M')

        if tipo == 'salida':
            if asistencia is None or not asistencia.entrada:
                return JsonResponse({'ok': False, 'error': 'No marcó su entrada: márcala primero.',
                                     'socio': _datos_socio(socio)})
            if asistencia.salida:
                return JsonResponse({'ok': True, 'repetido': True, 'socio': _datos_socio(socio),
                                     'mensaje': f'Ya había marcado su salida a las {timezone.localtime(asistencia.salida):%H:%M}.'})
            if (ahora - asistencia.entrada).total_seconds() < MINUTOS_ENTRE_ENTRADA_Y_SALIDA * 60:
                return JsonResponse({'ok': False, 'socio': _datos_socio(socio),
                                     'error': 'Acaba de marcar su entrada; espera un momento para marcar la salida.'})
            asistencia.salida = ahora
            asistencia.save(update_fields=['salida'])
            return JsonResponse({'ok': True, 'accion': 'salida', 'socio': _datos_socio(socio),
                                 'mensaje': f'Salida a las {hora}', 'estado': asistencia.estado})

        # Entrada
        if asistencia and asistencia.entrada:
            return JsonResponse({'ok': True, 'repetido': True, 'socio': _datos_socio(socio),
                                 'estado': asistencia.estado,
                                 'mensaje': f'Ya había marcado su entrada a las {timezone.localtime(asistencia.entrada):%H:%M}.'})
        estado = Asistencia.ATRASO if ahora > evento.limite_atraso() else Asistencia.PRESENTE
        if asistencia is None:
            asistencia = Asistencia(evento=evento, socio=socio)
        asistencia.entrada = ahora
        asistencia.estado = estado
        asistencia.manual = manual
        asistencia.marcado_por = request.user
        asistencia.observacion = ''
        asistencia.save()
    mensaje = f'Entrada a las {hora}' + (' — llegó con atraso' if estado == Asistencia.ATRASO else '')
    return JsonResponse({'ok': True, 'accion': 'entrada', 'socio': _datos_socio(socio),
                         'mensaje': mensaje, 'estado': estado})


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def evento_justificar(request, pk):
    """
    Deja a un socio como justificado (avisó que está enfermo, de viaje...).
    Si el evento ya está cerrado y tenía multa, la multa se anula.
    """
    evento = get_object_or_404(EventoAsistencia, pk=pk)
    socio = get_object_or_404(Socio, pk=_uuid(request.POST.get('socio')))
    motivo = request.POST.get('motivo', '').strip()[:255] or 'Justificado'
    with transaction.atomic():
        asistencia, _ = Asistencia.objects.get_or_create(evento=evento, socio=socio,
                                                         defaults={'estado': Asistencia.JUSTIFICADO})
        multa = getattr(asistencia, 'multa', None)
        if multa and multa.estado != MultaAsistencia.ANULADA:
            try:
                multa.anular(f'Justificado: {motivo}')
            except ValidationError as error:
                messages.error(request, f'No se pudo justificar: {error.messages[0]}')
                return redirect('asistencia_evento', pk=pk)
        asistencia.estado = Asistencia.JUSTIFICADO
        asistencia.observacion = motivo
        asistencia.marcado_por = request.user
        asistencia.save()
    messages.success(request, f'{socio.nombre_completo} quedó justificado.')
    return redirect('asistencia_evento', pk=pk)


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def evento_quitar(request, pk, asistencia_pk):
    """Borra una marca hecha por error (solo con el evento abierto)."""
    evento = get_object_or_404(EventoAsistencia, pk=pk)
    if evento.abierto:
        Asistencia.objects.filter(pk=asistencia_pk, evento=evento).delete()
        messages.success(request, 'Marca quitada.')
    return redirect('asistencia_evento', pk=pk)


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def evento_cerrar(request, pk):
    """
    Cierra el evento: el admin decide qué pasa con los que entraron y no
    marcaron salida; los que no vinieron quedan con falta; se crean las multas.
    """
    evento = get_object_or_404(EventoAsistencia, pk=pk)
    if not evento.abierto:
        return redirect('asistencia_evento', pk=pk)
    sin_salida = list(evento.asistencias.filter(entrada__isnull=False, salida__isnull=True)
                      .select_related('socio'))
    faltan = socios_que_deben_asistir().exclude(asistencias__evento=evento)

    if request.method == 'POST':
        with transaction.atomic():
            evento = EventoAsistencia.objects.select_for_update().get(pk=pk)
            if not evento.abierto:
                return redirect('asistencia_evento', pk=pk)
            for a in sin_salida:
                if request.POST.get(f'sin_salida_{a.pk}') == 'falta':
                    a.estado = Asistencia.FALTA
                    a.observacion = 'Entró y no marcó salida (no cuenta)'
                    a.save(update_fields=['estado', 'observacion'])
            Asistencia.objects.bulk_create([
                Asistencia(junta_id=evento.junta_id, evento=evento, socio=s, estado=Asistencia.FALTA)
                for s in faltan
            ])
            creadas = _crear_multas(evento)
            evento.estado = EventoAsistencia.CERRADO
            evento.cerrado_en = timezone.now()
            evento.cerrado_por = request.user
            evento.save()
        donde = 'se sumarán al próximo recibo de agua' if evento.multas_en == 'recibo' else 'se cobran aparte en "Multas"'
        messages.success(request, f'Evento cerrado. {creadas} multa(s) creadas; {donde}.')
        return redirect('asistencia_evento', pk=pk)

    return render(request, 'asistencia/evento_cerrar.html', {
        'evento': evento, 'sin_salida': sin_salida, 'faltan': faltan.count(),
    })


def _crear_multas(evento):
    montos = {Asistencia.FALTA: (MultaAsistencia.FALTA, evento.multa_falta),
              Asistencia.ATRASO: (MultaAsistencia.ATRASO, evento.multa_atraso)}
    multas = []
    for a in evento.asistencias.filter(estado__in=list(montos)).filter(multa__isnull=True):
        motivo, monto = montos[a.estado]
        if monto and monto > 0:
            multas.append(MultaAsistencia(junta_id=evento.junta_id, socio_id=a.socio_id, evento=evento,
                                          asistencia=a, motivo=motivo, monto=monto, destino=evento.multas_en))
    MultaAsistencia.objects.bulk_create(multas)
    return len(multas)


# =============================================================
# MULTAS
# =============================================================

@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def multas_lista(request):
    estado = request.GET.get('estado', 'pendiente')
    multas = MultaAsistencia.objects.select_related('socio', 'evento', 'recibo')
    if estado in dict(MultaAsistencia.ESTADO_CHOICES):
        multas = multas.filter(estado=estado)
    q = request.GET.get('q', '').strip()
    if q:
        multas = multas.filter(Q(socio__nombre_completo__icontains=q) | Q(socio__ci__icontains=q))
    duplicados = QRBancoMulta.objects.filter(duplicado=True).select_related('multa__socio', 'multa__evento')[:20]
    return render(request, 'asistencia/multas.html', {
        'duplicados': duplicados,
        'multas': multas[:300],
        'estado': estado,
        'estados': MultaAsistencia.ESTADO_CHOICES,
        'q': q,
        'total': multas.aggregate(t=Sum('monto'))['t'] or Decimal('0.00'),
    })


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def multa_cobrar(request, pk):
    """Cobra en oficina (efectivo) una multa que va aparte: queda como ingreso extra."""
    with transaction.atomic():
        multa = get_object_or_404(MultaAsistencia.objects.select_for_update().select_related('socio', 'evento'), pk=pk)
        if multa.estado != MultaAsistencia.PENDIENTE or multa.destino != Junta.MULTAS_APARTE:
            messages.error(request, 'Esta multa no se puede cobrar aparte.')
            return redirect('asistencia_multas')
        categoria, _ = CategoriaIngreso.objects.get_or_create(nombre=CATEGORIA_MULTAS)
        multa.ingreso = IngresoExtra.objects.create(
            categoria=categoria, descripcion=multa.descripcion[:255], recibido_de=multa.socio.nombre_completo,
            metodo='efectivo', monto=multa.monto, registrado_por=request.user)
        multa.estado = MultaAsistencia.PAGADA
        multa.pagada_en = timezone.now()
        multa.metodo_pago = 'efectivo'
        multa.cobrado_por = request.user
        multa.save()
    messages.success(request, f'Multa cobrada: Bs {multa.monto} de {multa.socio.nombre_completo}.')
    return _volver(request, 'asistencia_multas')


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def multa_anular(request, pk):
    multa = get_object_or_404(MultaAsistencia, pk=pk)
    motivo = request.POST.get('motivo', '').strip()
    if not motivo:
        messages.error(request, 'Escribe el motivo para anular la multa.')
    else:
        try:
            with transaction.atomic():
                multa.anular(motivo)
            messages.success(request, 'Multa anulada.')
        except ValidationError as error:
            messages.error(request, error.messages[0])
    return _volver(request, 'asistencia_multas')


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def multa_aparte(request, pk):
    """Una multa que esperaba el próximo recibo (ej. socio sin medidor) pasa a cobrarse aparte."""
    multa = get_object_or_404(MultaAsistencia, pk=pk, estado=MultaAsistencia.PENDIENTE)
    multa.destino = Junta.MULTAS_APARTE
    multa.save(update_fields=['destino'])
    messages.success(request, 'La multa ahora se cobra aparte.')
    return _volver(request, 'asistencia_multas')


# =============================================================
# FOTOS Y CARNETS
# =============================================================

@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def socios_fotos(request):
    socios = socios_que_deben_asistir()
    q = request.GET.get('q', '').strip()
    if q:
        socios = socios.filter(Q(nombre_completo__icontains=q) | Q(ci__icontains=q) | Q(codigo_cliente__icontains=q))
    filtro = request.GET.get('filtro', '')
    if filtro == 'pendientes':
        socios = socios.filter(foto_pendiente__isnull=False).exclude(foto_pendiente='')
    elif filtro == 'sin_foto':
        socios = socios.filter(Q(foto__isnull=True) | Q(foto=''))
    pendientes = Socio.objects.filter(foto_pendiente__isnull=False).exclude(foto_pendiente='').count()
    return render(request, 'asistencia/socios_fotos.html', {
        'socios': socios, 'q': q, 'filtro': filtro, 'pendientes': pendientes,
    })


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def socio_foto_subir(request, pk):
    """El tesorero saca o sube la foto: vale de inmediato (no necesita aprobación)."""
    socio = get_object_or_404(Socio, pk=pk)
    archivo = request.FILES.get('foto')
    if not archivo:
        messages.error(request, 'Elige una foto.')
    else:
        try:
            socio.foto = preparar_foto(archivo)
            socio.save(update_fields=['foto'])
            messages.success(request, f'Foto de {socio.nombre_completo} guardada.')
        except ValidationError as error:
            messages.error(request, error.messages[0])
    return _volver(request, 'asistencia_fotos')


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def socio_foto_revisar(request, pk):
    """Aprueba o rechaza la foto que el socio subió desde la app."""
    socio = get_object_or_404(Socio, pk=pk)
    if socio.foto_pendiente:
        if request.POST.get('accion') == 'aprobar':
            socio.foto = socio.foto_pendiente
            messages.success(request, f'Foto de {socio.nombre_completo} aprobada.')
        else:
            socio.foto_pendiente.delete(save=False)
            messages.info(request, f'Foto de {socio.nombre_completo} rechazada.')
        socio.foto_pendiente = None
        socio.foto_pendiente_en = None
        socio.save(update_fields=['foto', 'foto_pendiente', 'foto_pendiente_en'])
    return _volver(request, 'asistencia_fotos')


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
@require_POST
def socio_nuevo_qr(request, pk):
    """Carnet perdido: el QR viejo deja de valer y se genera otro."""
    socio = get_object_or_404(Socio, pk=pk)
    socio.codigo_qr(nuevo=True)
    messages.success(request, f'{socio.nombre_completo} tiene un QR nuevo: el carnet anterior ya no vale. '
                              'Imprime su carnet otra vez.')
    return _volver(request, 'asistencia_fotos')


@login_required
@es_admin_o_tesorero
@requiere('asistencia')
def carnets_imprimir(request):
    """Carnets de 15 x 8 cm para imprimir y recortar (los elegidos o todos): uno por cada medidor del socio
    (con su número, manzano y parcela), todos con el mismo QR del socio. Sin medidor, uno solo."""
    ids = request.GET.getlist('socio')
    socios = socios_que_deben_asistir().prefetch_related('medidores_titular')
    if ids:
        socios = socios.filter(pk__in=ids)
    carnets = []
    for s in socios:
        s.codigo_qr()
        medidores = sorted((m for m in s.medidores_titular.all() if m.estado != 'Dado de baja'),
                           key=lambda m: (m.numero_medidor or ''))
        carnets += [{'socio': s, 'medidor': m} for m in medidores or [None]]
    return render(request, 'asistencia/carnets.html', {'carnets': carnets, 'n_socios': len({c['socio'].pk for c in carnets})})


# =============================================================
# AJUSTES
# =============================================================

@login_required
@es_solo_admin
@requiere('asistencia')
def ajustes(request):
    junta = request.junta
    if request.method == 'POST':
        junta.asis_tolerancia = _entero(request.POST.get('asis_tolerancia'), junta.asis_tolerancia)
        junta.asis_multa_falta = _dinero(request.POST.get('asis_multa_falta'))
        junta.asis_multa_atraso = _dinero(request.POST.get('asis_multa_atraso'))
        if request.POST.get('asis_multas_en') in dict(Junta.MULTAS_EN_CHOICES):
            junta.asis_multas_en = request.POST['asis_multas_en']
        junta.save(update_fields=['asis_tolerancia', 'asis_multa_falta', 'asis_multa_atraso', 'asis_multas_en'])
        messages.success(request, 'Ajustes de asistencia guardados. Valen para los eventos que se creen desde ahora.')
        return redirect('asistencia_eventos')
    return render(request, 'asistencia/ajustes.html', {'junta': junta, 'multas_en': Junta.MULTAS_EN_CHOICES})
