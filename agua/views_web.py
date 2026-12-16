from decimal import Decimal, InvalidOperation
from functools import wraps
from datetime import date
from datetime import date, datetime, timedelta

from django.db.models import Q, Sum, Count
from django.utils.dateparse import parse_date
from django.http import Http404, JsonResponse, HttpResponse
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash, get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from django.db import transaction
from django.utils import timezone
from datetime import datetime
from . import intentos
from .ticket import Ticket, bs, monto_a_literal
from .models import Socio, Medidor, Tarifa, Lectura, Cobro, Pago, QRGenerico, QRBanco, Afiliacion, Bitacora, CategoriaEgreso, Egreso, CategoriaIngreso, IngresoExtra, registrar_bitacora, Junta, FUNCIONES_JUNTA
from .models import Asistencia, CambioMedidor, EventoAsistencia, MultaAsistencia
from django.core.paginator import Paginator


import openpyxl
import re
import io
import requests
from PIL import Image
from decouple import config

Usuario = get_user_model()

MESES_ES = [
    'ENERO', 'FEBRERO', 'MARZO', 'ABRIL', 'MAYO', 'JUNIO',
    'JULIO', 'AGOSTO', 'SEPTIEMBRE', 'OCTUBRE', 'NOVIEMBRE', 'DICIEMBRE'
]


def periodo_a_fecha(periodo):
    """
    Convierte '2026-06' a una fecha 2026-06-01.
    """
    return datetime.strptime(periodo + '-01', '%Y-%m-%d').date()


def periodo_nombre(periodo):
    """
    Convierte '2026-06' a 'JUNIO 2026'.
    """
    fecha = periodo_a_fecha(periodo)
    return f"{MESES_ES[fecha.month - 1]} {fecha.year}"


def siguiente_periodo(periodo):
    """
    Devuelve el siguiente periodo.
    Ej: '2026-06' -> '2026-07'
    Ej: '2026-12' -> '2027-01'
    """
    fecha = periodo_a_fecha(periodo)

    if fecha.month == 12:
        return f"{fecha.year + 1}-01"

    return f"{fecha.year}-{fecha.month + 1:02d}"


def obtener_periodos_faltantes(ultimo_periodo, nuevo_periodo):
    """
    Devuelve los meses faltantes entre la última lectura y el nuevo periodo.
    Ej: último 2026-06, nuevo 2026-09
    retorna ['2026-07', '2026-08']
    """
    faltantes = []

    actual = siguiente_periodo(ultimo_periodo)

    while periodo_a_fecha(actual) < periodo_a_fecha(nuevo_periodo):
        faltantes.append(actual)
        actual = siguiente_periodo(actual)

    return faltantes

# =============================================================
# PERMISOS POR ROL
# =============================================================

def rol_requerido(roles_permitidos):
    def decorador(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('login')

            # Dueño del SaaS: entra a las pantallas de una junta solo después
            # de elegirla en /plataforma/, y ahí trabaja como administrador.
            if getattr(request.user, 'es_dueno_saas', False):
                if getattr(request, 'junta', None) is None:
                    return redirect('plataforma')
                return view_func(request, *args, **kwargs)

            if not hasattr(request.user, 'rol'):
                messages.error(request, 'Tu usuario no tiene un rol asignado.')
                return redirect('login')

            if request.user.rol == 'socio':
                messages.error(request, 'Los socios deben ingresar desde la aplicación móvil.')
                logout(request)
                return redirect('login')

            if request.user.rol not in roles_permitidos:
                messages.error(request, 'No tienes permiso para acceder a esta sección.')
                return redirect(redirect_por_rol(request.user))   # ← antes era 'dashboard' fijo

            return view_func(request, *args, **kwargs)
        return wrapper
    return decorador

def es_solo_admin(view_func):
    return rol_requerido(['ADMIN', 'admin'])(view_func)
def es_admin_o_tesorero(view_func):
    return rol_requerido(['ADMIN', 'admin', 'TESORERO', 'tesorero'])(view_func)


def es_admin_tesorero_o_lector(view_func):
    return rol_requerido(['ADMIN', 'admin', 'LECTOR', 'lector'])(view_func)


def requiere(funcion):
    """
    Exige que la junta tenga activada una función (ver FUNCIONES_JUNTA en
    models.py; las activa el dueño del SaaS). Va debajo del decorador de rol.
    """
    def decorador(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            junta = getattr(request, 'junta', None)
            if junta is not None and not junta.tiene(funcion):
                mensaje = (f'Tu junta no tiene activado: {FUNCIONES_JUNTA[funcion]}. '
                           'Comunícate con el proveedor del sistema para activarlo.')
                if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
                    return JsonResponse({'exitoso': False, 'error': mensaje}, status=403)
                messages.warning(request, mensaje)
                return redirect(redirect_por_rol(request.user))
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorador




# =============================================================
# LOGIN / LOGOUT
# =============================================================
def redirect_por_rol(usuario):
    if getattr(usuario, 'es_dueno_saas', False):
        return 'plataforma'
    rol = getattr(usuario, 'rol', '').lower()
    if rol == 'lector':
        return 'lector_inicio'
    return 'dashboard'  # admin y tesorero


def login_view(request, slug=None):
    """
    Ingreso al panel. /login/ sirve para todas las juntas (el usuario ya dice
    de qué junta es); /<dirección>/ muestra el nombre y el logo de esa junta.
    """
    junta_pagina = None
    if slug:
        junta_pagina = Junta.objects.filter(slug=slug).first()
        if junta_pagina is None:
            raise Http404('No existe una junta con esa dirección.')

    if request.user.is_authenticated:
        if request.user.rol == 'socio' and not request.user.es_dueno_saas:
            logout(request)
            messages.error(request, 'Los socios deben ingresar desde la aplicación móvil.')
            return redirect('login')
        return redirect(redirect_por_rol(request.user))

    form = AuthenticationForm(request, data=request.POST or None)
    nombre = request.POST.get('username', '') if request.method == 'POST' else ''
    if request.method == 'POST' and intentos.bloqueado(request, nombre):
        return render(request, 'login.html', {
            'form': AuthenticationForm(request), 'junta_pagina': junta_pagina,
            'bloqueo': f'Demasiados intentos fallidos. Espera {intentos.MINUTOS} minutos y vuelve a probar.'})
    if request.method == 'POST' and not form.is_valid():
        intentos.fallo(request, nombre)

    if request.method == 'POST' and form.is_valid():
        usuario = form.get_user()
        intentos.acierto(request, nombre)

        if usuario.es_dueno_saas:
            login(request, usuario)
            return redirect('plataforma')

        if usuario.rol == 'socio':
            messages.error(request, 'Los socios deben ingresar desde la aplicación móvil.')
            return redirect(request.path)

        if junta_pagina is not None and usuario.junta_id != junta_pagina.pk:
            messages.error(request, 'Usuario o contraseña incorrectos para esta junta.')
            return redirect(request.path)

        if usuario.junta_id and not usuario.junta.activa:
            messages.error(request, 'El servicio de tu junta está suspendido. '
                                    'Comunícate con el proveedor del sistema.')
            return redirect(request.path)

        login(request, usuario)
        next_url = request.GET.get('next')
        if not (next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()})):
            next_url = None
        return redirect(next_url or redirect_por_rol(usuario))

    return render(request, 'login.html', {'form': form, 'junta_pagina': junta_pagina})


@login_required
def logout_view(request):
    # Vuelve a la página de ingreso de su junta (con su nombre y logo).
    junta = getattr(request, 'junta', None)
    es_dueno = request.user.es_dueno_saas
    logout(request)
    if junta is not None and not es_dueno:
        return redirect('login_junta', slug=junta.slug)
    return redirect('login')

# =============================================================
# AYUDA — TUTORIALES DEL SISTEMA
# =============================================================

@login_required
def ayuda_view(request):
    return render(request, 'ayuda/index.html')
# =============================================================
# AYUDA — VIDEOS Y DOCUMENTOS
# =============================================================

@login_required
def ayuda_videos_view(request):
    return render(request, 'ayuda/videos.html')


@login_required
def ayuda_documentos_view(request):
    return render(request, 'ayuda/documentos.html')
# =============================================================
# CAMBIAR CONTRASEÑA
# =============================================================

@login_required
def cambiar_password_view(request):
    if request.user.rol == 'socio':
        messages.error(request, 'Los socios deben ingresar desde la aplicación móvil.')
        logout(request)
        return redirect('login')

    if request.method == 'POST':
        actual = request.POST.get('password_actual', '')
        nueva = request.POST.get('password_nuevo', '')
        confirmar = request.POST.get('password_confirmar', '')

        if not request.user.check_password(actual):
            messages.error(request, 'La contraseña actual no es correcta.')
        elif nueva != confirmar:
            messages.error(request, 'Las contraseñas nuevas no coinciden.')
        elif len(nueva) < 6:
            messages.error(request, 'La contraseña debe tener al menos 6 caracteres.')
        else:
            request.user.set_password(nueva)
            request.user.save()
            update_session_auth_hash(request, request.user)
            messages.success(request, 'Contraseña cambiada correctamente.')
            return redirect('dashboard')

    return render(request, 'cambiar_password.html')
# =============================================================
# REEMPLAZA tu función dashboard_view en views_web.py con esta
# =============================================================

@login_required
@es_admin_o_tesorero
def dashboard_view(request):
    hoy = date.today()
    periodo_actual = hoy.strftime('%Y-%m')

    # ── KPIs principales ──────────────────────────────────────
    total_socios = Socio.objects.filter(estado='ACTIVO').count()
    medidores_activos = Medidor.objects.filter(estado='Activo').count()

    estados_deuda = ['Pendiente', 'En Revision', 'En Revisión', 'Vencido']
    cobros_pendientes_qs = Cobro.objects.filter(estado_pago__in=estados_deuda)
    cobros_pendientes = cobros_pendientes_qs.count()

    cobrado_mes = Pago.objects.filter(
        estado='Aprobado',
        fecha_pago__year=hoy.year,
        fecha_pago__month=hoy.month
    ).aggregate(total=Sum('monto_pagado'))['total'] or Decimal('0.00')

    deuda_total = cobros_pendientes_qs.aggregate(
        total=Sum('monto_total')
    )['total'] or Decimal('0.00')

    # ── Meta del mes: cuanto deberia cobrarse vs cuanto se cobro ──
    cobros_del_mes = Cobro.objects.filter(lectura__periodo=periodo_actual)
    meta_mes = cobros_del_mes.aggregate(total=Sum('monto_total'))['total'] or Decimal('0.00')
    porcentaje_meta = 0
    if meta_mes > 0:
        porcentaje_meta = round(float(cobrado_mes) / float(meta_mes) * 100)

    # ── Progreso de ronda de lecturas del mes actual ───────────
    medidores_con_lectura = Lectura.objects.filter(
        periodo=periodo_actual
    ).values('medidor').distinct().count()

    medidores_sin_lectura = medidores_activos - medidores_con_lectura
    porcentaje_lecturas = 0
    if medidores_activos > 0:
        porcentaje_lecturas = round(medidores_con_lectura / medidores_activos * 100)

    # ── Top 5 socios con mayor deuda acumulada ─────────────────
    top_morosos = Socio.objects.filter(
        estado='ACTIVO',
        recibos__estado_pago__in=estados_deuda
    ).annotate(
        deuda=Sum('recibos__monto_total')
    ).filter(deuda__gt=0).order_by('-deuda')[:5]

    # ── Cobros pendientes recientes (para la tabla) ────────────
    ultimos_pendientes = cobros_pendientes_qs.select_related(
        'socio', 'lectura'
    ).order_by('-fecha_emision')[:6]

    # ── Historial de cobros: ultimos 6 meses ──────────────────
    meses_cortos = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun',
                     'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']
    historial_labels = []
    historial_cobrado = []
    anio_actual, mes_actual = hoy.year, hoy.month
    meses_a_mostrar = []
    for i in range(5, -1, -1):
        m = mes_actual - i
        a = anio_actual
        while m <= 0:
            m += 12
            a -= 1
        meses_a_mostrar.append((a, m))

    historial_egresos = []
    historial_extras = []
    extras_vigentes = IngresoExtra.objects.filter(anulado=False)
    for (anio, mes) in meses_a_mostrar:
        total_mes = Pago.objects.filter(
            estado='Aprobado',
            fecha_pago__year=anio, fecha_pago__month=mes
        ).aggregate(total=Sum('monto_pagado'))['total'] or Decimal('0.00')
        egresos_del_mes = Egreso.objects.filter(
            anulado=False, fecha__year=anio, fecha__month=mes
        ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
        historial_labels.append(f"{meses_cortos[mes - 1]} {anio}")
        historial_cobrado.append(float(total_mes))
        historial_egresos.append(float(egresos_del_mes))
        historial_extras.append(float(
            extras_vigentes.filter(fecha__year=anio, fecha__month=mes)
            .aggregate(total=Sum('monto'))['total'] or 0
        ))

    # ── Caja: todo lo que entró menos todo lo que se gastó ─────
    # Ingresos = pagos aprobados + afiliaciones + ingresos extra (venta de
    # materiales, donaciones...). Los anulados no cuentan.
    egresos_vigentes = Egreso.objects.filter(anulado=False)
    ingresos_acumulados = (
        (Pago.objects.filter(estado='Aprobado').aggregate(total=Sum('monto_pagado'))['total'] or Decimal('0.00'))
        + (Afiliacion.objects.aggregate(total=Sum('monto'))['total'] or Decimal('0.00'))
        + (extras_vigentes.aggregate(total=Sum('monto'))['total'] or Decimal('0.00'))
    )
    egresos_acumulados = egresos_vigentes.aggregate(total=Sum('monto'))['total'] or Decimal('0.00')

    afiliaciones_mes = Afiliacion.objects.filter(
        fecha_pago__year=hoy.year, fecha_pago__month=hoy.month
    ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
    extras_mes = extras_vigentes.filter(
        fecha__year=hoy.year, fecha__month=hoy.month
    ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
    ingresos_mes = cobrado_mes + afiliaciones_mes + extras_mes
    egresos_mes = egresos_vigentes.filter(
        fecha__year=hoy.year, fecha__month=hoy.month
    ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')

    context = {
        'ingresos_acumulados': ingresos_acumulados,
        'egresos_acumulados': egresos_acumulados,
        'saldo_caja': ingresos_acumulados - egresos_acumulados,
        'ingresos_mes': ingresos_mes,
        'egresos_mes': egresos_mes,
        'saldo_mes': ingresos_mes - egresos_mes,
        'historial_egresos': historial_egresos,
        'historial_extras': historial_extras,
        'extras_mes': extras_mes,

        'total_socios': total_socios,
        'medidores_activos': medidores_activos,
        'recibos_pendientes': cobros_pendientes,
        'cobrado_mes': cobrado_mes,
        'deuda_total': deuda_total,
        'meta_mes': meta_mes,
        'porcentaje_meta': porcentaje_meta,

        'medidores_con_lectura': medidores_con_lectura,
        'medidores_sin_lectura': medidores_sin_lectura,
        'porcentaje_lecturas': porcentaje_lecturas,
        'periodo_actual_legible': periodo_nombre(periodo_actual) if 'periodo_nombre' in dir() else periodo_actual,

        'top_morosos': top_morosos,
        'ultimos_pendientes': ultimos_pendientes,

        'historial_labels': historial_labels,
        'historial_cobrado': historial_cobrado,
    }
    return render(request, 'dashboard.html', context)
# =============================================================
# SOCIOS — reemplaza todas las funciones socio_* en views_web.py
# =============================================================

@login_required
@es_admin_o_tesorero
def socios_lista(request):
    q = request.GET.get('q', '').strip()
    estado = request.GET.get('estado', 'ACTIVO')  # por defecto solo activos

    socios = Socio.objects.all()

    # Filtro por estado
    if estado and estado != 'TODOS':
        socios = socios.filter(estado=estado)

    # Búsqueda por texto
    if q:
        socios = socios.filter(
            Q(nombre_completo__icontains=q) |
            Q(ci__icontains=q) |
            Q(codigo_cliente__icontains=q) |
            Q(telefono__icontains=q)
        )

    return render(request, 'socios/lista.html', {
        'socios': socios,
        'q': q,
        'estado': estado,
        'total': socios.count(),
    })
# =============================================================
# TELÉFONO DEL SOCIO (con código de país)
#
# La mayoría de los socios son de Bolivia: su número se guarda y se
# muestra tal cual, sin código ("71234567"). Los socios de otro país
# se guardan con su código por delante ("+54 91123456789").
# =============================================================
CODIGO_PAIS_BOLIVIA = '591'

PAISES_TELEFONO = [
    ('591', 'Bolivia'),
    ('54', 'Argentina'),
    ('55', 'Brasil'),
    ('56', 'Chile'),
    ('57', 'Colombia'),
    ('593', 'Ecuador'),
    ('34', 'España'),
    ('1', 'Estados Unidos / Canadá'),
    ('52', 'México'),
    ('595', 'Paraguay'),
    ('51', 'Perú'),
    ('598', 'Uruguay'),
    ('58', 'Venezuela'),
]


def armar_telefono_socio(post):
    """
    Lee el código de país y el número del formulario y devuelve
    (telefono, error). `telefono` es None si el campo quedó vacío.
    """
    numero = re.sub(r'\D', '', post.get('telefono', ''))
    codigo = post.get('codigo_pais', CODIGO_PAIS_BOLIVIA).strip()
    if codigo == 'otro':
        codigo = post.get('codigo_pais_otro', '')
    codigo = re.sub(r'\D', '', codigo) or CODIGO_PAIS_BOLIVIA

    if not numero:
        return None, None

    if codigo == CODIGO_PAIS_BOLIVIA:
        if len(numero) > 8:
            return None, 'Un teléfono de Bolivia tiene como máximo 8 dígitos. Si es de otro país, elige su código.'
        return numero, None

    if len(codigo) > 4:
        return None, 'El código de país no es válido (máximo 4 dígitos).'
    if not 6 <= len(numero) <= 14:
        return None, 'El teléfono debe tener entre 6 y 14 dígitos, sin contar el código de país.'
    return f'+{codigo} {numero}', None


def contexto_form_socio(accion, socio=None):
    """Contexto de socios/form.html, con el teléfono separado en código y número."""
    codigo, numero = CODIGO_PAIS_BOLIVIA, ''
    telefono = (socio.telefono or '').strip() if socio else ''
    if telefono.startswith('+'):
        partes = telefono[1:].split(' ', 1)
        codigo = partes[0]
        numero = partes[1] if len(partes) > 1 else ''
    else:
        numero = telefono

    return {
        'accion': accion,
        'socio': socio,
        'paises_telefono': PAISES_TELEFONO,
        'tel_codigo': codigo,
        'tel_numero': numero,
        'tel_codigo_en_lista': codigo in dict(PAISES_TELEFONO),
    }


@login_required
@es_solo_admin
def socio_crear(request):
    if request.method == 'POST':
        ci = request.POST.get('ci', '').strip()
        nombre = request.POST.get('nombre_completo', '').strip()
        codigo = request.POST.get('codigo_cliente', '').strip()
        telefono, error_telefono = armar_telefono_socio(request.POST)
        estado = request.POST.get('estado', 'ACTIVO').strip()
        observacion_retiro = request.POST.get('observacion_retiro', '').strip()
        cobrar_afiliacion = request.POST.get('cobrar_afiliacion') == 'on'
        fecha_afiliacion = request.POST.get('fecha_afiliacion', '').strip()

        if not ci or not nombre:
            messages.error(request, 'CI y nombre completo son obligatorios.')
        elif error_telefono:
            messages.error(request, error_telefono)
        elif Socio.objects.filter(ci=ci).exists():
            messages.error(request, f'Ya existe un socio con CI {ci}.')
        elif codigo and Socio.objects.filter(codigo_cliente__iexact=codigo).exists():
            messages.error(request, f'El código de cliente "{codigo}" ya está en uso por otro socio. Usa un código distinto.')
        else:
            from datetime import date
            try:
                socio = Socio.objects.create(
                    ci=ci,
                    nombre_completo=nombre,
                    codigo_cliente=codigo or None,
                    telefono=telefono,
                    estado=estado,
                    observacion_retiro=observacion_retiro or None,
                    fecha_retiro=date.today() if estado == 'RETIRADO' else None,
                )
            except IntegrityError:
                messages.error(request, f'El código de cliente "{codigo}" ya está en uso por otro socio. Usa un código distinto.')
                return render(request, 'socios/form.html', contexto_form_socio('Crear'))

            if cobrar_afiliacion:
                tarifa = Tarifa.objects.filter(activa=True).order_by('-id_tarifa').first()
                Afiliacion.objects.create(
                    socio=socio,
                    tipo='NUEVO',
                    monto=tarifa.costo_afiliacion if tarifa else Decimal('0.00'),
                    fecha_pago=parse_date(fecha_afiliacion) or date.today(),
                    registrado_por=request.user,
                )
                messages.success(request, f'Socio {nombre} creado correctamente, con afiliación registrada.')
            else:
                messages.success(request, f'Socio {nombre} creado correctamente.')

            return redirect('socios_lista')

    return render(request, 'socios/form.html', contexto_form_socio('Crear'))


@login_required
@es_solo_admin
def socio_editar(request, pk):
    socio = get_object_or_404(Socio, pk=pk)

    if request.method == 'POST':
        ci = request.POST.get('ci', '').strip()
        nombre = request.POST.get('nombre_completo', '').strip()
        codigo = request.POST.get('codigo_cliente', '').strip()
        telefono, error_telefono = armar_telefono_socio(request.POST)
        estado = request.POST.get('estado', 'ACTIVO').strip()
        observacion_retiro = request.POST.get('observacion_retiro', '').strip()

        if not ci or not nombre:
            messages.error(request, 'CI y nombre completo son obligatorios.')
        elif error_telefono:
            messages.error(request, error_telefono)
        elif Socio.objects.filter(ci=ci).exclude(pk=socio.pk).exists():
            messages.error(request, f'Ya existe otro socio con CI {ci}.')
        elif codigo and Socio.objects.filter(codigo_cliente__iexact=codigo).exclude(pk=socio.pk).exists():
            messages.error(request, f'El código de cliente "{codigo}" ya está en uso por otro socio. Usa un código distinto.')
        else:
            from datetime import date
            socio.ci = ci
            socio.nombre_completo = nombre
            socio.codigo_cliente = codigo or None
            socio.telefono = telefono
            socio.estado = estado
            socio.observacion_retiro = observacion_retiro or None

            if estado == 'RETIRADO':
                if not socio.fecha_retiro:
                    socio.fecha_retiro = date.today()
            else:
                socio.fecha_retiro = None

            try:
                socio.save()
            except IntegrityError:
                messages.error(request, f'El código de cliente "{codigo}" ya está en uso por otro socio. Usa un código distinto.')
                return render(request, 'socios/form.html', contexto_form_socio('Editar', socio))

            messages.success(request, 'Socio actualizado correctamente.')
            return redirect('socios_lista')

    return render(request, 'socios/form.html', contexto_form_socio('Editar', socio))



@login_required
@es_admin_o_tesorero
def socio_detalle(request, pk):
    socio = get_object_or_404(Socio, pk=pk)
    medidores = Medidor.objects.filter(
        Q(socio=socio) | Q(co_titulares=socio)
    ).distinct()
    
    # Aquí estaba el error, cambiamos Recibo por Cobro
    recibos = Cobro.objects.filter(socio=socio).order_by('-fecha_emision')

    estados_deuda = ['Pendiente', 'En Revision', 'En Revisión', 'Vencido']
    deuda_total = recibos.filter(
        estado_pago__in=estados_deuda
    ).aggregate(total=Sum('monto_total'))['total'] or Decimal('0.00')

    return render(request, 'socios/detalle.html', {
        'socio': socio,
        'medidores': medidores,
        'recibos': recibos, # Mantenemos la variable en minúscula para no romper el HTML
        'deuda_total': deuda_total,
        'historial_medidores': _historial_por_medidor(socio, medidores, estados_deuda),
    })


def _historial_por_medidor(socio, medidores, estados_deuda):
    """
    Historial de cobros separado por medidor (un socio puede tener varias
    casas), del mes más reciente al más antiguo y agrupado por año, para
    que se vea claro qué cobro es de qué casa.

    Devuelve: [{'medidor', 'es_cotitular', 'deuda', 'anios': [{'anio', 'recibos'}]}]
    """
    cobros = (Cobro.objects
              .filter(lectura__medidor__in=medidores)
              .select_related('lectura', 'lectura__medidor')
              .prefetch_related('pagos')
              .order_by('-lectura__periodo'))

    por_medidor = {m.pk: [] for m in medidores}
    for cobro in cobros:
        # Último pago aprobado: cuándo y cómo se pagó.
        cobro.pago_aprobado = next((p for p in cobro.pagos.all() if p.estado == 'Aprobado'), None)
        por_medidor[cobro.lectura.medidor_id].append(cobro)

    historial = []
    for medidor in medidores:
        anios = []
        for cobro in por_medidor[medidor.pk]:
            anio = cobro.lectura.periodo[:4]
            if not anios or anios[-1]['anio'] != anio:
                anios.append({'anio': anio, 'recibos': [], 'total': Decimal('0.00'), 'consumo': Decimal('0.00')})
            anios[-1]['recibos'].append(cobro)
            anios[-1]['total'] += cobro.monto_total
            anios[-1]['consumo'] += cobro.lectura.consumo_cubos
        historial.append({
            'medidor': medidor,
            'es_cotitular': medidor.socio_id != socio.pk,
            'deuda': sum((c.monto_total for c in por_medidor[medidor.pk]
                          if c.estado_pago in estados_deuda), Decimal('0.00')),
            'anios': anios,
        })
    return historial
@login_required
@es_admin_o_tesorero
def socio_eliminar(request, pk):
    """Marca el socio como RETIRADO — nunca elimina el registro."""
    socio = get_object_or_404(Socio, pk=pk)
    if request.method == 'POST':
        from datetime import date
        socio.estado = 'RETIRADO'
        if not socio.fecha_retiro:
            socio.fecha_retiro = date.today()
        socio.save()
        messages.success(request, f'Socio {socio.nombre_completo} marcado como retirado.')
        return redirect('socios_lista')
    return render(request, 'socios/confirmar_eliminar.html', {'socio': socio})
@login_required
@es_solo_admin
def socio_crear_usuario_movil(request, pk):
    socio = get_object_or_404(Socio, pk=pk)

    if socio.usuario:
        messages.warning(request, 'Este socio ya tiene un usuario móvil asociado.')
        return redirect('socio_detalle', pk=socio.pk)

    if not socio.ci:
        messages.error(request, 'El socio no tiene CI registrado. No se puede crear usuario móvil.')
        return redirect('socio_detalle', pk=socio.pk)

    # En las juntas nuevas el usuario es "<junta>.<CI>" (el mismo CI puede
    # estar en otra junta); en Paraíso sigue siendo el CI solo.
    junta = request.junta or socio.junta
    username = junta.usuario_socio(socio.ci)

    if Usuario.todos.filter(username=username).exists():
        messages.error(
            request,
            f'Ya existe un usuario con el nombre "{username}". Revisa usuarios antes de continuar.'
        )
        return redirect('socio_detalle', pk=socio.pk)

    if hasattr(Usuario, 'ci') and Usuario.objects.filter(ci=socio.ci).exists():
        messages.error(
            request,
            f'Ya existe un usuario registrado con el CI {socio.ci}.'
        )
        return redirect('socio_detalle', pk=socio.pk)

    if request.method == 'POST':
        usuario = Usuario.objects.create_user(
            username=username,
            password=socio.ci.strip(),
            first_name=socio.nombre_completo,
            junta=junta,
        )

        usuario.rol = 'socio'

        if hasattr(usuario, 'ci'):
            usuario.ci = socio.ci

        if hasattr(usuario, 'activo'):
            usuario.activo = True

        usuario.is_active = True
        usuario.save()

        socio.usuario = usuario
        socio.save()

        messages.success(
            request,
            f'Usuario móvil creado correctamente. En la app entra con su CI: {socio.ci.strip()} '
            f'| Contraseña temporal: {socio.ci.strip()}'
        )
        return redirect('socio_detalle', pk=socio.pk)

    return render(request, 'socios/crear_usuario_movil.html', {
        'socio': socio,
        'username': username,
    })
@login_required
@es_admin_o_tesorero
def socio_estado_cuenta(request, pk):
    from datetime import date
    socio = get_object_or_404(Socio, pk=pk)
    anio = request.GET.get('anio', date.today().year)

    # Medidores del socio
    medidores = Medidor.objects.filter(
        Q(socio=socio) | Q(co_titulares=socio)
    ).distinct()

    # Cobros de la gestión seleccionada
    recibos = Cobro.objects.select_related('lectura', 'lectura__medidor').filter(
        socio=socio,
        lectura__periodo__startswith=str(anio)
    ).order_by('lectura__periodo')

    # Pagos realizados dentro de la misma gestión
    pagos = Pago.objects.filter(
        recibo__socio=socio,
        recibo__lectura__periodo__startswith=str(anio),
        estado='Aprobado'
    )

    # Cálculos y agregaciones
    consumo_total = Decimal('0.00')
    total_emitido = Decimal('0.00')
    total_retrasos = Decimal('0.00')

    for recibo in recibos:
        recibo.aplicar_recargo_automatico()
        consumo_total += recibo.lectura.consumo_cubos
        total_emitido += recibo.monto_total
        total_retrasos += recibo.recargo_falta_pago

    total_pagado = pagos.aggregate(t=Sum('monto_pagado'))['t'] or Decimal('0.00')
    total_pendiente = total_emitido - total_pagado
    if total_pendiente < Decimal('0.00'):
        total_pendiente = Decimal('0.00')

    return render(request, 'socios/estado_cuenta.html', {
        'socio': socio,
        'medidores': medidores,
        'recibos': recibos,
        'anio': anio,
        'consumo_total': consumo_total,
        'total_emitido': total_emitido,
        'total_pagado': total_pagado,
        'total_retrasos': total_retrasos,
        'total_pendiente': total_pendiente,
        'usuario_emisor': request.user,  # Pasa el usuario autenticado para la firma
    })
# =============================================================
# MEDIDORES
# LISTA Y DETALLE: ADMIN / TESORERO / LECTOR
# CREAR, EDITAR, ELIMINAR: SOLO ADMIN / TESORERO
# =============================================================

@login_required
@es_admin_tesorero_o_lector
def medidores_lista(request):
    q = request.GET.get('q', '').strip()

    medidores = Medidor.objects.select_related('socio').prefetch_related('co_titulares').all()

    if q:
        medidores = medidores.filter(
            Q(numero_medidor__icontains=q) |
            Q(socio__nombre_completo__icontains=q) |
            Q(socio__ci__icontains=q) |
            Q(co_titulares__nombre_completo__icontains=q) |
            Q(co_titulares__ci__icontains=q) |
            Q(manzano__icontains=q) |
            Q(parcela__icontains=q)
        ).distinct()

    return render(request, 'medidores/lista.html', {
        'medidores': medidores,
        'q': q,
    })


@login_required
@es_admin_tesorero_o_lector
def medidor_detalle(request, pk):
    medidor = get_object_or_404(
        Medidor.objects.select_related('socio').prefetch_related('co_titulares'),
        pk=pk
    )

    lecturas = Lectura.objects.filter(medidor=medidor).order_by('-fecha_lectura')
    recibos = Cobro.objects.filter(lectura__medidor=medidor).order_by('-fecha_emision')

    return render(request, 'medidores/detalle.html', {
        'medidor': medidor,
        'lecturas': lecturas,
        'recibos': recibos,
    })


@login_required
@es_solo_admin
def medidor_crear(request):
    socios = Socio.objects.all()

    if request.method == 'POST':
        socio_id = request.POST.get('socio')
        numero_medidor = request.POST.get('numero_medidor', '').strip()
        manzano = request.POST.get('manzano', '').strip()
        parcela = request.POST.get('parcela', '').strip()
        estado = request.POST.get('estado', 'Activo')
        co_titulares_ids = request.POST.getlist('co_titulares')

        socio = get_object_or_404(Socio, pk=socio_id)

        if numero_medidor and Medidor.objects.filter(numero_medidor=numero_medidor).exists():
            messages.error(request, f'Ya existe un medidor con número {numero_medidor}.')
        else:
            medidor = Medidor.objects.create(
                socio=socio,
                numero_medidor=numero_medidor or None,
                manzano=manzano or None,
                parcela=parcela or None,
                estado=estado,
            )

            if co_titulares_ids:
                medidor.co_titulares.set(co_titulares_ids)

            messages.success(request, 'Medidor creado correctamente.')
            return redirect('medidores_lista')

    return render(request, 'medidores/form.html', {
        'accion': 'Crear',
        'socios': socios,
    })


@login_required
@es_solo_admin
def medidor_editar(request, pk):
    medidor = get_object_or_404(Medidor, pk=pk)
    socios = Socio.objects.all()

    if request.method == 'POST':
        socio_id = request.POST.get('socio')
        numero_medidor = request.POST.get('numero_medidor', '').strip()
        manzano = request.POST.get('manzano', '').strip()
        parcela = request.POST.get('parcela', '').strip()
        estado = request.POST.get('estado', 'Activo')
        co_titulares_ids = request.POST.getlist('co_titulares')
        cobrar_afiliacion = request.POST.get('cobrar_afiliacion') == 'on'
        fecha_afiliacion = request.POST.get('fecha_afiliacion', '').strip()

        if numero_medidor and Medidor.objects.filter(numero_medidor=numero_medidor).exclude(pk=medidor.pk).exists():
            messages.error(request, f'Ya existe otro medidor con número {numero_medidor}.')
        else:
            nuevo_socio = get_object_or_404(Socio, pk=socio_id)
            cambio_titular = medidor.socio_id != nuevo_socio.pk

            medidor.socio = nuevo_socio
            medidor.numero_medidor = numero_medidor or None
            medidor.manzano = manzano or None
            medidor.parcela = parcela or None
            medidor.estado = estado
            medidor.cambiado_por = request.user  # por si cambió el número (CambioMedidor)
            medidor.save()
            medidor.co_titulares.set(co_titulares_ids)

            if cambio_titular and cobrar_afiliacion:
                if hasattr(nuevo_socio, 'afiliacion'):
                    messages.warning(
                        request,
                        f'{nuevo_socio.nombre_completo} ya tiene una afiliación registrada; '
                        'no se creó una nueva.'
                    )
                else:
                    tarifa = Tarifa.objects.filter(activa=True).order_by('-id_tarifa').first()
                    Afiliacion.objects.create(
                        socio=nuevo_socio,
                        medidor=medidor,
                        tipo='TRANSFERENCIA',
                        monto=tarifa.costo_afiliacion if tarifa else Decimal('0.00'),
                        fecha_pago=parse_date(fecha_afiliacion) or date.today(),
                        registrado_por=request.user,
                    )
                    messages.success(request, 'Medidor actualizado y afiliación de transferencia registrada.')
                    return redirect('medidores_lista')

            messages.success(request, 'Medidor actualizado correctamente.')
            return redirect('medidores_lista')

    return render(request, 'medidores/form.html', {
        'accion': 'Editar',
        'medidor': medidor,
        'socios': socios,
    })


@login_required
@es_admin_o_tesorero
def medidor_eliminar(request, pk):
    medidor = get_object_or_404(Medidor, pk=pk)

    if request.method == 'POST':
        medidor.delete()
        messages.success(request, 'Medidor eliminado correctamente.')
        return redirect('medidores_lista')

    return render(request, 'medidores/confirmar_eliminar.html', {'medidor': medidor})

# =============================================================
# LECTURAS
#AJAX
# =============================================================
@login_required
@es_admin_tesorero_o_lector
def ajax_datos_medidor(request, pk):
    medidor = get_object_or_404(
        Medidor.objects.select_related('socio'),
        pk=pk
    )

    ultima_lectura = Lectura.objects.filter(
        medidor=medidor
    ).order_by('-fecha_lectura').first()

    lectura_anterior = '0.00'
    ultimo_periodo = ''

    if ultima_lectura:
        lectura_anterior = str(ultima_lectura.lectura_actual)
        ultimo_periodo = ultima_lectura.periodo

    data = {
        'id_medidor': str(medidor.pk),
        'numero_medidor': medidor.numero_medidor or '',
        'socio_id': str(medidor.socio.pk),
        'socio_nombre': medidor.socio.nombre_completo,
        'socio_ci': medidor.socio.ci,
        'codigo_cliente': medidor.socio.codigo_cliente or '',
        'manzano': medidor.manzano or '',
        'parcela': medidor.parcela or '',
        'estado': medidor.estado,
        'lectura_anterior': lectura_anterior,
        'ultimo_periodo': ultimo_periodo,
    }

    return JsonResponse(data)
# =============================================================
# LECTURAS
# LISTA, CREAR, DETALLE: ADMIN / TESORERO / LECTOR
# EDITAR, ELIMINAR: SOLO ADMIN / TESORERO
# =============================================================

# =============================================================
# BUSCADOR (lecturas y pagos)
# =============================================================

MESES_NOMBRE = [
    ('01', 'Enero'), ('02', 'Febrero'), ('03', 'Marzo'), ('04', 'Abril'),
    ('05', 'Mayo'), ('06', 'Junio'), ('07', 'Julio'), ('08', 'Agosto'),
    ('09', 'Septiembre'), ('10', 'Octubre'), ('11', 'Noviembre'), ('12', 'Diciembre'),
]
# "set" y "setiembre" también se usan en Bolivia para septiembre.
_PREFIJOS_MES = {nombre.lower()[:3]: num for num, nombre in MESES_NOMBRE}
_PREFIJOS_MES['set'] = '09'


def _mes_de_palabra(palabra):
    """'nov', 'noviembre', 'Setiembre' -> '11'/'09'. None si no es un mes."""
    palabra = palabra.lower()
    if len(palabra) < 3 or not palabra.isalpha():
        return None
    num = _PREFIJOS_MES.get(palabra[:3])
    if num is None:
        return None
    nombre = dict(MESES_NOMBRE)[num].lower()
    # Que la palabra sea el inicio del nombre ('novi' sí, 'novedad' no).
    if nombre.startswith(palabra) or (num == '09' and 'setiembre'.startswith(palabra)):
        return num
    return None


def _filtro_busqueda(q, campo_periodo, campos_texto, campo_numero_recibo=None):
    """
    Arma el filtro del buscador. Cada palabra escrita tiene que aparecer en
    algún dato (nombre, CI, código, medidor...). Si la palabra es un mes
    ("noviembre", "nov"), un año ("2026") o un periodo ("11/2026",
    "2026-11"), también se compara con el periodo. Así "juan nov 2026"
    encuentra las de Juan de noviembre de 2026. "#125" busca exactamente
    el recibo N.º 125 (sin el #, "125" también encontraría el medidor 1250).
    """
    filtro = Q()
    for palabra in q.split():
        if campo_numero_recibo and re.fullmatch(r'#\d+', palabra):
            filtro &= Q(**{campo_numero_recibo: int(palabra[1:])})
            continue
        palabra = palabra.lstrip('#')
        if not palabra:
            continue
        opciones = Q()
        for campo in campos_texto:
            opciones |= Q(**{f'{campo}__icontains': palabra})

        mes = _mes_de_palabra(palabra)
        if mes:
            opciones |= Q(**{f'{campo_periodo}__endswith': f'-{mes}'})
        elif re.fullmatch(r'\d{4}', palabra):
            opciones |= Q(**{f'{campo_periodo}__startswith': palabra})
        else:
            m = re.fullmatch(r'(\d{1,2})[/\-.](\d{4})', palabra)       # 11/2026
            if m:
                opciones |= Q(**{campo_periodo: f'{m.group(2)}-{int(m.group(1)):02d}'})
            m = re.fullmatch(r'(\d{4})[/\-.](\d{1,2})', palabra)       # 2026-11
            if m:
                opciones |= Q(**{campo_periodo: f'{m.group(1)}-{int(m.group(2)):02d}'})
        filtro &= opciones
    return filtro


def _filtro_mes_anio(mes, anio, campo_periodo):
    """Filtro de las listas Mes / Año (cualquiera de los dos puede ir vacío)."""
    filtro = Q()
    if re.fullmatch(r'\d{2}', mes or ''):
        filtro &= Q(**{f'{campo_periodo}__endswith': f'-{mes}'})
    if re.fullmatch(r'\d{4}', anio or ''):
        filtro &= Q(**{f'{campo_periodo}__startswith': anio})
    return filtro


def _anios_de_lecturas():
    """Años que tienen lecturas, del más reciente al más antiguo (para la lista Año)."""
    periodos = Lectura.objects.values_list('periodo', flat=True)
    return sorted({p[:4] for p in periodos if p and p[:4].isdigit()}, reverse=True)


@login_required
@es_admin_tesorero_o_lector
def lecturas_lista(request):
    q = request.GET.get('q', '').strip()
    mes = request.GET.get('mes', '').strip()
    anio = request.GET.get('anio', '').strip()

    lecturas = Lectura.objects.select_related('medidor', 'medidor__socio', 'creado_por').all()

    if q:
        lecturas = lecturas.filter(_filtro_busqueda(q, 'periodo', [
            'medidor__numero_medidor',
            'medidor__manzano',
            'medidor__parcela',
            'medidor__socio__nombre_completo',
            'medidor__socio__ci',
            'medidor__socio__codigo_cliente',
        ]))
    lecturas = lecturas.filter(_filtro_mes_anio(mes, anio, 'periodo'))

    return render(request, 'lecturas/lista.html', {
        'lecturas': lecturas,
        'total': lecturas.count(),
        'q': q,
        'mes': mes,
        'anio': anio,
        'meses': MESES_NOMBRE,
        'anios': _anios_de_lecturas(),
    })
@login_required
@es_admin_tesorero_o_lector
def lectura_crear(request):
    socios = Socio.objects.all().order_by('nombre_completo')
    medidores = Medidor.objects.select_related('socio').filter(
        estado='Activo'
    ).order_by('socio__nombre_completo', 'numero_medidor')

    if request.method == 'POST':
        medidor_id = request.POST.get('medidor')
        periodo = request.POST.get('periodo', '').strip()
        lectura_anterior = request.POST.get('lectura_anterior', '0')
        lectura_actual = request.POST.get('lectura_actual', '0')
        observacion = request.POST.get('observacion', '').strip()
        foto = request.FILES.get('foto_evidencia')

        if not medidor_id:
            messages.error(request, 'Debe seleccionar un medidor.')
            return redirect('lectura_crear')

        if not periodo:
            messages.error(request, 'Debe seleccionar el periodo.')
            return redirect('lectura_crear')

        medidor = get_object_or_404(Medidor, pk=medidor_id)

        # 1. Evitar lectura duplicada en el mismo mes
        if Lectura.objects.filter(medidor=medidor, periodo=periodo).exists():
            messages.error(
                request,
                f'Ya existe una lectura registrada para este medidor en {periodo_nombre(periodo)}.'
            )
            return redirect('lectura_crear')

        # 2. Verificar si se está saltando meses
        ultima_lectura = Lectura.objects.filter(
            medidor=medidor
        ).order_by('-periodo').first()

        if ultima_lectura:
            ultimo_periodo = ultima_lectura.periodo
            fecha_ultimo = periodo_a_fecha(ultimo_periodo)
            fecha_nuevo = periodo_a_fecha(periodo)

            if fecha_nuevo <= fecha_ultimo:
                messages.error(
                    request,
                    f'No se puede registrar {periodo_nombre(periodo)} porque la última lectura registrada '
                    f'de este medidor corresponde a {periodo_nombre(ultimo_periodo)}.'
                )
                return redirect('lectura_crear')

            periodo_esperado = siguiente_periodo(ultimo_periodo)

            if periodo != periodo_esperado:
                faltantes = obtener_periodos_faltantes(ultimo_periodo, periodo)
                faltantes_texto = ', '.join([periodo_nombre(p) for p in faltantes])

                messages.error(
                    request,
                    f'No puedes registrar {periodo_nombre(periodo)} todavía. '
                    f'Primero falta registrar: {faltantes_texto}.'
                )
                return redirect('lectura_crear')

        try:
            if ultima_lectura:
                # Ya existe una lectura previa para este medidor: la lectura anterior
                # NUNCA se toma del POST, se recalcula aquí para que no pueda ser
                # alterada desde el navegador (el campo del form es solo lectura).
                lectura_anterior_decimal = ultima_lectura.lectura_actual
            else:
                # Es la PRIMERA lectura que se registra para este medidor: en este
                # único caso sí se permite que el usuario ingrese manualmente la
                # lectura anterior (ej: consumo acumulado antes de entrar al sistema).
                try:
                    lectura_anterior_decimal = Decimal(lectura_anterior)
                except (InvalidOperation, ValueError):
                    messages.error(request, 'La lectura anterior ingresada no es válida.')
                    return redirect('lectura_crear')

                if lectura_anterior_decimal < 0:
                    messages.error(request, 'La lectura anterior no puede ser negativa.')
                    return redirect('lectura_crear')

            lectura_actual_decimal = Decimal(lectura_actual)

            if lectura_actual_decimal < lectura_anterior_decimal:
                messages.error(request, 'La lectura actual no puede ser menor que la lectura anterior.')
                return redirect('lectura_crear')

            lectura = Lectura(
                medidor=medidor,
                periodo=periodo,
                lectura_anterior=lectura_anterior_decimal,
                lectura_actual=lectura_actual_decimal,
                creado_por=request.user,
            )

            if hasattr(lectura, 'observacion'):
                lectura.observacion = observacion

            if foto:
                lectura.foto_evidencia = foto

            lectura.full_clean()
            lectura.save()

            messages.success(
                request,
                f'Lectura de {periodo_nombre(periodo)} registrada correctamente. El cobro se generó automáticamente.'
            )
            return redirect('lecturas_lista')

        except Exception as e:
            messages.error(request, f'Error al registrar la lectura: {e}')

    return render(request, 'lecturas/form.html', {
        'accion': 'Crear',
        'socios': socios,
        'medidores': medidores,
    })
@login_required
@es_admin_tesorero_o_lector
def lectura_detalle(request, pk):
    lectura = get_object_or_404(
        Lectura.objects.select_related('medidor', 'medidor__socio'),
        pk=pk
    )

    recibo = getattr(lectura, 'recibo', None)

    return render(request, 'lecturas/detalle.html', {
        'lectura': lectura,
        'recibo': recibo,
    })


def _motivo_no_editable(lectura):
    """
    Devuelve por qué no se puede corregir esta lectura, o '' si sí se puede.

    Si el cobro de la lectura ya está pagado (o tiene un comprobante
    esperando revisión), cambiar la lectura cambiaría el monto de un cobro
    que el socio ya pagó: quedaría saldo a favor o en contra. Por eso se
    bloquea; primero hay que rechazar ese pago.
    """
    cobro = getattr(lectura, 'recibo', None)
    if cobro is None:
        return ''
    if cobro.estado_pago == 'Cancelado' or cobro.pagos.filter(estado='Aprobado').exists():
        return (f'El cobro N.º {cobro.numero_recibo} de esta lectura ya tiene un pago aprobado. '
                'Para corregirla, primero rechaza ese pago desde el detalle del cobro.')
    if cobro.pagos.filter(estado='En Revision').exists():
        return (f'El cobro N.º {cobro.numero_recibo} tiene un comprobante esperando revisión. '
                'Revísalo (apruébalo o recházalo) antes de corregir la lectura.')
    return ''


def _aplicar_reconexion(cobro):
    """
    Suma la reconexión al medidor del cobro si ya junta 3 cobros impagos.
    Si el cobro modificado es este mismo, lo recarga para no pisar el
    cambio al guardarlo después.
    """
    modificado = Cobro.aplicar_reconexion_automatica(cobro.lectura.medidor_id)
    if modificado is not None and modificado.pk == cobro.pk:
        cobro.refresh_from_db()


def _recalcular_cobro_de_lectura(lectura):
    """Vuelve a calcular el monto y el estado del cobro con la lectura corregida."""
    cobro = getattr(lectura, 'recibo', None)
    if cobro is None:
        return None
    # El cobro guarda en memoria la lectura vieja: se refresca para que
    # Cobro.save() calcule el importe con el consumo nuevo.
    cobro.lectura = lectura
    cobro.save()
    cobro.actualizar_estado_por_pagos()
    cobro.aplicar_recargo_automatico()
    return cobro


@login_required
@es_solo_admin
def lectura_editar(request, pk):
    """
    Corrige una lectura mal escrita (solo el administrador).

    Solo se corrigen los números, la observación y la foto: el medidor y el
    periodo no cambian, porque de ellos depende a qué socio y a qué mes se
    le cobra. Al guardar se recalcula el cobro de esta lectura y, si la
    lectura del mes siguiente había tomado como "anterior" el número
    equivocado, también se corrige esa y su cobro.
    """
    lectura = get_object_or_404(
        Lectura.objects.select_related('medidor', 'medidor__socio'), pk=pk
    )
    motivo_bloqueo = _motivo_no_editable(lectura)
    # El pago que bloquea la corrección, para poner un botón que lleve
    # directo a rechazarlo (o revisarlo) sin tener que ir a buscarlo.
    pago_bloqueo = None
    if motivo_bloqueo:
        pago_bloqueo = (lectura.recibo.pagos.filter(estado='Aprobado').first()
                        or lectura.recibo.pagos.filter(estado='En Revision').first())

    # La lectura del mes siguiente de este medidor (si existe).
    siguiente = (Lectura.objects.filter(medidor=lectura.medidor, periodo__gt=lectura.periodo)
                 .order_by('periodo').first())

    if request.method == 'POST' and not motivo_bloqueo:
        actual_vieja = lectura.lectura_actual
        try:
            lectura_anterior = Decimal(request.POST.get('lectura_anterior', '').strip())
            lectura_actual = Decimal(request.POST.get('lectura_actual', '').strip())
        except (InvalidOperation, ValueError):
            lectura_anterior = lectura_actual = None

        if lectura_anterior is None or lectura_anterior < 0 or lectura_actual < 0:
            messages.error(request, 'Escribe las lecturas como números positivos.')
        elif lectura_actual < lectura_anterior:
            messages.error(request, 'La lectura actual no puede ser menor que la lectura anterior.')
        elif (siguiente and siguiente.lectura_anterior == actual_vieja
              and lectura_actual > siguiente.lectura_actual):
            messages.error(
                request,
                f'La lectura actual ({lectura_actual}) no puede ser mayor que la del mes siguiente '
                f'({siguiente.periodo}: {siguiente.lectura_actual} m³). Corrige primero esa lectura.'
            )
        else:
            avisos = []
            with transaction.atomic():
                lectura.lectura_anterior = lectura_anterior
                lectura.lectura_actual = lectura_actual
                lectura.observacion = request.POST.get('observacion', '').strip() or None
                foto = request.FILES.get('foto_evidencia')
                if foto:
                    lectura.foto_evidencia = foto
                lectura.save()
                cobro = _recalcular_cobro_de_lectura(lectura)
                if cobro:
                    avisos.append(f'El cobro N.º {cobro.numero_recibo} quedó en Bs {cobro.monto_total}.')

                # Si el mes siguiente partió del número equivocado, se arrastra la corrección.
                if (siguiente and siguiente.lectura_anterior == actual_vieja
                        and actual_vieja != lectura_actual):
                    bloqueo_sig = _motivo_no_editable(siguiente)
                    if bloqueo_sig:
                        avisos.append(f'Ojo: la lectura de {siguiente.periodo} sigue con lectura anterior '
                                      f'{actual_vieja} porque su cobro ya está pagado o en revisión.')
                    else:
                        siguiente.lectura_anterior = lectura_actual
                        siguiente.save()
                        cobro_sig = _recalcular_cobro_de_lectura(siguiente)
                        texto = f'También se corrigió la lectura anterior de {siguiente.periodo}'
                        if cobro_sig:
                            texto += f' (su cobro N.º {cobro_sig.numero_recibo} quedó en Bs {cobro_sig.monto_total})'
                        avisos.append(texto + '.')

            messages.success(request, ' '.join(['Lectura corregida.'] + avisos))
            return redirect('lecturas_lista')

    return render(request, 'lecturas/editar.html', {
        'lectura': lectura,
        'recibo': getattr(lectura, 'recibo', None),
        'siguiente': siguiente,
        'motivo_bloqueo': motivo_bloqueo,
        'pago_bloqueo': pago_bloqueo,
    })


@login_required
@es_admin_o_tesorero
def lectura_eliminar(request, pk):
    lectura = get_object_or_404(Lectura, pk=pk)

    if request.method == 'POST':
        lectura.delete()
        messages.success(request, 'Lectura eliminada correctamente.')
        return redirect('lecturas_lista')

    return render(request, 'lecturas/confirmar_eliminar.html', {'lectura': lectura})


def _comprimir_para_ocr(imagen_pil):
    """
    Redimensiona y comprime una imagen PIL para subirla a OCR.space (bajo 1MB).

    Usamos una resolución más alta que antes (hasta 2000px, antes 1200px):
    el número de serie del medidor (letras grandes) se leía bien incluso
    achicado, pero los dígitos del odómetro (mucho más chicos) se pixelaban
    demasiado y el OCR los confundía entre sí (ej: 3 con 5). Con más
    resolución, esos dígitos chicos llegan más nítidos.
    """
    if imagen_pil.mode in ("RGBA", "P"):
        imagen_pil = imagen_pil.convert("RGB")

    imagen_redim = imagen_pil.copy()
    imagen_redim.thumbnail((2000, 2000))

    limite_bytes = 950 * 1024  # dejamos margen bajo el límite de 1MB de OCR.space
    buffer = None
    for calidad in (85, 75, 65, 50, 35):
        buffer = io.BytesIO()
        imagen_redim.save(buffer, format="JPEG", quality=calidad)
        if len(buffer.getvalue()) <= limite_bytes:
            break

    return buffer.getvalue()


def _pedir_ocr_space(imagen_bytes, motor='2'):
    """
    Llamada cruda a la API de OCR.space para una sola imagen ya lista para
    subir, con el motor de reconocimiento indicado ('1' o '2' — cada uno
    puede leer distinto la misma imagen).
    """
    api_key = config('OCR_SPACE_API_KEY', default='').strip()
    url_api = 'https://api.ocr.space/parse/image'

    if not api_key:
        return {
            'exitoso': False,
            'error': 'El servicio de detección automática no está configurado (falta OCR_SPACE_API_KEY). Usa el Modo Manual mientras tanto.',
        }

    payload = {
        'apikey': api_key,
        'language': 'eng',
        'isOverlayRequired': False,
        'scale': True,
        'OCREngine': motor,
    }

    try:
        files = {'image': ('foto.jpg', imagen_bytes, 'image/jpeg')}
        respuesta = requests.post(url_api, files=files, data=payload, timeout=15)

        # Si OCR.space devuelve error, mostramos el motivo REAL que manda en el cuerpo,
        # no solo "400 Bad Request" genérico de requests.
        if respuesta.status_code != 200:
            print(f"--- OCR.SPACE RECHAZÓ EL REQUEST (status {respuesta.status_code}) ---\n{respuesta.text}\n---")
            return {
                'exitoso': False,
                'error': f'El servicio OCR rechazó la imagen ({respuesta.status_code}). Detalle: {respuesta.text[:200]}',
            }

        datos = respuesta.json()

        if datos.get('IsErroredOnProcessing'):
            return {'exitoso': False, 'error': datos.get('ErrorMessage', ['Error OCR'])[0]}

        resultados = datos.get('ParsedResults', [])
        if not resultados:
            return {'exitoso': False, 'error': 'No se detectó texto en la imagen.'}

        texto = resultados[0].get('ParsedText', '')

        print(f"--- TEXTO DETECTADO OCR.SPACE (motor {motor}) ---\n{texto}\n---------------------------------")
        return {'exitoso': True, 'texto': texto}

    except requests.exceptions.Timeout:
        return {'exitoso': False, 'error': 'El internet está lento. Intente de nuevo.'}
    except Exception as e:
        print(f"--- ERROR OCR.SPACE: {e} ---")
        return {'exitoso': False, 'error': 'No se pudo procesar la imagen. Intenta de nuevo o usa el Modo Manual.'}


def _contar_medidores_que_calzan(texto, numeros_medidores_activos):
    """Cuenta cuántos medidores registrados calzan EXACTO con algún token del texto detectado."""
    tokens = set(re.findall(r'[A-Z0-9]{5,}', texto.upper()))
    return sum(1 for num in numeros_medidores_activos if num in tokens)


# El odómetro de los medidores tiene 7 dígitos: los 5 primeros (negros)
# son los metros cúbicos y los 2 últimos (rojos) son decimales que NO se
# cobran. Ej: "0048327" -> 483 m³.
ODOMETRO_DIGITOS = 7
ODOMETRO_DECIMALES = 2

# Letras que el OCR suele devolver en lugar de un dígito del odómetro.
_LETRAS_POR_DIGITOS = str.maketrans({
    'O': '0', 'o': '0', 'Q': '0', 'D': '0',
    'I': '1', 'l': '1', '|': '1',
    'Z': '2', 'S': '5', 'B': '8',
})


def _secuencias_de_digitos(texto, numero_medidor):
    """
    Devuelve (sueltas, unidas): los bloques de dígitos del texto tal como
    los separó el OCR, y los que resultan de unir bloques vecinos de una
    misma línea ("0 0 4 8 3 2 7" o "00483 27" son el odómetro "0048327").
    El número de serie del medidor se quita antes para que sus dígitos no
    se confundan con la lectura.
    """
    if numero_medidor:
        texto = re.sub(re.escape(numero_medidor), ' ', texto, flags=re.IGNORECASE)

    def como_digitos(token):
        """El token convertido a dígitos, o None si no parece un número."""
        if not re.fullmatch(r'[0-9OoQDIl|ZSB]+', token):
            return None
        cantidad_digitos = sum(c.isdigit() for c in token)
        # Tiene que ser mayormente dígitos: así "ISO" o "BS" no pasan por número.
        if cantidad_digitos == 0 or cantidad_digitos < len(token) - cantidad_digitos:
            return None
        return token.translate(_LETRAS_POR_DIGITOS)

    sueltas, unidas = [], []
    for linea in texto.splitlines():
        seguidos = []
        for token in re.split(r'[\s.,]+', linea) + ['']:
            numero = como_digitos(token) if token else None
            if numero is not None:
                seguidos.append(numero)
                if numero not in sueltas:
                    sueltas.append(numero)
                continue
            if len(seguidos) > 1:
                union = ''.join(seguidos)
                if union not in unidas:
                    unidas.append(union)
            seguidos = []
    return sueltas, unidas


def _extraer_posible_lectura(texto, numero_medidor, lectura_anterior_val, techo_maximo):
    """
    Busca en el texto detectado la lectura del odómetro, en m³ enteros.

    Orden de preferencia:
      1. Un bloque de exactamente 7 dígitos: es el odómetro completo, se le
         quitan los 2 decimales del final.
      2. Un bloque de 5 dígitos: el odómetro sin los 2 decimales rojos (el
         OCR a veces no los ve porque están a medio girar).
      3. Cualquier otro número que calce en el rango lógico (método anterior).

    Solo se acepta un valor entre la lectura anterior y `techo_maximo`. Si
    `techo_maximo` es None (medidor sin lecturas previas) no hay rango con
    qué comparar: solo se aceptan los bloques de 7 o 5 dígitos.

    Devuelve el valor entero encontrado, o None si ninguno calza.
    """
    def en_rango(valor):
        if techo_maximo is None:
            return True
        return lectura_anterior_val <= valor <= techo_maximo

    sueltas, unidas = _secuencias_de_digitos(texto, numero_medidor)
    enteros = ODOMETRO_DIGITOS - ODOMETRO_DECIMALES

    for sec in sueltas + unidas:
        if len(sec) == ODOMETRO_DIGITOS and en_rango(int(sec[:enteros])):
            return int(sec[:enteros])

    for sec in sueltas + unidas:
        if len(sec) == enteros and en_rango(int(sec)):
            return int(sec)

    if techo_maximo is None:
        return None

    candidatos = []
    for sec in sueltas:
        if len(sec) > ODOMETRO_DIGITOS + 1:
            continue
        if en_rango(int(sec)):
            candidatos.append(int(sec))
        if len(sec) >= 4 and en_rango(int(sec[:-ODOMETRO_DECIMALES])):
            candidatos.append(int(sec[:-ODOMETRO_DECIMALES]))

    return min(candidatos) if candidatos else None


def llamar_ocr_space(foto_bytes):
    """
    Detecta el medidor probando las 4 orientaciones posibles (0°, 90°, 180°,
    270°) con el motor principal de OCR.space, deteniéndose apenas encuentra
    EXACTAMENTE un medidor conocido (eso ya funciona bien y rápido).

    Una vez encontrado el medidor, hace UN solo intento extra con el otro
    motor de OCR ("segunda opinión"), solo para la lectura del odómetro —
    no sigue insistiendo más que eso, para no demorar la respuesta.
    """
    try:
        imagen_original = Image.open(io.BytesIO(foto_bytes))
    except Exception:
        return {'exitoso': False, 'error': 'No se pudo leer la imagen. Intenta con otra foto.'}

    numeros_medidores_activos = {
        n.strip().upper()
        for n in Medidor.objects.filter(estado='Activo')
            .exclude(numero_medidor__isnull=True)
            .values_list('numero_medidor', flat=True)
        if n
    }

    variantes = {
        0: imagen_original,
        90: imagen_original.rotate(-90, expand=True),
        180: imagen_original.rotate(180, expand=True),
        270: imagen_original.rotate(90, expand=True),
    }

    mejor_resultado = None
    mejor_score = -1

    def _evaluar(texto):
        """Score: 2 = medidor + lectura válida, 1 = solo medidor, 0 = nada."""
        score = _contar_medidores_que_calzan(texto, numeros_medidores_activos)
        if score != 1:
            return score, None

        tokens = set(re.findall(r'[A-Z0-9]{5,}', texto.upper()))
        numero_medidor = next((n for n in numeros_medidores_activos if n in tokens), None)
        if not numero_medidor:
            return score, None

        medidor_obj = Medidor.objects.filter(numero_medidor__iexact=numero_medidor).first()
        if not medidor_obj:
            return score, None

        ultima = medidor_obj.lecturas.order_by('-fecha_lectura').first()
        lectura_anterior_val = ultima.lectura_actual if ultima else Decimal('0.00')
        techo_maximo = lectura_anterior_val + 50 if ultima else None

        if _extraer_posible_lectura(texto, numero_medidor, lectura_anterior_val, techo_maximo) is not None:
            return 2, numero_medidor
        return 1, numero_medidor

    # PASO 1: buscar el ángulo correcto con el motor principal (rápido: casi
    # siempre lo encuentra en el primer o segundo intento).
    for angulo in (0, 90, 180, 270):
        imagen_bytes_comprimida = _comprimir_para_ocr(variantes[angulo])
        resultado = _pedir_ocr_space(imagen_bytes_comprimida, motor='2')

        if not resultado.get('exitoso'):
            continue

        texto = resultado.get('texto', '')
        score, _ = _evaluar(texto)
        resultado['angulo'] = angulo
        resultado['motor'] = '2'

        if score > mejor_score:
            mejor_score = score
            mejor_resultado = resultado

        if score >= 1:
            # PASO 2 (solo 1 intento extra): probamos el otro motor EN ESE
            # MISMO ÁNGULO. Sirve de "segunda opinión" para la lectura del
            # odómetro: si los dos motores leen el mismo número, es confiable;
            # si leen distinto (ej: uno 483 y otro 485), se avisa al lector
            # para que lo verifique en vez de aceptar un dígito confundido.
            resultado_2 = _pedir_ocr_space(imagen_bytes_comprimida, motor='1')
            if resultado_2.get('exitoso'):
                texto_2 = resultado_2.get('texto', '')
                score_2, _ = _evaluar(texto_2)
                resultado_2['angulo'] = angulo
                resultado_2['motor'] = '1'
                if score_2 > mejor_score:
                    resultado_2['texto_segunda_opinion'] = mejor_resultado.get('texto', '')
                    mejor_score = score_2
                    mejor_resultado = resultado_2
                else:
                    mejor_resultado['texto_segunda_opinion'] = texto_2

            # Encontramos el medidor: no seguimos probando otros ángulos,
            # tengamos o no la lectura exacta (de eso se encarga el adivino).
            return mejor_resultado

    if mejor_resultado is None:
        return {
            'exitoso': False,
            'error': 'No se pudo procesar la imagen en ningún ángulo. Intenta de nuevo o usa el Modo Manual.',
        }

    return mejor_resultado


@login_required
@es_admin_tesorero_o_lector
@requiere('ocr_lecturas')
def lectura_ocr_detectar(request):
    if request.method != 'POST':
        return JsonResponse({'exitoso': False, 'error': 'Método no permitido.'})
 
    foto = request.FILES.get('foto')
    if not foto:
        return JsonResponse({'exitoso': False, 'error': 'No se recibió ninguna foto.'})
 
    resultado_ocr = llamar_ocr_space(foto.read())
 
    if not resultado_ocr['exitoso']:
        return JsonResponse({'exitoso': False, 'error': resultado_ocr.get('error', 'No se procesó la imagen.')})
 
    texto_detectado = resultado_ocr.get('texto', '')

    # 1. Buscar medidor activo — coincidencia EXACTA de un token, no "contiene".
    #    Antes se usaba "numero_medidor in texto_detectado", lo cual es peligroso:
    #    si dos medidores comparten un código corto (ej: el modelo de fábrica
    #    "A18S80" impreso en todos los medidores de esa marca), el primero que
    #    encontraba en la lista quedaba seleccionado aunque fuera el equivocado.
    #    Ahora se exige que el texto detectado tenga un bloque alfanumérico que
    #    coincida EXACTO con el número de medidor guardado, y si hay más de un
    #    medidor que calza, no se adivina: se pide ingresar manualmente.
    tokens_detectados = set(re.findall(r'[A-Z0-9]{5,}', texto_detectado.upper()))

    medidores_activos = Medidor.objects.select_related('socio').filter(estado='Activo')
    coincidencias = [
        m for m in medidores_activos
        if m.numero_medidor and m.numero_medidor.strip().upper() in tokens_detectados
    ]

    if len(coincidencias) == 0:
        return JsonResponse({
            'exitoso': False,
            'error': 'No se detectó con certeza el número de serie del medidor. Acerca más la cámara al número o ingrésalo en Modo Manual.',
        })

    if len(coincidencias) > 1:
        numeros = ', '.join(m.numero_medidor for m in coincidencias[:5])
        return JsonResponse({
            'exitoso': False,
            'error': f'El número detectado coincide con {len(coincidencias)} medidores distintos ({numeros}). Por seguridad, selecciona el medidor manualmente en Modo Manual.',
        })

    medidor_encontrado = coincidencias[0]

    # =========================================================================
    # 2. HISTORIAL DEL SOCIO Y CÁLCULO DEL "ADIVINO"
    # =========================================================================
    lecturas_previas = Lectura.objects.filter(medidor=medidor_encontrado).order_by('-periodo')
    
    if lecturas_previas.exists():
        ultima_lectura = lecturas_previas.first()
        lectura_anterior_val = ultima_lectura.lectura_actual
        lectura_anterior_str = str(ultima_lectura.lectura_actual)
        periodo_sugerido = siguiente_periodo(ultima_lectura.periodo)
        ultimo_periodo_legible = periodo_nombre(ultima_lectura.periodo)
        
        # Calcular el consumo promedio de los últimos 3 meses de este socio
        ultimas_3 = lecturas_previas[:3]
        suma_consumo = sum([(l.lectura_actual - l.lectura_anterior) for l in ultimas_3])
        cantidad = ultimas_3.count()
        promedio_consumo = int(suma_consumo / cantidad) if cantidad > 0 else 6
        
        # Si la casa estuvo cerrada y el promedio da cero, le ponemos 6 por defecto
        if promedio_consumo < 2:
            promedio_consumo = 6
    else:
        # Si es un medidor totalmente nuevo
        lectura_anterior_val = Decimal('0.00')
        lectura_anterior_str = '0.00'
        periodo_sugerido = date.today().strftime('%Y-%m')
        ultimo_periodo_legible = 'Sin lecturas previas'
        promedio_consumo = 6 # Consumo base sugerido
 
    ya_existe = Lectura.objects.filter(medidor=medidor_encontrado, periodo=periodo_sugerido).exists()

    # =========================================================================
    # 3. LECTURA DEL ODÓMETRO: usa el mismo método que ya probamos durante la
    #    búsqueda de ángulo/motor (bloque de dígitos más largo, se le cortan
    #    los últimos 2 por ser decimales). Si ninguna combinación logró leer
    #    un número válido, como último recurso se sugiere matemáticamente.
    # =========================================================================

    # Límite máximo de consumo permitido por IA antes de considerarlo "Basura"
    # (Si gasta más de 50 cubos en un mes, obligamos a que el lector lo escriba a mano)
    # Un medidor sin lecturas previas no tiene rango con qué comparar.
    techo_maximo = lectura_anterior_val + 50 if lecturas_previas.exists() else None

    val_detectado = _extraer_posible_lectura(
        texto_detectado, medidor_encontrado.numero_medidor, lectura_anterior_val, techo_maximo
    )

    # Segunda opinión (el otro motor de OCR sobre la misma foto). Si leyó
    # un número distinto, hay un dígito dudoso: el lector debe verificar.
    val_segunda_opinion = None
    if resultado_ocr.get('texto_segunda_opinion'):
        val_segunda_opinion = _extraer_posible_lectura(
            resultado_ocr['texto_segunda_opinion'], medidor_encontrado.numero_medidor,
            lectura_anterior_val, techo_maximo
        )
    lectura_alternativa = None
    if val_detectado is None:
        lectura_confianza = 'ninguna'
    elif val_segunda_opinion is None:
        lectura_confianza = 'media'
    elif val_segunda_opinion == val_detectado:
        lectura_confianza = 'alta'
    else:
        lectura_confianza = 'baja'
        lectura_alternativa = str(val_segunda_opinion)

    if val_detectado is not None:
        posible_lectura = str(val_detectado)
    else:
        # EL ADIVINO: Si la foto estaba borrosa o el tambor a la mitad, sugerimos el promedio matemático
        sugerencia_matematica = int(lectura_anterior_val) + promedio_consumo
        posible_lectura = str(sugerencia_matematica)

    return JsonResponse({
        'exitoso': True,
        'numero_serie_detectado': medidor_encontrado.numero_medidor,
        'lectura_odometro_detectada': posible_lectura,
        'lectura_es_adivinanza': val_detectado is None,  # True = no se leyó el número real, se sugirió matemáticamente
        # 'alta' = los dos motores coinciden | 'media' = solo uno la leyó |
        # 'baja' = leyeron números distintos | 'ninguna' = es una sugerencia
        'lectura_confianza': lectura_confianza,
        'lectura_alternativa': lectura_alternativa,
        'texto_ocr_debug': texto_detectado[:300],  # TEMPORAL: para depurar el problema de reconocimiento. Quitar cuando funcione bien.
        'medidor': {
            'id': str(medidor_encontrado.pk),
            'numero_medidor': medidor_encontrado.numero_medidor,
            'socio_id': str(medidor_encontrado.socio.pk),
            'socio_nombre': medidor_encontrado.socio.nombre_completo,
            'socio_ci': medidor_encontrado.socio.ci,
            'manzano': medidor_encontrado.manzano or '',
            'parcela': medidor_encontrado.parcela or '',
        },
        'lectura_anterior': lectura_anterior_str,
        'periodo_sugerido': periodo_sugerido,
        'ultimo_periodo_legible': ultimo_periodo_legible,
        'ya_existe_periodo': ya_existe,
        'es_primera_lectura': not lecturas_previas.exists(),
    })

@login_required
@es_admin_tesorero_o_lector
def lectura_medidor_info(request, pk=None, medidor_id=None):
    from datetime import date
    
    # Resolver si viene como pk o como medidor_id desde urls.py
    id_buscar = pk or medidor_id
    
    medidor = get_object_or_404(Medidor.objects.select_related('socio'), pk=id_buscar)
    socio = medidor.socio

    # Detectar si el socio/medidor está inactivo o retirado
    socio_inactivo = socio.estado in ['INACTIVO', 'RETIRADO']
    medidor_inactivo = medidor.estado in ['Inactivo', 'Retirado']
    socio_bloqueado = socio_inactivo or medidor_inactivo

    # Obtener última lectura registrada
    ultima = medidor.lecturas.order_by('-fecha_lectura').first()
    
    # Calcular periodo sugerido
    hoy = date.today()
    periodo_sugerido = hoy.strftime('%Y-%m')
    ultimo_periodo_texto = "Sin lecturas previas"

    MESES = {
        1: 'ENERO', 2: 'FEBRERO', 3: 'MARZO', 4: 'ABRIL', 5: 'MAYO', 6: 'JUNIO',
        7: 'JULIO', 8: 'AGOSTO', 9: 'SEPTIEMBRE', 10: 'OCTUBRE', 11: 'NOVIEMBRE', 12: 'DICIEMBRE'
    }

    if ultima and ultima.periodo:
        try:
            partes = ultima.periodo.split('-')
            anio, mes = int(partes[0]), int(partes[1])
            
            # Formato de texto ej: "JULIO 2026"
            if mes in MESES:
                ultimo_periodo_texto = f"{MESES[mes]} {anio}"
            else:
                ultimo_periodo_texto = ultima.periodo

            # Calcular mes siguiente sugerido
            mes += 1
            if mes > 12:
                mes = 1
                anio += 1
            periodo_sugerido = f'{anio:04d}-{mes:02d}'
        except Exception:
            ultimo_periodo_texto = ultima.periodo

    ya_existe = Lectura.objects.filter(medidor=medidor, periodo=periodo_sugerido).exists()

    return JsonResponse({
        'exitoso': True,
        'pk': str(medidor.pk),
        'numero_medidor': medidor.numero_medidor or 'Sin número',
        'socio_nombre': socio.nombre_completo,
        'socio_ci': socio.ci,
        'manzano': medidor.manzano or '—',
        'parcela': medidor.parcela or '—',
        'lectura_anterior': str(ultima.lectura_actual) if ultima else '0.00',
        'ultimo_periodo_legible': ultimo_periodo_texto,
        'periodo_sugerido': periodo_sugerido,
        'ya_existe_periodo': ya_existe,
        'socio_estado': socio.estado,
        'socio_bloqueado': socio_bloqueado,
        # Si el medidor nunca tuvo una lectura registrada, se permite ingresar
        # la lectura anterior manualmente (ej: consumo acumulado previo al sistema).
        # A partir de la segunda lectura, este valor vuelve a ser de solo lectura.
        'es_primera_lectura': ultima is None,
    })
# =============================================================
# COBROS — SOLO ADMIN / TESORERO
# =============================================================

@login_required
@es_admin_o_tesorero
def cobros_lista(request):
    q = request.GET.get('q', '').strip()
    estado = request.GET.get('estado', '').strip()
    periodo = request.GET.get('periodo', '').strip()

    cobros = Cobro.objects.select_related(
        'socio',
        'lectura',
        'lectura__medidor'
    ).all()

    if q:
        cobros = cobros.filter(
            Q(numero_recibo__icontains=q) |
            Q(socio__nombre_completo__icontains=q) |
            Q(socio__ci__icontains=q) |
            Q(socio__codigo_cliente__icontains=q) |
            Q(lectura__medidor__numero_medidor__icontains=q) |
            Q(lectura__periodo__icontains=q)
        )

    if estado:
        cobros = cobros.filter(estado_pago=estado)

    if periodo:
        cobros = cobros.filter(lectura__periodo=periodo)

    estados = ['Pendiente', 'En Revision', 'Cancelado', 'Vencido']

    # Recalcula el recargo por atraso de cada cobro visible antes de
    # mostrarlo, para que la multa se refleje sola sin que nadie tenga
    # que aplicarla manualmente.
    # Reconexión automática a los medidores que juntaron 3 cobros impagos.
    Cobro.aplicar_reconexiones_pendientes()
    for cobro in cobros:
        cobro.aplicar_recargo_automatico()

    return render(request, 'cobros/lista.html', {
        'cobros': cobros,
        'q': q,
        'estado': estado,
        'periodo': periodo,
        'estados': estados,
    })

@login_required
@es_admin_o_tesorero
def cobro_crear(request):
    """
    Pantalla de respaldo: el cobro normalmente se genera automáticamente
    al registrar la lectura. Esta vista solo cubre el caso excepcional
    de una lectura que haya quedado sin cobro asociado.
    """
    lecturas = Lectura.objects.select_related('medidor', 'medidor__socio').filter(recibo__isnull=True)

    if request.method == 'POST':
        lectura_id = request.POST.get('lectura')
        lectura = get_object_or_404(Lectura, pk=lectura_id)

        try:
            cobro = Cobro.objects.create(
                socio=lectura.medidor.socio,
                lectura=lectura,
                recargo_falta_pago=Decimal(request.POST.get('recargo_falta_pago') or '0'),
                otros=Decimal(request.POST.get('otros') or '0'),
            )
            marcados = {
                campo for campo in Cobro.CARGOS_ESPECIALES
                if request.POST.get(campo) == 'on'
            }
            cobro.aplicar_cargos_especiales(marcados)
            messages.success(request, f'Cobro N.º {cobro.numero_recibo} generado correctamente.')
            return redirect('cobros_lista')

        except Exception as e:
            messages.error(request, f'Error al generar cobro: {e}')

    return render(request, 'cobros/generar.html', {
        'accion': 'Crear',
        'lecturas': lecturas,
    })


@login_required
@es_admin_o_tesorero
def cobro_detalle(request, pk):
    cobro = get_object_or_404(
        Cobro.objects.select_related('socio', 'lectura', 'lectura__medidor'),
        pk=pk
    )
    _aplicar_reconexion(cobro)
    cobro.aplicar_recargo_automatico()

    pagos = cobro.pagos.all()
    total_pagado = cobro.total_pagado_aprobado()
    saldo = cobro.monto_total - total_pagado

    return render(request, 'cobros/detalle.html', {
        'cobro': cobro,
        'pagos': pagos,
        'total_pagado': total_pagado,
        'saldo': saldo,
    })

@login_required
@es_admin_o_tesorero
def cobro_editar_cargos(request, pk):
    """
    Permite activar/desactivar los cargos especiales de un cobro ya
    generado (reconexión, limpieza de tanque, instalación clandestina,
    multa por alteración, falta a asamblea) mediante checkboxes. El
    monto de cada uno se toma siempre de la tarifa activa, nunca se
    escribe a mano.
    """
    cobro = get_object_or_404(
        Cobro.objects.select_related('socio', 'lectura', 'lectura__medidor'),
        pk=pk
    )

    if request.method == 'POST':
        marcados = {
            campo for campo in Cobro.CARGOS_ESPECIALES
            if request.POST.get(campo) == 'on'
        }
        cobro.aplicar_cargos_especiales(marcados)
        messages.success(request, 'Cargos del cobro actualizados correctamente.')
        return redirect('cobro_detalle', pk=cobro.pk)

    tarifa = Tarifa.objects.filter(activa=True).order_by('-id_tarifa').first()

    return render(request, 'cobros/editar_cargos.html', {
        'cobro': cobro,
        'tarifa': tarifa,
    })

@login_required
@es_admin_o_tesorero
def cobro_imprimir(request, pk):
    cobro = get_object_or_404(
        Cobro.objects.select_related(
            'socio',
            'lectura',
            'lectura__medidor'
        ),
        pk=pk
    )
    _aplicar_reconexion(cobro)
    cobro.aplicar_recargo_automatico()

    pagos = cobro.pagos.filter(estado='Aprobado')
    total_pagado = cobro.total_pagado_aprobado()
    saldo = cobro.monto_total - total_pagado

    return render(request, 'cobros/imprimir.html', {
        'cobro': cobro,
        'pagos': pagos,
        'total_pagado': total_pagado,
        'saldo': saldo,
    })
# =============================================================
# PAGOS — SOLO ADMIN / TESORERO
# =============================================================
@login_required
@es_admin_o_tesorero
def pagos_lista(request):
    q = request.GET.get('q', '').strip()
    mes = request.GET.get('mes', '').strip()
    anio = request.GET.get('anio', '').strip()

    pagos = Pago.objects.select_related(
        'recibo', 'recibo__socio', 'recibo__lectura', 'recibo__lectura__medidor', 'registrado_por'
    ).all()

    if q:
        pagos = pagos.filter(_filtro_busqueda(q, 'recibo__lectura__periodo', [
            'recibo__numero_recibo',
            'recibo__socio__nombre_completo',
            'recibo__socio__ci',
            'recibo__socio__codigo_cliente',
            'recibo__lectura__medidor__numero_medidor',
            'recibo__lectura__medidor__manzano',
            'recibo__lectura__medidor__parcela',
            'metodo_pago',
        ], campo_numero_recibo='recibo__numero_recibo'))
    pagos = pagos.filter(_filtro_mes_anio(mes, anio, 'recibo__lectura__periodo'))

    return render(request, 'pagos/lista.html', {
        'pagos': pagos,
        'total': pagos.count(),
        'q': q,
        'mes': mes,
        'anio': anio,
        'meses': MESES_NOMBRE,
        'anios': _anios_de_lecturas(),
        'por_revisar': Pago.objects.filter(estado='En Revision').count(),
    })


@login_required
@es_admin_o_tesorero
def pagos_revision(request):
    """Comprobantes enviados desde la app móvil que esperan revisión."""
    pagos = Pago.objects.select_related(
        'recibo', 'recibo__socio', 'recibo__lectura'
    ).filter(estado='En Revision').order_by('fecha_pago')

    return render(request, 'pagos/revision.html', {'pagos': pagos})


@login_required
@es_admin_o_tesorero
def pago_revisar(request, pk):
    """
    El tesorero o el administrador mira el comprobante y lo aprueba (el
    cobro pasa a Cancelado) o lo rechaza (el cobro vuelve a Pendiente /
    Vencido y el socio debe subir otra foto desde la app).
    """
    pago = get_object_or_404(
        Pago.objects.select_related('recibo', 'recibo__socio', 'recibo__lectura'),
        pk=pk
    )
    cobro = pago.recibo
    # Si se llegó desde "Corregir lectura", después de decidir se vuelve allí.
    volver = request.POST.get('volver') or request.GET.get('volver') or ''
    if not url_has_allowed_host_and_scheme(volver, allowed_hosts={request.get_host()},
                                           require_https=request.is_secure()):
        volver = ''

    if request.method == 'POST':
        accion = request.POST.get('accion')
        motivo = request.POST.get('motivo_rechazo', '').strip()

        if accion == 'rechazar_aprobado':
            # Un pago ya aprobado solo lo puede rechazar el administrador
            # (ej: el comprobante resultó falso o se aprobó por error).
            if request.user.rol != 'admin':
                messages.error(request, 'Solo el administrador puede rechazar un pago ya aprobado.')
            elif pago.estado != 'Aprobado':
                messages.warning(request, f'Este pago no está aprobado ({pago.estado}).')
            elif not motivo:
                messages.error(request, 'Escribe el motivo del rechazo para que el socio sepa qué pasó.')
            else:
                with transaction.atomic():
                    pago.estado = 'Rechazado'
                    pago.motivo_rechazo = motivo[:255]
                    pago.revisado_por = request.user
                    pago.fecha_revision = timezone.now()
                    pago.save()  # recalcula el estado del cobro
                    cobro.refresh_from_db()
                    # El cobro vuelve a estar impago: se recalcula su recargo
                    # y, si ya junta 3 impagos, se suma la reconexión.
                    _aplicar_reconexion(cobro)
                    cobro.aplicar_recargo_automatico()
                    registrar_bitacora(
                        Bitacora.ACCION_EDITAR, 'Pago', pago.pk,
                        f'Pago del cobro N.º {cobro.numero_recibo}',
                        f'Pago aprobado de Bs {pago.monto_pagado} pasó a Rechazado. Motivo: {pago.motivo_rechazo}',
                    )
                messages.success(
                    request,
                    f'Pago rechazado. El cobro N.º {cobro.numero_recibo} quedó {cobro.estado_pago} '
                    'y el socio verá el motivo en la app.'
                )
                return redirect(volver or reverse('cobro_detalle', args=[cobro.pk]))
        elif pago.estado != 'En Revision':
            messages.warning(request, f'Este pago ya fue revisado ({pago.estado}).')
        elif accion == 'aprobar':
            pago.estado = 'Aprobado'
            pago.revisado_por = request.user
            pago.fecha_revision = timezone.now()
            pago.save()
            messages.success(request, f'Pago aprobado. El cobro N.º {cobro.numero_recibo} quedó {cobro.estado_pago}.')
            return redirect(volver or 'pagos_revision')
        elif accion == 'rechazar':
            if not motivo:
                messages.error(request, 'Escribe el motivo del rechazo para que el socio sepa qué corregir.')
            else:
                pago.estado = 'Rechazado'
                pago.motivo_rechazo = motivo[:255]
                pago.revisado_por = request.user
                pago.fecha_revision = timezone.now()
                pago.save()
                # El cobro vuelve a estar impago: se recalcula su recargo
                # y, si ya junta 3 impagos, se suma la reconexión.
                cobro.refresh_from_db()
                _aplicar_reconexion(cobro)
                cobro.aplicar_recargo_automatico()
                messages.success(request, 'Comprobante rechazado. El socio verá el aviso en la app para subir otra foto.')
                return redirect(volver or 'pagos_revision')

    return render(request, 'pagos/revisar.html', {
        'pago': pago,
        'cobro': cobro,
        'volver': volver,
    })


@login_required
@es_admin_o_tesorero
def pago_registrar(request, cobro_pk):
    cobro = get_object_or_404(Cobro, pk=cobro_pk)
    total_pagado = cobro.total_pagado_aprobado()
    saldo = cobro.monto_total - total_pagado

    # Si el socio ya envió un comprobante desde la app, primero hay que
    # aprobarlo o rechazarlo: así no se cobra dos veces el mismo recibo.
    pago_en_revision = cobro.pagos.filter(estado='En Revision').first()
    if pago_en_revision:
        messages.warning(request, 'Este cobro tiene un comprobante por revisar. Apruébalo o recházalo antes de registrar otro pago.')
        return redirect('pago_revisar', pk=pago_en_revision.pk)

    if request.method == 'POST':
        from decimal import InvalidOperation
        try:
            monto = Decimal(request.POST.get('monto_pagado', '0'))
            metodo = request.POST.get('metodo_pago', 'efectivo')
            foto = request.FILES.get('foto_comprobante')

            if monto <= 0:
                messages.error(request, 'El monto debe ser mayor a cero.')
            elif monto > saldo:
                messages.error(request, f'El monto no puede superar el saldo de Bs {saldo}.')
            else:
                Pago.objects.create(
                    recibo=cobro,
                    monto_pagado=monto,
                    metodo_pago=metodo,
                    foto_comprobante=foto,
                    registrado_por=request.user,
                )
                messages.success(request, f'Pago de Bs {monto} registrado correctamente.')
                return redirect('cobro_detalle', pk=cobro.pk)
        except InvalidOperation:
            messages.error(request, 'Monto inválido.')

    return render(request, 'pagos/form.html', {
        'cobro': cobro,
        'saldo': saldo,
    })

@login_required
@es_admin_o_tesorero
def pago_detalle(request, pk):
    pago = get_object_or_404(
        Pago.objects.select_related('recibo', 'recibo__socio'),
        pk=pk
    )

    return render(request, 'pagos/detalle.html', {'pago': pago})
# =============================================================
# AGREGA ESTAS FUNCIONES EN views_web.py
# =============================================================

# =============================================================
# TICKET TÉRMICO DEL COBRO (lo de la pantalla = lo que se imprime)
# =============================================================

def _ticket_cobro(cobro, pagos, total_pagado, saldo, ahora):
    """Arma las líneas del ticket del cobro (ver agua/ticket.py)."""
    lectura = cobro.lectura
    medidor = lectura.medidor
    t = Ticket()
    t.centro(cobro.junta.nombre_comite.upper(), negrita=True)
    t.centro(cobro.junta.nombre)
    t.raya('=')
    t.centro('COMPROBANTE DE COBRO')
    t.centro(f'N° {cobro.numero_recibo or 0:04d}', negrita=True, grande=True)
    t.raya()
    t.fila('Fecha:', cobro.fecha_emision.strftime('%d/%m/%Y'))
    t.fila('Hora:', timezone.localtime(ahora).strftime('%H:%M:%S'))
    t.raya()
    t.fila('Socio:', cobro.socio.nombre_completo)
    t.fila('CI:', cobro.socio.ci or '-')
    if cobro.socio.codigo_cliente:
        t.fila('Código:', cobro.socio.codigo_cliente)
    t.fila('Medidor:', medidor.numero_medidor or 'S/N')
    if medidor.manzano or medidor.parcela:
        t.fila('Manzano / Parcela:', f'{medidor.manzano or "-"} / {medidor.parcela or "-"}')
    t.fila('Periodo:', lectura.periodo_nombre)
    t.raya()
    t.centro('LECTURAS DEL MEDIDOR')
    t.fila('Anterior:', f'{lectura.lectura_anterior} m³')
    t.fila('Actual:', f'{lectura.lectura_actual} m³')
    t.fila('Consumo:', f'{lectura.consumo_cubos} m³', negrita=True)
    t.raya()
    t.centro('DETALLE DEL COBRO')
    t.fila('Importe por consumo', bs(cobro.importe_consumo))
    for campo, nombre in (('recargo_falta_pago', 'Recargo por atraso'),
                          ('instalacion_clandestina', 'Instalación clandestina'),
                          ('multa_alteracion', 'Multa por alteración'),
                          ('reconexion', 'Reconexión'),
                          ('limpieza_tanque', 'Limpieza de tanque'),
                          ('falta_asamblea', 'Falta a asamblea'),
                          ('otros', 'Otros cargos')):
        valor = getattr(cobro, campo)
        if valor and valor > 0:
            t.fila(nombre, bs(valor))
    t.raya('=')
    t.centro('TOTAL A PAGAR')
    t.centro(bs(cobro.monto_total), negrita=True, grande=True)
    t.centro(monto_a_literal(cobro.monto_total))
    t.raya('=')
    t.fila('Pagado:', bs(total_pagado))
    t.fila('Saldo pendiente:', bs(saldo), negrita=True)
    for pago in pagos:
        t.fila(f'  {timezone.localtime(pago.fecha_pago).strftime("%d/%m/%Y")} {pago.get_metodo_pago_display()}',
               bs(pago.monto_pagado))
    t.raya()
    t.centro(f'ESTADO: {cobro.estado_pago.upper()}', negrita=True)
    t.raya('=')
    t.centro('Conserve este comprobante como constancia.')
    t.centro('Sistema de Agua Potable')
    t.centro(cobro.junta.nombre)
    return t


@login_required
@es_admin_o_tesorero
def cobro_imprimir_termico(request, pk):
    cobro = get_object_or_404(
        Cobro.objects.select_related('socio', 'lectura', 'lectura__medidor'),
        pk=pk
    )
    _aplicar_reconexion(cobro)
    cobro.aplicar_recargo_automatico()

    pagos = cobro.pagos.filter(estado='Aprobado')
    total_pagado = cobro.total_pagado_aprobado()
    saldo = cobro.monto_total - total_pagado
    ticket = _ticket_cobro(cobro, pagos, total_pagado, saldo, timezone.now())

    return render(request, 'cobros/imprimir_termico.html', {
        'cobro': cobro,
        'ticket': ticket.lineas,
        'titulo_ticket': f'Cobro #{cobro.numero_recibo}',
        'url_volver': reverse('cobro_detalle', args=[cobro.pk]),
    })

# =============================================================
# TARIFAS — SOLO ADMIN / TESORERO
# =============================================================

@login_required
@es_solo_admin
def tarifas_lista(request):
    tarifas = Tarifa.objects.all().order_by('-activa', '-id_tarifa')
    return render(request, 'tarifas/lista.html', {'tarifas': tarifas})

@login_required
@es_solo_admin
def tarifa_crear(request):
    if request.method == 'POST':
        nombre = request.POST.get('nombre', '').strip()
        costo_por_cubo = Decimal(request.POST.get('costo_por_cubo') or '0')
        cuota_fija = Decimal(request.POST.get('cuota_fija') or '0')
        multa_atraso = Decimal(request.POST.get('multa_atraso') or '0')
        dias_gracia = int(request.POST.get('dias_gracia') or 0)
        costo_reconexion = Decimal(request.POST.get('costo_reconexion') or '0')
        costo_limpieza_tanque = Decimal(request.POST.get('costo_limpieza_tanque') or '0')
        costo_instalacion_clandestina = Decimal(request.POST.get('costo_instalacion_clandestina') or '0')
        costo_multa_alteracion = Decimal(request.POST.get('costo_multa_alteracion') or '0')
        costo_falta_asamblea = Decimal(request.POST.get('costo_falta_asamblea') or '0')
        costo_afiliacion = Decimal(request.POST.get('costo_afiliacion') or '0')
        activa = request.POST.get('activa') == 'on'

        montos = [
            costo_por_cubo, cuota_fija, multa_atraso,
            costo_reconexion, costo_limpieza_tanque,
            costo_instalacion_clandestina, costo_multa_alteracion,
            costo_falta_asamblea, costo_afiliacion,
        ]

        if not nombre:
            messages.error(request, 'El nombre de la tarifa es obligatorio.')
        elif any(m < 0 for m in montos):
            messages.error(request, 'Los montos no pueden ser negativos.')
        elif dias_gracia < 0:
            messages.error(request, 'Los días de gracia no pueden ser negativos.')
        else:
            if activa:
                Tarifa.objects.update(activa=False)

            Tarifa.objects.create(
                nombre=nombre,
                costo_por_cubo=costo_por_cubo,
                cuota_fija=cuota_fija,
                multa_atraso=multa_atraso,
                dias_gracia=dias_gracia,
                costo_reconexion=costo_reconexion,
                costo_limpieza_tanque=costo_limpieza_tanque,
                costo_instalacion_clandestina=costo_instalacion_clandestina,
                costo_multa_alteracion=costo_multa_alteracion,
                costo_falta_asamblea=costo_falta_asamblea,
                costo_afiliacion=costo_afiliacion,
                activa=activa,
            )

            messages.success(request, 'Tarifa creada correctamente.')
            return redirect('tarifas_lista')

    return render(request, 'tarifas/form.html', {
        'accion': 'Crear'
    })

@login_required
@es_solo_admin
def tarifa_editar(request, pk):
    tarifa = get_object_or_404(Tarifa, pk=pk)

    if request.method == 'POST':
        nombre = request.POST.get('nombre', '').strip()
        costo_por_cubo = Decimal(request.POST.get('costo_por_cubo') or '0')
        cuota_fija = Decimal(request.POST.get('cuota_fija') or '0')
        multa_atraso = Decimal(request.POST.get('multa_atraso') or '0')
        dias_gracia = int(request.POST.get('dias_gracia') or 0)
        costo_reconexion = Decimal(request.POST.get('costo_reconexion') or '0')
        costo_limpieza_tanque = Decimal(request.POST.get('costo_limpieza_tanque') or '0')
        costo_instalacion_clandestina = Decimal(request.POST.get('costo_instalacion_clandestina') or '0')
        costo_multa_alteracion = Decimal(request.POST.get('costo_multa_alteracion') or '0')
        costo_falta_asamblea = Decimal(request.POST.get('costo_falta_asamblea') or '0')
        costo_afiliacion = Decimal(request.POST.get('costo_afiliacion') or '0')
        activa = request.POST.get('activa') == 'on'

        montos = [
            costo_por_cubo, cuota_fija, multa_atraso,
            costo_reconexion, costo_limpieza_tanque,
            costo_instalacion_clandestina, costo_multa_alteracion,
            costo_falta_asamblea, costo_afiliacion,
        ]

        if not nombre:
            messages.error(request, 'El nombre de la tarifa es obligatorio.')
        elif any(m < 0 for m in montos):
            messages.error(request, 'Los montos no pueden ser negativos.')
        elif dias_gracia < 0:
            messages.error(request, 'Los días de gracia no pueden ser negativos.')
        else:
            if activa:
                Tarifa.objects.exclude(pk=tarifa.pk).update(activa=False)

            tarifa.nombre = nombre
            tarifa.costo_por_cubo = costo_por_cubo
            tarifa.cuota_fija = cuota_fija
            tarifa.multa_atraso = multa_atraso
            tarifa.dias_gracia = dias_gracia
            tarifa.costo_reconexion = costo_reconexion
            tarifa.costo_limpieza_tanque = costo_limpieza_tanque
            tarifa.costo_instalacion_clandestina = costo_instalacion_clandestina
            tarifa.costo_multa_alteracion = costo_multa_alteracion
            tarifa.costo_falta_asamblea = costo_falta_asamblea
            tarifa.costo_afiliacion = costo_afiliacion
            tarifa.activa = activa
            tarifa.save()

            messages.success(request, 'Tarifa actualizada correctamente.')
            return redirect('tarifas_lista')

    return render(request, 'tarifas/form.html', {
        'accion': 'Editar',
        'tarifa': tarifa,
    })

# =============================================================
# USUARIOS — SOLO ADMIN / TESORERO
# =============================================================

@login_required
@es_solo_admin
def usuarios_lista(request):
    q = request.GET.get('q', '').strip()
    usuarios = Usuario.objects.all().order_by('username')

    if q:
        usuarios = usuarios.filter(
            Q(username__icontains=q) |
            Q(first_name__icontains=q) |
            Q(last_name__icontains=q) |
            Q(rol__icontains=q)
        )

    return render(request, 'usuarios/lista.html', {
        'usuarios': usuarios,
        'q': q,
    })

@login_required
@es_solo_admin
def usuario_crear(request):
    socios = Socio.objects.all().order_by('nombre_completo')
    roles = Usuario.ROL_CHOICES

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()
        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        email = request.POST.get('email', '').strip()
        ci = request.POST.get('ci', '').strip()
        telefono = request.POST.get('telefono', '').strip()
        rol = request.POST.get('rol', '').strip()
        socio_id = request.POST.get('socio') or None
        activo = request.POST.get('activo') == 'on'

        if not username:
            messages.error(request, 'El nombre de usuario es obligatorio.')
        elif not password:
            messages.error(request, 'La contraseña es obligatoria.')
        elif not rol:
            messages.error(request, 'Debe seleccionar un rol.')
        # El nombre de usuario es único en TODO el sistema (todas las juntas).
        elif Usuario.todos.filter(username__iexact=username).exists():
            messages.error(request, 'Ya existe un usuario con ese nombre (puede ser de otra junta); elige otro.')
        elif ci and Usuario.objects.filter(ci=ci).exists():
            messages.error(request, 'Ya existe un usuario con ese CI.')
        else:
            usuario = Usuario.objects.create_user(
                username=username,
                password=password,
                first_name=first_name,
                last_name=last_name,
                email=email,
            )

            usuario.rol = rol
            usuario.ci = ci or None
            usuario.telefono = telefono or None
            usuario.activo = activo
            usuario.is_active = activo

            if rol == 'socio' and socio_id:
                socio = get_object_or_404(Socio, pk=socio_id)
                socio.usuario = usuario
                socio.save()

            usuario.save()

            messages.success(request, 'Usuario creado correctamente.')
            return redirect('usuarios_lista')

    return render(request, 'usuarios/form.html', {
        'accion': 'Crear',
        'socios': socios,
        'roles': roles,
    })
@login_required
@es_admin_o_tesorero
def usuario_editar(request, pk):
    usuario = get_object_or_404(Usuario, pk=pk)
    socios = Socio.objects.all().order_by('nombre_completo')
    roles = Usuario.ROL_CHOICES

    socio_asociado = Socio.objects.filter(usuario=usuario).first()

    if request.method == 'POST':
        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        email = request.POST.get('email', '').strip()
        ci = request.POST.get('ci', '').strip()
        telefono = request.POST.get('telefono', '').strip()
        rol = request.POST.get('rol', '').strip()
        socio_id = request.POST.get('socio') or None
        activo = request.POST.get('activo') == 'on'

        if not rol:
            messages.error(request, 'Debe seleccionar un rol.')
        elif ci and Usuario.objects.filter(ci=ci).exclude(pk=usuario.pk).exists():
            messages.error(request, 'Ya existe otro usuario con ese CI.')
        else:
            usuario.first_name = first_name
            usuario.last_name = last_name
            usuario.email = email
            usuario.ci = ci or None
            usuario.telefono = telefono or None
            usuario.rol = rol
            usuario.activo = activo
            usuario.is_active = activo
            usuario.save()

            # Quitar asociación anterior si existía
            Socio.objects.filter(usuario=usuario).update(usuario=None)

            # Asociar socio si el rol es socio
            if rol == 'socio' and socio_id:
                socio = get_object_or_404(Socio, pk=socio_id)
                socio.usuario = usuario
                socio.save()

            messages.success(request, 'Usuario actualizado correctamente.')
            return redirect('usuarios_lista')

    return render(request, 'usuarios/form.html', {
        'accion': 'Editar',
        'usuario_obj': usuario,
        'socios': socios,
        'roles': roles,
        'socio_asociado': socio_asociado,
    })

@login_required
@es_solo_admin
def usuario_reset_password(request, pk):
    usuario = get_object_or_404(Usuario, pk=pk)

    if request.method == 'POST':
        nueva = request.POST.get('password_nuevo', '').strip()
        confirmar = request.POST.get('password_confirmar', '').strip()

        if not nueva:
            messages.error(request, 'La nueva contraseña es obligatoria.')
        elif nueva != confirmar:
            messages.error(request, 'Las contraseñas no coinciden.')
        elif len(nueva) < 6:
            messages.error(request, 'La contraseña debe tener al menos 6 caracteres.')
        else:
            usuario.set_password(nueva)
            usuario.save()
            messages.success(request, 'Contraseña restablecida correctamente.')
            return redirect('usuarios_lista')

    return render(request, 'usuarios/reset_password.html', {
        'usuario_obj': usuario,
    })
# =============================================================
# REPORTES — SOLO ADMIN / TESORERO
# =============================================================

MESES_NOMBRE = {
    '01': 'ENERO',
    '02': 'FEBRERO',
    '03': 'MARZO',
    '04': 'ABRIL',
    '05': 'MAYO',
    '06': 'JUNIO',
    '07': 'JULIO',
    '08': 'AGOSTO',
    '09': 'SEPTIEMBRE',
    '10': 'OCTUBRE',
    '11': 'NOVIEMBRE',
    '12': 'DICIEMBRE',
}


def nombre_periodo(periodo):
    try:
        anio, mes = periodo.split('-')
        return f"{MESES_NOMBRE.get(mes, mes)} {anio}"
    except Exception:
        return periodo


def _detalle_movimientos(desde=None, hasta=None, afiliaciones=None):
    """
    Detalle (fila por fila) de ingresos extra y egresos vigentes entre dos
    fechas, para mostrarlo al pie de los reportes. Si se pasa un queryset de
    `afiliaciones`, también se incluye su detalle.
    """
    extras = IngresoExtra.objects.filter(anulado=False).select_related('categoria', 'registrado_por')
    egresos = Egreso.objects.filter(anulado=False).select_related('categoria', 'registrado_por')
    if desde:
        extras = extras.filter(fecha__gte=desde)
        egresos = egresos.filter(fecha__gte=desde)
    if hasta:
        extras = extras.filter(fecha__lte=hasta)
        egresos = egresos.filter(fecha__lte=hasta)
    extras = extras.order_by('fecha', 'pk')
    egresos = egresos.order_by('fecha', 'pk')
    datos = {
        'det_extras': extras,
        'det_total_extras': extras.aggregate(t=Sum('monto'))['t'] or Decimal('0.00'),
        'det_egresos': egresos,
        'det_total_egresos': egresos.aggregate(t=Sum('monto'))['t'] or Decimal('0.00'),
    }
    if afiliaciones is not None:
        afiliaciones = afiliaciones.select_related('socio', 'medidor').order_by('fecha_pago')
        datos['det_afiliaciones'] = afiliaciones
        datos['det_total_afiliaciones'] = afiliaciones.aggregate(t=Sum('monto'))['t'] or Decimal('0.00')
    return datos


def _metadata_reporte(request):
    """Datos comunes de auditoría para el encabezado de cada reporte."""
    return {
        'generado_por': request.user.get_full_name(),
        'fecha_generacion': timezone.now(),
    }


@login_required
@es_admin_o_tesorero
def reportes_view(request):
    """
    Menú principal de reportes.
    No es dashboard; solo muestra accesos a reportes imprimibles.
    """
    return render(request, 'reportes/index.html')


@login_required
@es_admin_o_tesorero
def reporte_deudas(request):
    estado = request.GET.get('estado', '').strip()
    periodo = request.GET.get('periodo', '').strip()
    q = request.GET.get('q', '').strip()

    estados_deuda = ['Pendiente', 'En Revision', 'En Revisión', 'Vencido']

    recibos = Cobro.objects.select_related(
        'socio',
        'lectura',
        'lectura__medidor'
    ).filter(
        estado_pago__in=estados_deuda
    )

    if estado:
        recibos = recibos.filter(estado_pago=estado)

    if periodo:
        recibos = recibos.filter(lectura__periodo=periodo)

    if q:
        recibos = recibos.filter(
            Q(socio__nombre_completo__icontains=q) |
            Q(socio__ci__icontains=q) |
            Q(socio__codigo_cliente__icontains=q) |
            Q(lectura__medidor__numero_medidor__icontains=q) |
            Q(numero_recibo__icontains=q)
        )

    recibos = recibos.order_by('socio__nombre_completo', '-fecha_emision')

    total_deuda = recibos.aggregate(total=Sum('monto_total'))['total'] or Decimal('0.00')
    cantidad = recibos.count()

    return render(request, 'reportes/deudas.html', {
        'recibos': recibos,
        'total_deuda': total_deuda,
        'cantidad': cantidad,
        'estado': estado,
        'periodo': periodo,
        'periodo_nombre': nombre_periodo(periodo) if periodo else '',
        'q': q,
        'estados': estados_deuda,
        **_metadata_reporte(request),
    })


@login_required
@es_admin_o_tesorero
def reporte_recaudacion(request):
    fecha_inicio = request.GET.get('fecha_inicio', '').strip()
    fecha_fin = request.GET.get('fecha_fin', '').strip()
    metodo = request.GET.get('metodo', '').strip()
    q = request.GET.get('q', '').strip()

    pagos = Pago.objects.select_related(
        'recibo',
        'recibo__socio',
        'recibo__lectura',
        'recibo__lectura__medidor'
    ).filter(estado='Aprobado')

    if fecha_inicio:
        fi = parse_date(fecha_inicio)
        if fi:
            pagos = pagos.filter(fecha_pago__date__gte=fi)

    if fecha_fin:
        ff = parse_date(fecha_fin)
        if ff:
            pagos = pagos.filter(fecha_pago__date__lte=ff)

    if metodo:
        pagos = pagos.filter(metodo_pago=metodo)

    if q:
        pagos = pagos.filter(
            Q(recibo__numero_recibo__icontains=q) |
            Q(recibo__socio__nombre_completo__icontains=q) |
            Q(recibo__socio__ci__icontains=q) |
            Q(recibo__lectura__medidor__numero_medidor__icontains=q)
        )

    pagos = pagos.order_by('-fecha_pago')

    total_recaudado = pagos.aggregate(total=Sum('monto_pagado'))['total'] or Decimal('0.00')
    cantidad = pagos.count()

    # Afiliaciones (acción de agua) pagadas en el mismo rango de fechas.
    # No pasan por Pago (no tienen método de pago), por eso se calculan aparte
    # y se suman al total general de lo recaudado.
    afiliaciones = Afiliacion.objects.select_related('socio', 'medidor').all()

    if fecha_inicio:
        fi = parse_date(fecha_inicio)
        if fi:
            afiliaciones = afiliaciones.filter(fecha_pago__gte=fi)

    if fecha_fin:
        ff = parse_date(fecha_fin)
        if ff:
            afiliaciones = afiliaciones.filter(fecha_pago__lte=ff)

    if q:
        afiliaciones = afiliaciones.filter(
            Q(socio__nombre_completo__icontains=q) |
            Q(socio__ci__icontains=q) |
            Q(medidor__numero_medidor__icontains=q)
        )

    total_afiliaciones = afiliaciones.aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
    cantidad_afiliaciones = afiliaciones.count()
    total_general = total_recaudado + total_afiliaciones

    # Egresos del mismo rango de fechas, para ver cuánto queda de lo recaudado.
    egresos = Egreso.objects.filter(anulado=False)
    fi = parse_date(fecha_inicio) if fecha_inicio else None
    ff = parse_date(fecha_fin) if fecha_fin else None
    if fi:
        egresos = egresos.filter(fecha__gte=fi)
    if ff:
        egresos = egresos.filter(fecha__lte=ff)
    total_egresos = egresos.aggregate(total=Sum('monto'))['total'] or Decimal('0.00')

    # Ingresos extra (venta de materiales, donaciones...) del mismo rango.
    extras = IngresoExtra.objects.filter(anulado=False)
    if fi:
        extras = extras.filter(fecha__gte=fi)
    if ff:
        extras = extras.filter(fecha__lte=ff)
    total_extras = extras.aggregate(total=Sum('monto'))['total'] or Decimal('0.00')

    return render(request, 'reportes/recaudacion.html', {
        'total_egresos': total_egresos,
        'total_extras': total_extras,
        'saldo': total_general + total_extras - total_egresos,
        # El saldo solo tiene sentido si no se filtró por método o por socio.
        'mostrar_saldo': not metodo and not q,
        'pagos': pagos,
        'total_recaudado': total_recaudado,
        'cantidad': cantidad,
        'total_afiliaciones': total_afiliaciones,
        'cantidad_afiliaciones': cantidad_afiliaciones,
        'total_general': total_general,
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
        'metodo': metodo,
        'q': q,
        'metodos': Pago.METODO_CHOICES,
        **_detalle_movimientos(fi, ff, afiliaciones=afiliaciones),
        **_metadata_reporte(request),
    })


@login_required
@es_admin_o_tesorero
def reporte_mensual(request):
    periodo = request.GET.get('periodo', '').strip()

    if not periodo:
        hoy = date.today()
        periodo = f'{hoy.year}-{hoy.month:02d}'

    recibos = Cobro.objects.select_related(
        'socio',
        'lectura',
        'lectura__medidor'
    ).filter(
        lectura__periodo=periodo
    ).order_by('socio__nombre_completo')

    pagos = Pago.objects.select_related(
        'recibo',
        'recibo__socio'
    ).filter(
        recibo__lectura__periodo=periodo,
        estado='Aprobado'
    )

    total_emitido = recibos.aggregate(total=Sum('monto_total'))['total'] or Decimal('0.00')
    total_pagado = pagos.aggregate(total=Sum('monto_pagado'))['total'] or Decimal('0.00')
    total_pendiente = total_emitido - total_pagado

    consumo_total = Decimal('0.00')
    for recibo in recibos:
        consumo_total += recibo.lectura.consumo_cubos

    # Afiliaciones pagadas dentro del mismo mes/año del periodo seleccionado.
    anio_periodo, mes_periodo = periodo.split('-')
    afiliaciones = Afiliacion.objects.filter(
        fecha_pago__year=int(anio_periodo),
        fecha_pago__month=int(mes_periodo)
    )
    total_afiliaciones = afiliaciones.aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
    total_pagado_general = total_pagado + total_afiliaciones

    total_egresos = Egreso.objects.filter(
        anulado=False,
        fecha__year=int(anio_periodo),
        fecha__month=int(mes_periodo)
    ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')

    total_extras = IngresoExtra.objects.filter(
        anulado=False,
        fecha__year=int(anio_periodo),
        fecha__month=int(mes_periodo)
    ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')

    return render(request, 'reportes/mensual.html', {
        'total_egresos': total_egresos,
        'total_extras': total_extras,
        'saldo': total_pagado_general + total_extras - total_egresos,
        'periodo': periodo,
        'periodo_nombre': nombre_periodo(periodo),
        'recibos': recibos,
        'total_emitido': total_emitido,
        'total_pagado': total_pagado,
        'total_pendiente': total_pendiente,
        'consumo_total': consumo_total,
        'cantidad_recibos': recibos.count(),
        'afiliaciones': afiliaciones,
        'total_afiliaciones': total_afiliaciones,
        'cantidad_afiliaciones': afiliaciones.count(),
        'total_pagado_general': total_pagado_general,
        **_detalle_movimientos(
            date(int(anio_periodo), int(mes_periodo), 1),
            date(int(anio_periodo) + int(mes_periodo) // 12, int(mes_periodo) % 12 + 1, 1) - timedelta(days=1),
        ),
        **_metadata_reporte(request),
    })


@login_required
@es_admin_o_tesorero
def reporte_anual(request):
    anio = request.GET.get('anio', '').strip()

    if not anio:
        anio = str(date.today().year)

    recibos = Cobro.objects.select_related(
        'lectura'
    ).filter(
        lectura__periodo__startswith=anio
    )

    pagos = Pago.objects.select_related(
        'recibo',
        'recibo__lectura'
    ).filter(
        recibo__lectura__periodo__startswith=anio,
        estado='Aprobado'
    )

    resumen_meses = []
    total_afiliaciones_anual = Decimal('0.00')
    total_egresos_anual = Decimal('0.00')
    total_extras_anual = Decimal('0.00')

    for numero_mes in range(1, 13):
        mes = f'{numero_mes:02d}'
        periodo = f'{anio}-{mes}'

        recibos_mes = recibos.filter(lectura__periodo=periodo)
        pagos_mes = pagos.filter(recibo__lectura__periodo=periodo)
        afiliaciones_mes = Afiliacion.objects.filter(
            fecha_pago__year=int(anio),
            fecha_pago__month=numero_mes
        )

        total_emitido = recibos_mes.aggregate(total=Sum('monto_total'))['total'] or Decimal('0.00')
        total_pagado = pagos_mes.aggregate(total=Sum('monto_pagado'))['total'] or Decimal('0.00')
        total_afiliaciones_mes = afiliaciones_mes.aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
        total_afiliaciones_anual += total_afiliaciones_mes
        total_egresos_mes = Egreso.objects.filter(
            anulado=False, fecha__year=int(anio), fecha__month=numero_mes
        ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
        total_egresos_anual += total_egresos_mes
        total_extras_mes = IngresoExtra.objects.filter(
            anulado=False, fecha__year=int(anio), fecha__month=numero_mes
        ).aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
        total_extras_anual += total_extras_mes

        consumo_mes = Decimal('0.00')
        for recibo in recibos_mes:
            consumo_mes += recibo.lectura.consumo_cubos

        resumen_meses.append({
            'periodo': periodo,
            'mes_nombre': MESES_NOMBRE[mes],
            'recibos': recibos_mes.count(),
            'emitido': total_emitido,
            'pagado': total_pagado,
            'pendiente': total_emitido - total_pagado,
            'consumo': consumo_mes,
            'afiliaciones': total_afiliaciones_mes,
            'extras': total_extras_mes,
            'egresos': total_egresos_mes,
        })

    total_emitido_anual = recibos.aggregate(total=Sum('monto_total'))['total'] or Decimal('0.00')
    total_pagado_anual = pagos.aggregate(total=Sum('monto_pagado'))['total'] or Decimal('0.00')

    # Detalle de quién pagó cada afiliación durante la gestión (para mostrar
    # nombre y no solo el total agregado por mes).
    afiliaciones_anual = Afiliacion.objects.select_related(
        'socio', 'medidor'
    ).filter(
        fecha_pago__year=int(anio)
    ).order_by('-fecha_pago')

    return render(request, 'reportes/anual.html', {
        'anio': anio,
        'resumen_meses': resumen_meses,
        'total_emitido_anual': total_emitido_anual,
        'total_pagado_anual': total_pagado_anual,
        'total_pendiente_anual': total_emitido_anual - total_pagado_anual,
        'total_afiliaciones_anual': total_afiliaciones_anual,
        'total_general_anual': total_pagado_anual + total_afiliaciones_anual,
        'total_egresos_anual': total_egresos_anual,
        'total_extras_anual': total_extras_anual,
        'saldo_anual': total_pagado_anual + total_afiliaciones_anual + total_extras_anual - total_egresos_anual,
        'afiliaciones_anual': afiliaciones_anual,
        **_detalle_movimientos(date(int(anio), 1, 1), date(int(anio), 12, 31)),
        **_metadata_reporte(request),
    })


@login_required
@es_admin_o_tesorero
def reporte_multas(request):
    periodo = request.GET.get('periodo', '').strip()
    anio = request.GET.get('anio', '').strip()

    recibos = Cobro.objects.select_related(
        'socio',
        'lectura',
        'lectura__medidor'
    ).all()

    if periodo:
        recibos = recibos.filter(lectura__periodo=periodo)

    if anio:
        recibos = recibos.filter(lectura__periodo__startswith=anio)

    recibos = recibos.filter(
        Q(recargo_falta_pago__gt=0) |
        Q(instalacion_clandestina__gt=0) |
        Q(multa_alteracion__gt=0) |
        Q(reconexion__gt=0) |
        Q(limpieza_tanque__gt=0) |
        Q(falta_asamblea__gt=0) |
        Q(otros__gt=0)
    ).order_by('-fecha_emision')

    totales = {
        'recargo_falta_pago': recibos.aggregate(t=Sum('recargo_falta_pago'))['t'] or Decimal('0.00'),
        'instalacion_clandestina': recibos.aggregate(t=Sum('instalacion_clandestina'))['t'] or Decimal('0.00'),
        'multa_alteracion': recibos.aggregate(t=Sum('multa_alteracion'))['t'] or Decimal('0.00'),
        'reconexion': recibos.aggregate(t=Sum('reconexion'))['t'] or Decimal('0.00'),
        'limpieza_tanque': recibos.aggregate(t=Sum('limpieza_tanque'))['t'] or Decimal('0.00'),
        'falta_asamblea': recibos.aggregate(t=Sum('falta_asamblea'))['t'] or Decimal('0.00'),
        'otros': recibos.aggregate(t=Sum('otros'))['t'] or Decimal('0.00'),
    }

    total_general = sum(totales.values(), Decimal('0.00'))

    return render(request, 'reportes/multas.html', {
        'recibos': recibos,
        'periodo': periodo,
        'periodo_nombre': nombre_periodo(periodo) if periodo else '',
        'anio': anio,
        'totales': totales,
        'total_general': total_general,
        **_metadata_reporte(request),
    })


@login_required
@es_admin_o_tesorero
def reporte_afiliaciones(request):
    tipo = request.GET.get('tipo', '').strip()
    fecha_inicio = request.GET.get('fecha_inicio', '').strip()
    fecha_fin = request.GET.get('fecha_fin', '').strip()
    q = request.GET.get('q', '').strip()

    afiliaciones = Afiliacion.objects.select_related(
        'socio', 'medidor', 'registrado_por'
    ).all()

    if tipo:
        afiliaciones = afiliaciones.filter(tipo=tipo)

    if fecha_inicio:
        fi = parse_date(fecha_inicio)
        if fi:
            afiliaciones = afiliaciones.filter(fecha_pago__gte=fi)

    if fecha_fin:
        ff = parse_date(fecha_fin)
        if ff:
            afiliaciones = afiliaciones.filter(fecha_pago__lte=ff)

    if q:
        afiliaciones = afiliaciones.filter(
            Q(socio__nombre_completo__icontains=q) |
            Q(socio__ci__icontains=q) |
            Q(medidor__numero_medidor__icontains=q)
        )

    afiliaciones = afiliaciones.order_by('-fecha_pago')

    total_afiliaciones = afiliaciones.aggregate(total=Sum('monto'))['total'] or Decimal('0.00')
    cantidad = afiliaciones.count()
    cantidad_nuevo = afiliaciones.filter(tipo='NUEVO').count()
    cantidad_transferencia = afiliaciones.filter(tipo='TRANSFERENCIA').count()

    return render(request, 'reportes/afiliaciones.html', {
        'afiliaciones': afiliaciones,
        'total_afiliaciones': total_afiliaciones,
        'cantidad': cantidad,
        'cantidad_nuevo': cantidad_nuevo,
        'cantidad_transferencia': cantidad_transferencia,
        'tipo': tipo,
        'tipos': Afiliacion.TIPO_CHOICES,
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
        'q': q,
        **_metadata_reporte(request),
    })

# =============================================================
# QRS GENÉRICOS (CRUD WEB) — SOLO ADMIN / TESORERO
# =============================================================

@login_required
@es_admin_o_tesorero
@requiere('qr_manual')
def qrs_lista(request):
    qrs = QRGenerico.objects.all().order_by('monto')
    return render(request, 'qrs/lista.html', {'qrs': qrs})

@login_required
@es_admin_o_tesorero
@requiere('qr_manual')
def qr_crear(request):
    if request.method == 'POST':
        monto = request.POST.get('monto', '').strip()
        imagen = request.FILES.get('imagen_qr')
        activo = request.POST.get('activo') == 'on'
        sin_monto = request.POST.get('sin_monto') == 'on'

        if not imagen:
            messages.error(request, 'La imagen es obligatoria.')
        elif not sin_monto and not monto:
            messages.error(request, 'El monto es obligatorio, o marca "QR genérico sin monto".')
        elif not sin_monto and QRGenerico.objects.filter(monto=monto).exists():
            messages.error(request, f'Ya existe un QR registrado para el monto de {monto} Bs.')
        elif sin_monto and activo and QRGenerico.objects.filter(monto__isnull=True, activo=True).exists():
            messages.error(request, 'Ya existe un QR genérico (sin monto) activo. Desactívalo antes de crear otro.')
        else:
            try:
                QRGenerico.objects.create(
                    monto=None if sin_monto else monto,
                    imagen_qr=imagen,
                    activo=activo
                )
                if sin_monto:
                    messages.success(request, 'QR genérico (sin monto) creado exitosamente.')
                else:
                    messages.success(request, f'QR de {monto} Bs creado exitosamente.')
                return redirect('qrs_lista')
            except Exception as e:
                messages.error(request, f'Error al guardar: {e}')

    return render(request, 'qrs/form.html', {'accion': 'Crear'})

@login_required
@es_admin_o_tesorero
@requiere('qr_manual')
def qr_editar(request, pk):
    qr = get_object_or_404(QRGenerico, pk=pk)

    if request.method == 'POST':
        monto = request.POST.get('monto', '').strip()
        imagen = request.FILES.get('imagen_qr')
        activo = request.POST.get('activo') == 'on'
        sin_monto = request.POST.get('sin_monto') == 'on'

        if not sin_monto and not monto:
            messages.error(request, 'El monto es obligatorio, o marca "QR genérico sin monto".')
        elif not sin_monto and QRGenerico.objects.filter(monto=monto).exclude(pk=qr.pk).exists():
            messages.error(request, f'Ya existe otro QR con el monto de {monto} Bs.')
        elif sin_monto and activo and QRGenerico.objects.filter(monto__isnull=True, activo=True).exclude(pk=qr.pk).exists():
            messages.error(request, 'Ya existe otro QR genérico (sin monto) activo. Desactívalo antes de activar este.')
        else:
            try:
                qr.monto = None if sin_monto else monto
                qr.activo = activo
                if imagen:  # Solo actualiza la imagen si se subió una nueva
                    qr.imagen_qr = imagen
                qr.save()
                messages.success(request, 'QR actualizado correctamente.')
                return redirect('qrs_lista')
            except Exception as e:
                messages.error(request, f'Error al actualizar: {e}')

    return render(request, 'qrs/form.html', {
        'accion': 'Editar',
        'qr': qr
    })

@login_required
@es_admin_o_tesorero
@requiere('qr_manual')
def qr_eliminar(request, pk):
    qr = get_object_or_404(QRGenerico, pk=pk)
    if request.method == 'POST':
        qr.delete()
        messages.success(request, 'QR eliminado correctamente.')
        return redirect('qrs_lista')
    return render(request, 'qrs/confirmar_eliminar.html', {'qr': qr})
# =============================================================
# ALIAS PARA COMPATIBILIDAD CON URLS ANTIGUAS
# =============================================================

cobro_generar = cobro_crear

# =============================================================
# AGREGA ESTAS FUNCIONES EN views_web.py
# Backup completo del sistema en Excel — descargable desde el panel
# =============================================================
@login_required
@es_admin_o_tesorero
def backup_vista(request):
    """Página principal de backup e importación de datos."""
    UsuarioModel = get_user_model()
    stats = {
        'socios': Socio.objects.count(),
        'medidores': Medidor.objects.count(),
        'lecturas': Lectura.objects.count(),
        'cobros': Cobro.objects.count(),
        'pagos': Pago.objects.count(),
        'afiliaciones': Afiliacion.objects.count(),
        'usuarios': UsuarioModel.objects.count(),
        'qrs_genericos': QRGenerico.objects.count(),
        'egresos': Egreso.objects.count(),
        'total_egresos': Egreso.objects.filter(anulado=False).aggregate(t=Sum('monto'))['t'] or Decimal('0.00'),
        'ingresos_extra': IngresoExtra.objects.count(),
        'total_ingresos_extra': IngresoExtra.objects.filter(anulado=False).aggregate(t=Sum('monto'))['t'] or Decimal('0.00'),
        'total_recaudado': Pago.objects.filter(estado='Aprobado').aggregate(t=Sum('monto_pagado'))['t'] or Decimal('0.00'),
        # Lo nuevo del SaaS (solo se muestra si la junta lo usa)
        'qrs_banco_pagados': QRBanco.objects.filter(estado=QRBanco.PAGADO).count(),
        'eventos_asistencia': EventoAsistencia.objects.count(),
        'multas_asistencia': MultaAsistencia.objects.exclude(estado='anulada').count(),
        'ahora': timezone.now(),
    }
    return render(request, 'backup/index.html', stats)

@login_required
@es_admin_o_tesorero
def backup_excel(request):
    """
    Genera un archivo Excel con TODOS los datos del sistema.
    Incluye hoja de Resumen Ejecutivo con estadísticas globales.
    Requiere confirmación por contraseña.
    """
    if request.method != 'POST':
        messages.error(request, 'Método no permitido. Debe confirmar con su contraseña.')
        return redirect('backup_vista')

    password_confirmacion = request.POST.get('password_confirmacion', '')
    if not request.user.check_password(password_confirmacion):
        messages.error(request, 'Contraseña incorrecta. No se pudo generar el backup.')
        return redirect('backup_vista')

    wb = openpyxl.Workbook()
    wb.remove(wb.active)  # Quitar hoja por defecto

    # Estilos
    azul = PatternFill("solid", fgColor="0D4F7C")
    azul_claro = PatternFill("solid", fgColor="E8F4FD")
    verde = PatternFill("solid", fgColor="1E8449")
    gris = PatternFill("solid", fgColor="F2F2F2")
    borde_fino = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )

    def encabezado(ws, columnas, color_fill=azul):
        ws.append(columnas)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF", size=10)
            cell.fill = color_fill
            cell.alignment = Alignment(horizontal='center', vertical='center')
            cell.border = borde_fino
        ws.row_dimensions[1].height = 20

    def autoajustar(ws):
        for col in ws.columns:
            max_len = max((len(str(cell.value or '')) for cell in col), default=0)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + 4, 50)

    def estilo_fila(ws, fila_num, fill=None):
        for cell in ws[fila_num]:
            cell.border = borde_fino
            cell.alignment = Alignment(vertical='center')
            if fill:
                cell.fill = fill

    # 1. Socios
    ws = wb.create_sheet("Socios")
    encabezado(ws, ['ID', 'Nombre Completo', 'CI', 'Código Cliente', 'Teléfono', 'Estado', 'Observación Retiro', 'Fecha Retiro'])
    for i, s in enumerate(Socio.objects.all().order_by('nombre_completo'), 2):
        ws.append([
            str(s.pk), s.nombre_completo, s.ci, s.codigo_cliente or '',
            s.telefono or '', s.estado, s.observacion_retiro or '',
            s.fecha_retiro.strftime('%d/%m/%Y') if s.fecha_retiro else ''
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 2. Medidores
    ws = wb.create_sheet("Medidores")
    encabezado(ws, ['ID', 'Número Medidor', 'Titular (Nombre)', 'Titular (CI)', 'Co-titulares (CI)', 'Manzano', 'Parcela', 'Estado'])
    for i, m in enumerate(Medidor.objects.select_related('socio').prefetch_related('co_titulares').all(), 2):
        co_titulares_ci = ', '.join(m.co_titulares.values_list('ci', flat=True))
        ws.append([
            str(m.pk), m.numero_medidor or '', m.socio.nombre_completo,
            m.socio.ci, co_titulares_ci, m.manzano or '', m.parcela or '', m.estado
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 3. Tarifas
    ws = wb.create_sheet("Tarifas")
    encabezado(ws, ['ID', 'Nombre', 'Costo por m³', 'Cuota Fija', 'Multa Atraso', 'Reconexión', 'Limpieza Tanque', 'Instalación Clandestina', 'Multa Alteración', 'Falta Asamblea', 'Costo Afiliación', 'Días Gracia', 'Activa'])
    for i, t in enumerate(Tarifa.objects.all().order_by('-id_tarifa'), 2):
        ws.append([
            t.id_tarifa, t.nombre, float(t.costo_por_cubo), float(t.cuota_fija),
            float(t.multa_atraso), float(t.costo_reconexion), float(t.costo_limpieza_tanque),
            float(t.costo_instalacion_clandestina), float(t.costo_multa_alteracion),
            float(t.costo_falta_asamblea), float(t.costo_afiliacion), t.dias_gracia,
            'Sí' if t.activa else 'No'
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 4. Lecturas
    ws = wb.create_sheet("Lecturas")
    encabezado(ws, ['ID', 'Número Medidor', 'Titular (CI)', 'Periodo', 'Lectura Anterior', 'Lectura Actual', 'Consumo m³', 'Fecha Lectura', 'Registrado por', 'Tiene Foto', 'Observación'])
    for i, l in enumerate(Lectura.objects.select_related('medidor', 'medidor__socio', 'creado_por').all().order_by('periodo'), 2):
        ws.append([
            str(l.pk), l.medidor.numero_medidor or '', l.medidor.socio.ci,
            l.periodo, float(l.lectura_anterior), float(l.lectura_actual),
            float(l.consumo_cubos), l.fecha_lectura.strftime('%d/%m/%Y %H:%M') if l.fecha_lectura else '',
            (l.creado_por.get_full_name() or l.creado_por.username) if l.creado_por else '',
            'Sí' if l.foto_evidencia else 'No',
            l.observacion or ''
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 5. Cobros
    ws = wb.create_sheet("Cobros")
    encabezado(ws, ['N° Recibo', 'Socio', 'CI', 'Medidor', 'Periodo', 'Fecha Emisión', 'Importe Consumo', 'Recargo Atraso', 'Reconexión', 'Limpieza Tanque', 'Instalación Clandestina', 'Multa Alteración', 'Falta Asamblea', 'Otros', 'Monto Total', 'Estado', 'Multas Asistencia'])
    for i, c in enumerate(Cobro.objects.select_related('socio', 'lectura', 'lectura__medidor').all().order_by('numero_recibo'), 2):
        ws.append([
            c.numero_recibo, c.socio.nombre_completo, c.socio.ci,
            c.lectura.medidor.numero_medidor or '', c.lectura.periodo,
            c.fecha_emision.strftime('%d/%m/%Y') if c.fecha_emision else '',
            float(c.importe_consumo), float(c.recargo_falta_pago),
            float(c.reconexion), float(c.limpieza_tanque),
            float(c.instalacion_clandestina), float(c.multa_alteracion),
            float(c.falta_asamblea), float(c.otros),
            float(c.monto_total), c.estado_pago, float(c.multas_asistencia)
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 6. Pagos
    ws = wb.create_sheet("Pagos")
    encabezado(ws, ['ID', 'N° Recibo', 'Socio (CI)', 'Fecha Pago', 'Monto Pagado', 'Método', 'Registrado por', 'Tiene Comprobante',
                    'Estado', 'N° Transacción', 'Motivo Rechazo', 'Revisado por', 'Fecha Revisión'], verde)
    for i, p in enumerate(Pago.objects.select_related('recibo', 'recibo__socio', 'registrado_por', 'revisado_por').all().order_by('fecha_pago'), 2):
        ws.append([
            str(p.pk), p.recibo.numero_recibo, p.recibo.socio.ci,
            p.fecha_pago.strftime('%d/%m/%Y %H:%M') if p.fecha_pago else '',
            float(p.monto_pagado), p.metodo_pago or '',
            (p.registrado_por.get_full_name() or p.registrado_por.username) if p.registrado_por else '',
            'Sí' if p.foto_comprobante else 'No',
            p.estado, p.nro_transaccion, p.motivo_rechazo,
            (p.revisado_por.get_full_name() or p.revisado_por.username) if p.revisado_por else '',
            timezone.localtime(p.fecha_revision).strftime('%d/%m/%Y %H:%M') if p.fecha_revision else '',
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 7. Afiliaciones
    ws = wb.create_sheet("Afiliaciones")
    encabezado(ws, ['ID', 'Socio (CI)', 'Medidor', 'Tipo', 'Monto (Bs)', 'Fecha Pago', 'Observación', 'Registrado por'])
    for i, a in enumerate(Afiliacion.objects.select_related('socio', 'medidor', 'registrado_por').all(), 2):
        ws.append([
            str(a.pk), a.socio.ci, a.medidor.numero_medidor if a.medidor else '',
            a.tipo, float(a.monto), a.fecha_pago.strftime('%d/%m/%Y') if a.fecha_pago else '',
            a.observacion or '',
            (a.registrado_por.get_full_name() or a.registrado_por.username) if a.registrado_por else ''
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 8. Usuarios
    ws = wb.create_sheet("Usuarios")
    encabezado(ws, ['Username', 'Nombre Completo', 'CI', 'Teléfono', 'Rol', 'Activo', 'Socio Vinculado (CI)'])
    UsuarioModel = get_user_model()
    for i, u in enumerate(UsuarioModel.objects.select_related('socio_perfil').all().order_by('rol', 'username'), 2):
        ws.append([
            u.username, u.get_full_name() or '', u.ci or '',
            u.telefono or '', u.rol, 'Sí' if u.activo else 'No',
            u.socio_perfil.ci if getattr(u, 'socio_perfil', None) else ''
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 9. QRs Genéricos
    ws = wb.create_sheet("QRs Genericos")
    encabezado(ws, ['ID', 'Monto (Bs)', 'Sin Monto Fijo', 'Activo', 'Fecha Creación'], verde)
    for i, q in enumerate(QRGenerico.objects.all().order_by('monto'), 2):
        ws.append([
            q.pk, float(q.monto) if q.monto is not None else '',
            'Sí' if q.monto is None else 'No',
            'Sí' if q.activo else 'No',
            q.fecha_creacion.strftime('%d/%m/%Y %H:%M') if q.fecha_creacion else ''
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 9b. QR del banco (juntas que cobran con banco). Solo es respaldo de
    # consulta: los datos del banco (usuario, contraseña...) nunca se exportan.
    ws = wb.create_sheet("QRs Banco")
    encabezado(ws, ['ID', 'N° Recibo', 'Socio', 'Monto (Bs)', 'Estado', 'Generado', 'Confirmado',
                    'Pagó', 'Documento', 'Monto pagado (Bs)', 'Transacción', 'Duplicado'], verde)
    for i, q in enumerate(QRBanco.objects.select_related('recibo__socio').order_by('creado'), 2):
        ws.append([
            q.pk, q.recibo.numero_recibo, q.recibo.socio.nombre_completo, float(q.monto),
            q.get_estado_display(), timezone.localtime(q.creado).strftime('%d/%m/%Y %H:%M'),
            timezone.localtime(q.confirmado_en).strftime('%d/%m/%Y %H:%M') if q.confirmado_en else '',
            q.pagador, q.documento_pagador,
            float(q.monto_pagado) if q.monto_pagado is not None else '', q.transaccion,
            'Sí' if q.duplicado else 'No',
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 9c. Control de asistencia (juntas que lo tienen activado)
    if request.junta and request.junta.asistencia:
        ws = wb.create_sheet("Eventos Asistencia")
        encabezado(ws, ['ID', 'Tipo', 'Título', 'Fecha', 'Inicio', 'Fin', 'Lugar', 'Tolerancia (min)',
                        'Multa falta (Bs)', 'Multa atraso (Bs)', 'Multas', 'Estado'], verde)
        for i, e in enumerate(EventoAsistencia.objects.order_by('fecha', 'hora_inicio'), 2):
            ws.append([e.pk, e.get_tipo_display(), e.titulo, e.fecha.strftime('%d/%m/%Y'),
                       e.hora_inicio.strftime('%H:%M'), e.hora_fin.strftime('%H:%M') if e.hora_fin else '',
                       e.lugar, e.tolerancia, float(e.multa_falta), float(e.multa_atraso),
                       e.get_multas_en_display(), e.get_estado_display()])
            estilo_fila(ws, i, gris if i % 2 == 0 else None)
        autoajustar(ws)

        ws = wb.create_sheet("Asistencias")
        encabezado(ws, ['Evento', 'Fecha', 'Socio', 'CI', 'Entrada', 'Salida', 'Estado', 'Marcado a mano', 'Observación'], verde)
        hora = lambda d: timezone.localtime(d).strftime('%H:%M') if d else ''
        for i, a in enumerate(Asistencia.objects.select_related('evento', 'socio')
                              .order_by('evento__fecha', 'evento_id', 'socio__nombre_completo'), 2):
            ws.append([a.evento.titulo, a.evento.fecha.strftime('%d/%m/%Y'), a.socio.nombre_completo, a.socio.ci,
                       hora(a.entrada), hora(a.salida), a.get_estado_display(),
                       'Sí' if a.manual else 'No', a.observacion])
            estilo_fila(ws, i, gris if i % 2 == 0 else None)
        autoajustar(ws)

        ws = wb.create_sheet("Multas Asistencia")
        encabezado(ws, ['ID', 'Socio', 'CI', 'Evento', 'Fecha evento', 'Motivo', 'Monto (Bs)', 'Se cobra',
                        'Estado', 'N° Recibo', 'Pagada', 'Método de pago', 'Motivo anulación'], verde)
        for i, m in enumerate(MultaAsistencia.objects.select_related('socio', 'evento', 'recibo').order_by('creado'), 2):
            ws.append([m.pk, m.socio.nombre_completo, m.socio.ci, m.evento.titulo, m.evento.fecha.strftime('%d/%m/%Y'),
                       m.get_motivo_display(), float(m.monto), m.get_destino_display(), m.get_estado_display(),
                       m.recibo.numero_recibo if m.recibo else '',
                       timezone.localtime(m.pagada_en).strftime('%d/%m/%Y %H:%M') if m.pagada_en else '',
                       m.metodo_pago, m.motivo_anulacion])
            estilo_fila(ws, i, gris if i % 2 == 0 else None)
        autoajustar(ws)

    # 9d. Historial de cambios de medidor (hoja nueva al final del grupo).
    ws = wb.create_sheet("Cambios de Medidor")
    encabezado(ws, ['Fecha', 'Titular (CI)', 'Número anterior', 'Número nuevo', 'Registrado por'])
    for i, c in enumerate(CambioMedidor.objects.select_related('medidor__socio', 'registrado_por').order_by('fecha'), 2):
        ws.append([timezone.localtime(c.fecha).strftime('%d/%m/%Y %H:%M'), c.medidor.socio.ci,
                   c.numero_anterior, c.numero_nuevo, c.registrado_por.username if c.registrado_por else ''])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 10. Categorías de egreso
    ws = wb.create_sheet("Categorias Egreso")
    encabezado(ws, ['ID', 'Nombre', 'Activa'])
    for i, cat in enumerate(CategoriaEgreso.objects.all(), 2):
        ws.append([cat.pk, cat.nombre, 'Sí' if cat.activo else 'No'])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 11. Egresos (gastos del comité, incluidos los anulados)
    ws = wb.create_sheet("Egresos")
    encabezado(ws, ['N°', 'Fecha', 'Categoría', 'Descripción', 'Pagado a', 'Monto (Bs)', 'N° Factura/Recibo',
                    'Tiene Foto', 'Anulado', 'Motivo Anulación', 'Registrado por', 'Fecha Registro'], verde)
    for i, e in enumerate(Egreso.objects.select_related('categoria', 'registrado_por').order_by('fecha', 'pk'), 2):
        ws.append([
            e.pk, e.fecha.strftime('%d/%m/%Y'), e.categoria.nombre, e.descripcion, e.pagado_a,
            float(e.monto), e.nro_respaldo,
            'Sí' if e.foto_respaldo else 'No',
            'Sí' if e.anulado else 'No', e.motivo_anulacion,
            (e.registrado_por.get_full_name() or e.registrado_por.username) if e.registrado_por else '',
            timezone.localtime(e.fecha_registro).strftime('%d/%m/%Y %H:%M') if e.fecha_registro else '',
        ])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 12. Categorías de ingreso extra
    ws = wb.create_sheet("Categorias Ingreso")
    encabezado(ws, ['ID', 'Nombre', 'Activa'])
    for i, cat in enumerate(CategoriaIngreso.objects.all(), 2):
        ws.append([cat.pk, cat.nombre, 'Sí' if cat.activo else 'No'])
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 13. Ingresos extra (venta de materiales, donaciones...; incluidos los anulados)
    from .views_ingresos import COLUMNAS_BACKUP, filas_backup
    ws = wb.create_sheet("Ingresos Extra")
    encabezado(ws, COLUMNAS_BACKUP, verde)
    for i, fila in enumerate(filas_backup(), 2):
        ws.append(fila)
        estilo_fila(ws, i, gris if i % 2 == 0 else None)
    autoajustar(ws)

    # 14. HOJA DE RESUMEN EJECUTIVO
    total_recaudado_backup = Pago.objects.filter(estado='Aprobado').aggregate(t=Sum('monto_pagado'))['t'] or Decimal('0.00')
    total_afiliaciones_backup = Afiliacion.objects.aggregate(t=Sum('monto'))['t'] or Decimal('0.00')
    total_egresos_backup = Egreso.objects.filter(anulado=False).aggregate(t=Sum('monto'))['t'] or Decimal('0.00')
    total_extras_backup = IngresoExtra.objects.filter(anulado=False).aggregate(t=Sum('monto'))['t'] or Decimal('0.00')
    ws_resumen = wb.create_sheet("Resumen")
    ws_resumen.sheet_view.showGridLines = False

    ws_resumen['A1'] = 'BACKUP DEL SISTEMA DE AGUA POTABLE'
    ws_resumen['A1'].font = Font(bold=True, size=14, color="0D4F7C")
    ws_resumen['A2'] = request.junta.encabezado if request.junta else ''
    ws_resumen['A2'].font = Font(size=11, color="555555")
    ws_resumen['A3'] = f'Generado el: {timezone.now().strftime("%d/%m/%Y %H:%M:%S")}'
    ws_resumen['A3'].font = Font(size=10, color="888888")

    ws_resumen['A5'] = 'RESUMEN Y TOTALES GENERALES'
    ws_resumen['A5'].font = Font(bold=True, size=11, color="0D4F7C")

    datos_resumen = [
        ('Total Socios Activos', Socio.objects.filter(estado='ACTIVO').count()),
        ('Total Medidores Activos', Medidor.objects.filter(estado='Activo').count()),
        ('Total Lecturas Registradas', Lectura.objects.count()),
        ('Total Cobros Generados', Cobro.objects.count()),
        ('Cobros Cancelados', Cobro.objects.filter(estado_pago='Cancelado').count()),
        ('Cobros Pendientes / Vencidos', Cobro.objects.filter(estado_pago__in=['Pendiente', 'En Revision', 'Vencido']).count()),
        ('Total Recaudado (Bs)', float(Pago.objects.filter(estado='Aprobado').aggregate(t=Sum('monto_pagado'))['t'] or 0)),
        ('Deuda Total Pendiente (Bs)', float(Cobro.objects.filter(estado_pago__in=['Pendiente', 'En Revision', 'Vencido']).aggregate(t=Sum('monto_total'))['t'] or 0)),
        ('Total Recaudado por Afiliaciones (Bs)', float(total_afiliaciones_backup)),
        ('Pagos En Revisión', Pago.objects.filter(estado='En Revision').count()),
        ('Pagos Rechazados', Pago.objects.filter(estado='Rechazado').count()),
        ('Ingresos Extra Registrados (sin anulados)', IngresoExtra.objects.filter(anulado=False).count()),
        ('Total Ingresos Extra (Bs)', float(total_extras_backup)),
        ('Egresos Registrados (sin anulados)', Egreso.objects.filter(anulado=False).count()),
        ('Total Egresos (Bs)', float(total_egresos_backup)),
        ('Saldo en Caja (Bs)', float(total_recaudado_backup + total_afiliaciones_backup
                                     + total_extras_backup - total_egresos_backup)),
        ('Total Usuarios del Sistema', UsuarioModel.objects.count()),
        ('Total QRs Genéricos', QRGenerico.objects.count()),
        ('QR del banco pagados', QRBanco.objects.filter(estado=QRBanco.PAGADO).count()),
        ('Eventos de asistencia', EventoAsistencia.objects.count()),
        ('Multas de asistencia sin cobrar (Bs)', float(MultaAsistencia.objects.filter(estado='pendiente')
                                                       .aggregate(t=Sum('monto'))['t'] or 0)),
    ]

    for idx, (label, valor) in enumerate(datos_resumen, 7):
        ws_resumen[f'A{idx}'] = label
        ws_resumen[f'B{idx}'] = valor
        ws_resumen[f'A{idx}'].font = Font(size=10)
        ws_resumen[f'B{idx}'].font = Font(bold=True, size=10)
        ws_resumen[f'A{idx}'].border = borde_fino
        ws_resumen[f'B{idx}'].border = borde_fino
        if idx % 2 == 0:
            ws_resumen[f'A{idx}'].fill = azul_claro
            ws_resumen[f'B{idx}'].fill = azul_claro

    ws_resumen.column_dimensions['A'].width = 40
    ws_resumen.column_dimensions['B'].width = 25

    fecha_str = timezone.now().strftime('%Y%m%d_%H%M')
    nombre_archivo = f'backup_sistema_agua_{fecha_str}.xlsx'

    # Con fotos: un .zip con este mismo Excel y las fotos de la junta (respaldo_fotos.py).
    if request.POST.get('incluir_fotos'):
        from django.http import FileResponse
        from .respaldo_fotos import armar_zip
        archivo, incluidas, faltan = armar_zip(wb, nombre_archivo, getattr(request, 'junta', None))
        nombre_zip = f'backup_sistema_agua_{fecha_str}_con_fotos.zip'
        registrar_bitacora(
            accion=Bitacora.ACCION_EXPORTAR,
            modelo='Backup Sistema',
            objeto_repr=nombre_zip,
            detalles=(f'Backup completo con {incluidas} fotos generado por '
                      f'{request.user.get_full_name() or request.user.username}.'
                      + (f' {faltan} fotos ya no estaban en el servidor.' if faltan else '')),
            usuario=request.user,
        )
        return FileResponse(archivo, as_attachment=True, filename=nombre_zip, content_type='application/zip')

    registrar_bitacora(
        accion=Bitacora.ACCION_EXPORTAR,
        modelo='Backup Sistema',
        objeto_repr=nombre_archivo,
        detalles=f'Backup completo generado por {request.user.get_full_name() or request.user.username}.',
        usuario=request.user,
    )

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{nombre_archivo}"'
    wb.save(response)
    return response


@login_required
@es_admin_o_tesorero
def descargar_plantilla_excel(request):
    """Genera y descarga una plantilla vacía para la importación masiva de datos."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    header_fill = PatternFill("solid", fgColor="0D4F7C")
    borde_fino = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))

    def crear_hoja(nombre, columnas):
        ws = wb.create_sheet(nombre)
        ws.append(columnas)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF", size=10)
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal='center', vertical='center')
            cell.border = borde_fino
        for col in ws.columns:
            ws.column_dimensions[get_column_letter(col[0].column)].width = 25

    crear_hoja("Socios", ['ci', 'nombre_completo', 'codigo_cliente', 'telefono', 'estado'])
    crear_hoja("Medidores", ['numero_medidor', 'ci_socio', 'co_titulares_ci', 'manzano', 'parcela', 'estado'])
    crear_hoja("Lecturas", ['numero_medidor', 'periodo', 'lectura_anterior', 'lectura_actual', 'observacion'])
    crear_hoja("Tarifas", ['nombre', 'costo_por_cubo', 'cuota_fija', 'multa_atraso', 'dias_gracia', 'activa'])
    crear_hoja("Afiliaciones", ['ci_socio', 'numero_medidor', 'tipo', 'monto', 'fecha_pago', 'observacion'])
    crear_hoja("Egresos", ['fecha', 'categoria', 'descripcion', 'pagado_a', 'monto', 'nro_factura_recibo'])
    # metodo: efectivo, qr o transferencia
    crear_hoja("Ingresos Extra", ['fecha', 'categoria', 'descripcion', 'recibido_de', 'metodo', 'monto'])

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="Plantilla_Importacion_Sistema_Agua.xlsx"'
    wb.save(response)
    return response


@login_required
@es_admin_o_tesorero
def importar_excel(request):
    """
    Importa masivamente datos desde un archivo Excel.
    Aplica Opción A (actualiza duplicados) y genera Cobros automáticos para lecturas.
    Requiere confirmación con contraseña.
    """
    if request.method != 'POST':
        return redirect('backup_vista')

    password_confirmacion = request.POST.get('password_confirmacion', '')
    if not request.user.check_password(password_confirmacion):
        messages.error(request, 'Contraseña incorrecta. Se canceló la importación.')
        return redirect('backup_vista')

    archivo = request.FILES.get('archivo_excel')
    if not archivo or not archivo.name.endswith(('.xlsx', '.xls')):
        messages.error(request, 'Por favor, selecciona un archivo de Excel válido (.xlsx).')
        return redirect('backup_vista')

    try:
        wb = openpyxl.load_workbook(archivo, data_only=True)
        socios_creados = medidores_creados = lecturas_creadas = tarifas_creadas = afiliaciones_creadas = egresos_creados = 0
        ingresos_extra_creados = 0

        with transaction.atomic():
            # 1. Cargar Socios
            if "Socios" in wb.sheetnames:
                ws = wb["Socios"]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if not row or not row[0] or not row[1]:
                        continue
                    ci, nombre = str(row[0]).strip(), str(row[1]).strip()
                    codigo = str(row[2]).strip() if len(row) > 2 and row[2] else None
                    telef = str(row[3]).strip() if len(row) > 3 and row[3] else None
                    est = str(row[4]).strip() if len(row) > 4 and row[4] else 'ACTIVO'

                    Socio.objects.update_or_create(
                        ci=ci,
                        defaults={
                            'nombre_completo': nombre,
                            'codigo_cliente': codigo,
                            'telefono': telef,
                            'estado': est,
                        }
                    )
                    socios_creados += 1

            # 2. Cargar Medidores
            if "Medidores" in wb.sheetnames:
                ws = wb["Medidores"]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if not row or not row[0] or not row[1]:
                        continue
                    num_med, ci_soc = str(row[0]).strip(), str(row[1]).strip()
                    co_titulares_raw = str(row[2]).strip() if len(row) > 2 and row[2] else ''
                    manzano = str(row[3]).strip() if len(row) > 3 and row[3] else None
                    parcela = str(row[4]).strip() if len(row) > 4 and row[4] else None
                    estado = str(row[5]).strip() if len(row) > 5 and row[5] else 'Activo'

                    socio = Socio.objects.filter(ci=ci_soc).first()
                    if socio:
                        medidor, _ = Medidor.objects.update_or_create(
                            numero_medidor=num_med,
                            defaults={
                                'socio': socio,
                                'manzano': manzano,
                                'parcela': parcela,
                                'estado': estado,
                            }
                        )
                        if co_titulares_raw:
                            cis_co_titulares = [c.strip() for c in co_titulares_raw.split(',') if c.strip()]
                            socios_co_titulares = Socio.objects.filter(ci__in=cis_co_titulares)
                            medidor.co_titulares.set(socios_co_titulares)
                        medidores_creados += 1

            # 3. Cargar Tarifas
            if "Tarifas" in wb.sheetnames:
                ws = wb["Tarifas"]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if not row or not row[0]:
                        continue
                    nom = str(row[0]).strip()
                    costo_cubo = Decimal(str(row[1] or '0'))
                    cuota_f = Decimal(str(row[2] or '0'))
                    multa_a = Decimal(str(row[3] or '0'))
                    dias_g = int(row[4] or 0)
                    activa = str(row[5]).strip().lower() in ['si', 'sí', 'true', '1'] if len(row) > 5 else False

                    if activa:
                        Tarifa.objects.update(activa=False)

                    Tarifa.objects.update_or_create(
                        nombre=nom,
                        defaults={
                            'costo_por_cubo': costo_cubo,
                            'cuota_fija': cuota_f,
                            'multa_atraso': multa_a,
                            'dias_gracia': dias_g,
                            'activa': activa,
                        }
                    )
                    tarifas_creadas += 1

            # 4. Cargar Lecturas (Gatilla el post_save para generar Cobros automáticamente)
            if "Lecturas" in wb.sheetnames:
                ws = wb["Lecturas"]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if not row or not row[0] or not row[1]:
                        continue
                    num_med, per = str(row[0]).strip(), str(row[1]).strip()
                    l_ant = Decimal(str(row[2] or '0'))
                    l_act = Decimal(str(row[3] or '0'))
                    obs = str(row[4]).strip() if len(row) > 4 and row[4] else None

                    medidor = Medidor.objects.filter(numero_medidor=num_med).first()
                    if medidor:
                        lectura, created = Lectura.objects.update_or_create(
                            medidor=medidor,
                            periodo=per,
                            defaults={
                                'lectura_anterior': l_ant,
                                'lectura_actual': l_act,
                                'observacion': obs,
                                'creado_por': request.user,
                            }
                        )
                        lecturas_creadas += 1

            # 5. Cargar Afiliaciones
            if "Afiliaciones" in wb.sheetnames:
                ws = wb["Afiliaciones"]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if not row or not row[0]:
                        continue
                    ci_soc = str(row[0]).strip()
                    num_med = str(row[1]).strip() if len(row) > 1 and row[1] else None
                    tipo = str(row[2]).strip().upper() if len(row) > 2 and row[2] else 'NUEVO'
                    monto = Decimal(str(row[3] or '0')) if len(row) > 3 else Decimal('0')
                    fecha_raw = row[4] if len(row) > 4 else None
                    obs = str(row[5]).strip() if len(row) > 5 and row[5] else None

                    if hasattr(fecha_raw, 'date'):
                        fecha_pago_afil = fecha_raw.date() if hasattr(fecha_raw, 'hour') else fecha_raw
                    elif fecha_raw:
                        fecha_pago_afil = parse_date(str(fecha_raw)) or date.today()
                    else:
                        fecha_pago_afil = date.today()

                    socio = Socio.objects.filter(ci=ci_soc).first()
                    if not socio:
                        continue
                    medidor = Medidor.objects.filter(numero_medidor=num_med).first() if num_med else None

                    Afiliacion.objects.update_or_create(
                        socio=socio,
                        defaults={
                            'medidor': medidor,
                            'tipo': tipo if tipo in ('NUEVO', 'TRANSFERENCIA') else 'NUEVO',
                            'monto': monto,
                            'fecha_pago': fecha_pago_afil,
                            'observacion': obs,
                            'registrado_por': request.user,
                        }
                    )
                    afiliaciones_creadas += 1

            # 6. Cargar Egresos (hoja de la plantilla: fecha, categoria,
            # descripcion, pagado_a, monto, nro_factura_recibo)
            if "Egresos" in wb.sheetnames:
                ws = wb["Egresos"]
                encabezados = [str(c or '').strip().lower() for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True), [])]
                # La hoja "Egresos" del backup tiene otras columnas: esa no
                # se importa, para no mezclar ni duplicar gastos.
                if encabezados[:3] == ['fecha', 'categoria', 'descripcion']:
                    for row in ws.iter_rows(min_row=2, values_only=True):
                        if not row or len(row) < 5 or not row[1] or not row[2] or not row[4]:
                            continue
                        fecha_raw = row[0]
                        if hasattr(fecha_raw, 'date'):
                            fecha_egreso = fecha_raw.date() if hasattr(fecha_raw, 'hour') else fecha_raw
                        elif fecha_raw:
                            fecha_egreso = parse_date(str(fecha_raw)) or date.today()
                        else:
                            fecha_egreso = date.today()

                        nombre_categoria = ' '.join(str(row[1]).split())[:80]
                        categoria = CategoriaEgreso.objects.filter(nombre__iexact=nombre_categoria).first()
                        if not categoria:
                            categoria = CategoriaEgreso.objects.create(nombre=nombre_categoria)

                        descripcion = str(row[2]).strip()[:255]
                        monto = Decimal(str(row[4])).quantize(Decimal('0.01'))
                        if monto <= 0:
                            continue

                        # Si se sube dos veces el mismo archivo, no se repite el gasto.
                        if Egreso.objects.filter(fecha=fecha_egreso, categoria=categoria,
                                                 descripcion=descripcion, monto=monto).exists():
                            continue

                        Egreso.objects.create(
                            fecha=fecha_egreso,
                            categoria=categoria,
                            descripcion=descripcion,
                            pagado_a=str(row[3]).strip()[:150] if row[3] else '',
                            monto=monto,
                            nro_respaldo=str(row[5]).strip()[:50] if len(row) > 5 and row[5] else '',
                            registrado_por=request.user,
                        )
                        egresos_creados += 1

            # Ingresos extra: acepta la hoja de la plantilla y la del backup.
            if "Ingresos Extra" in wb.sheetnames:
                from .views_ingresos import importar_hoja
                ingresos_extra_creados = importar_hoja(wb["Ingresos Extra"], request.user)

        messages.success(
            request,
            f'¡Importación completada exitosamente! Registros procesados: '
            f'{socios_creados} socios, {medidores_creados} medidores, {tarifas_creadas} tarifas, '
            f'{lecturas_creadas} lecturas con sus cobros automáticos, {afiliaciones_creadas} afiliaciones, '
            f'{egresos_creados} egresos, {ingresos_extra_creados} ingresos extra.'
        )

        registrar_bitacora(
            accion=Bitacora.ACCION_IMPORTAR,
            modelo='Backup Sistema',
            objeto_repr=archivo.name,
            detalles=(
                f'Importación desde Excel: {socios_creados} socios, {medidores_creados} medidores, '
                f'{tarifas_creadas} tarifas, {lecturas_creadas} lecturas, {afiliaciones_creadas} afiliaciones, '
                f'{egresos_creados} egresos, {ingresos_extra_creados} ingresos extra procesados.'
            ),
            usuario=request.user,
        )

    except Exception as e:
        messages.error(request, f'Ocurrió un error al procesar el archivo Excel: {str(e)}')

    return redirect('backup_vista')


# =============================================================
# CONFIGURACIÓN — Bitácora (solo lectura)
# =============================================================
@login_required
@es_solo_admin
def bitacora_lista(request):
    """
    Vista de solo lectura de la bitácora de auditoría.
    No expone ninguna acción de editar/eliminar: es un registro histórico.
    """
    registros = Bitacora.objects.select_related('usuario').all()

    modelo = request.GET.get('modelo', '').strip()
    accion = request.GET.get('accion', '').strip()
    usuario_q = request.GET.get('usuario', '').strip()
    desde = request.GET.get('desde', '').strip()
    hasta = request.GET.get('hasta', '').strip()

    if modelo:
        registros = registros.filter(modelo=modelo)
    if accion:
        registros = registros.filter(accion=accion)
    if usuario_q:
        registros = registros.filter(usuario_nombre__icontains=usuario_q)
    if desde:
        registros = registros.filter(fecha__date__gte=desde)
    if hasta:
        registros = registros.filter(fecha__date__lte=hasta)

    modelos_disponibles = Bitacora.objects.values_list('modelo', flat=True).distinct().order_by('modelo')

    paginator = Paginator(registros, 50)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, 'configuracion/bitacora_lista.html', {
        'page_obj': page_obj,
        'modelos_disponibles': modelos_disponibles,
        'acciones_disponibles': Bitacora.ACCION_CHOICES,
        'filtros': {
            'modelo': modelo, 'accion': accion, 'usuario': usuario_q,
            'desde': desde, 'hasta': hasta,
        },
    })

# =============================================================
# FOTOS (media) QUE YA NO ESTÁN EN EL SERVIDOR
# =============================================================

def servir_media(request, path):
    """
    Entrega las fotos de /media/ (comprobantes, lecturas, QRs, egresos).
    Si la foto ya no existe (por ejemplo, se borró en un despliegue antiguo,
    antes de tener el volumen de Railway), en vez de la página
    "Page not found (404)" muestra un aviso que se entiende.
    """
    from django.conf import settings
    from django.http import Http404
    from django.views.static import serve

    try:
        return serve(request, path, document_root=settings.MEDIA_ROOT)
    except Http404:
        return render(request, 'media_no_disponible.html', {'ruta': path}, status=404)
