"""
API privada para la plataforma central del dueño (otro proyecto, en C:\\Central).

La central la usa para ver las juntas y suspender o activar una por falta de
pago. Suspender es lo mismo que desmarcar "activa" en /plataforma/: nadie de la
junta entra, ni por la web ni por la app (ver middleware_junta.py y
autenticacion.py).

Seguridad: cada petición trae `Authorization: Bearer <CENTRAL_API_CLAVE>`.
Si la variable no está puesta (o es corta), la API no existe (404). La clave
se compara en tiempo constante para no dar pistas.

Contrato (igual para todos los sistemas del dueño):
  GET  /central-api/estado/                  -> {"sistema", "clientes": [{"id", "nombre", "activo", "datos",
                                                 "funciones": [...], "plan": null}]}
  POST /central-api/clientes/<id>/suspender/ -> {"id", "activo": false}
  POST /central-api/clientes/<id>/activar/   -> {"id", "activo": true}
  POST /central-api/clientes/<id>/funciones/ con {"funciones": {"<id>": valor}} -> el cliente como en estado/
  POST /central-api/clientes/<id>/clave/     con {"usuario": "<admin>"} -> {"usuario", "clave", "ingreso"}

Cada cliente trae "acceso": {"ingreso": "/<dirección>/", "usuarios": [administradores activos]}. "clave/"
le pone una contraseña nueva (al azar) a uno de esos administradores y la devuelve UNA vez: la central
se la muestra al dueño para pasársela al cliente que la olvidó, sin guardarla.

Cada función: {"id", "nombre", "tipo": "si_no" | "opcion", "valor", "opciones": [[valor, texto], ...]
(solo en "opcion"), "aviso": texto opcional}. Agua no tiene planes: "plan" va en null.
"""
import hmac
import json
import secrets
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import tenant
from .models import FUNCIONES_JUNTA, Bitacora, Junta, Socio, Usuario, registrar_bitacora
from .views_plataforma import _banco_listo

# Funciones de sí/no que la central puede prender o apagar (campos de Junta).
FUNCIONES_SI_NO = ['app_movil', 'ocr_lecturas', 'asistencia']

LARGO_MINIMO_CLAVE = 32


def con_clave_central(vista):
    @wraps(vista)
    def envoltura(request, *args, **kwargs):
        clave = getattr(settings, 'CENTRAL_API_CLAVE', '')
        if len(clave) < LARGO_MINIMO_CLAVE:
            return JsonResponse({'error': 'No encontrado.'}, status=404)
        enviada = request.headers.get('Authorization', '')
        if not hmac.compare_digest(enviada.encode(), f'Bearer {clave}'.encode()):
            return JsonResponse({'error': 'Clave incorrecta.'}, status=401)
        return vista(request, *args, **kwargs)
    # La central no tiene sesión ni token CSRF: la protege la clave.
    return csrf_exempt(envoltura)


def _funciones(junta):
    funciones = [{'id': campo, 'nombre': FUNCIONES_JUNTA[campo], 'tipo': 'si_no', 'valor': getattr(junta, campo)}
                 for campo in FUNCIONES_SI_NO]
    cobro = {'id': 'cobro_qr', 'nombre': 'Cobro por QR', 'tipo': 'opcion', 'valor': junta.cobro_qr,
             'opciones': [list(o) for o in Junta.COBRO_QR_CHOICES]}
    if junta.cobro_qr == Junta.COBRO_BANCO and not _banco_listo(junta):
        cobro['aviso'] = 'Faltan los datos del banco: cárgalos en /plataforma/ del Sistema de Agua.'
    return funciones + [cobro]


def _junta_json(junta):
    return {
        'id': junta.slug,
        'nombre': junta.nombre,
        'activo': junta.activa,
        'datos': {
            'socios': Socio.todos.filter(junta=junta).exclude(estado='RETIRADO').count(),
            'creado': junta.creado.date().isoformat(),
        },
        'funciones': _funciones(junta),
        'plan': None,
        'acceso': _acceso(junta),
    }


def _administradores(junta):
    return Usuario.todos.filter(junta=junta, rol=Usuario.ROL_ADMIN, is_active=True).order_by('username')


def _acceso(junta):
    return {'ingreso': f'/{junta.slug}/', 'usuarios': list(_administradores(junta).values_list('username', flat=True))}


LETRAS_CLAVE = 'abcdefghjkmnpqrstuvwxyz23456789'  # sin 0/o, 1/l/i: se dicta sin confundir


def clave_al_azar():
    """Ej.: k7m2-p9qx-3hta (12 letras al azar, fácil de dictar por teléfono)."""
    return '-'.join(''.join(secrets.choice(LETRAS_CLAVE) for _ in range(4)) for _ in range(3))


@con_clave_central
@require_GET
def estado(request):
    return JsonResponse({
        'sistema': 'agua',
        'clientes': [_junta_json(j) for j in Junta.objects.order_by('nombre')],
    })


def _cambiar(request, slug, activa):
    junta = get_object_or_404(Junta, slug=slug)
    if junta.activa != activa:
        junta.activa = activa
        junta.save(update_fields=['activa'])
        # Queda en la bitácora de la propia junta, para que se sepa quién la apagó.
        with tenant.en_junta(junta):
            registrar_bitacora(
                Bitacora.ACCION_EDITAR, 'Junta', junta.pk, junta.nombre,
                detalles=('Activada' if activa else 'Suspendida') + ' desde la plataforma central.')
    return JsonResponse({'id': junta.slug, 'activo': junta.activa})


@con_clave_central
@require_POST
def suspender(request, slug):
    return _cambiar(request, slug, False)


@con_clave_central
@require_POST
def activar(request, slug):
    return _cambiar(request, slug, True)


@con_clave_central
@require_POST
def funciones(request, slug):
    """Cambia las funciones de una junta. Solo las que vienen; si una no vale, no se cambia ninguna."""
    junta = get_object_or_404(Junta, slug=slug)
    try:
        pedidas = json.loads(request.body or b'{}').get('funciones')
    except (ValueError, AttributeError):
        pedidas = None
    if not isinstance(pedidas, dict) or not pedidas:
        return JsonResponse({'error': 'Falta {"funciones": {...}}.'}, status=400)

    validas_cobro = dict(Junta.COBRO_QR_CHOICES)
    cambios = []
    for clave, valor in pedidas.items():
        if clave in FUNCIONES_SI_NO and isinstance(valor, bool):
            if getattr(junta, clave) != valor:
                setattr(junta, clave, valor)
                cambios.append(f"{FUNCIONES_JUNTA[clave]}: {'sí' if valor else 'no'}")
        elif clave == 'cobro_qr' and valor in validas_cobro:
            if junta.cobro_qr != valor:
                junta.cobro_qr = valor
                cambios.append(f'Cobro por QR: {validas_cobro[valor]}')
        else:
            return JsonResponse({'error': f'Función o valor no válido: {clave}.'}, status=400)

    if cambios:
        junta.save(update_fields=FUNCIONES_SI_NO + ['cobro_qr'])
        with tenant.en_junta(junta):
            registrar_bitacora(Bitacora.ACCION_EDITAR, 'Junta', junta.pk, junta.nombre,
                               detalles='Desde la plataforma central: ' + '; '.join(cambios))
    return JsonResponse(_junta_json(junta))


@con_clave_central
@require_POST
def nueva_clave(request, slug):
    """Contraseña nueva para un administrador de la junta (lo olvidó). Se devuelve una sola vez."""
    junta = get_object_or_404(Junta, slug=slug)
    try:
        nombre = str(json.loads(request.body or b'{}').get('usuario') or '')
    except (ValueError, AttributeError):
        nombre = ''
    usuario = _administradores(junta).filter(username=nombre).first()
    if usuario is None:
        return JsonResponse({'errores': {'usuario': 'No es un administrador activo de esta junta.'}}, status=400)
    clave = clave_al_azar()
    usuario.set_password(clave)  # cierra también las sesiones abiertas de ese usuario
    usuario.save(update_fields=['password'])
    with tenant.en_junta(junta):
        registrar_bitacora(Bitacora.ACCION_EDITAR, 'Usuario', usuario.pk, usuario.username,
                           detalles='Contraseña nueva desde la plataforma central.')
    return JsonResponse({'usuario': usuario.username, 'clave': clave, 'ingreso': f'/{junta.slug}/'})


# ── Entrar desde la central sin contraseña ──
# La central firma un pase con la misma CENTRAL_API_CLAVE: vale 60 segundos y una
# sola vez. Sin cliente ("c"), se entra a /plataforma/ como el usuario
# "central.dueno" (dueño del SaaS, sin contraseña: no se puede usar en la
# pantalla de ingreso). Con {"c": <junta>, "u": <administrador opcional>} se
# entra a esa junta como su administrador, para ayudarla.
SAL_ENTRAR = 'central-entrar'
USUARIO_CENTRAL = 'central.dueno'
PASE_SEGUNDOS = 60


def _usuario_central():
    usuario, nuevo = Usuario.todos.get_or_create(username=USUARIO_CENTRAL, defaults={
        'is_superuser': True, 'is_staff': True, 'first_name': 'Dueño (desde la central)'})
    if nuevo or usuario.has_usable_password() or not usuario.is_superuser or not usuario.is_active:
        usuario.is_superuser = usuario.is_staff = usuario.is_active = True
        usuario.set_unusable_password()
        usuario.save()
    return usuario


@csrf_exempt
@require_POST
def entrar(request):
    from django.contrib.auth import login
    from django.core import signing
    from django.core.cache import cache
    from django.http import HttpResponseForbidden
    from django.shortcuts import redirect

    clave = getattr(settings, 'CENTRAL_API_CLAVE', '')
    if len(clave) < LARGO_MINIMO_CLAVE:
        return JsonResponse({'error': 'No encontrado.'}, status=404)
    try:
        pase = signing.loads(request.POST.get('pase', ''), key=clave, salt=SAL_ENTRAR, max_age=PASE_SEGUNDOS)
    except signing.BadSignature:
        return HttpResponseForbidden('El pase venció o no es válido. Vuelve a entrar desde la central.')
    numero = str(pase.get('n', '')) if isinstance(pase, dict) else ''
    # cache.add solo guarda si no existía: el mismo pase no sirve dos veces.
    if len(numero) < 16 or not cache.add(f'central-pase:{numero}', 1, PASE_SEGUNDOS * 2):
        return HttpResponseForbidden('Ese pase ya se usó. Vuelve a entrar desde la central.')
    if not pase.get('c'):
        login(request, _usuario_central(), backend='django.contrib.auth.backends.ModelBackend')
        return redirect('plataforma')

    # Pase para un cliente: se entra a esa junta COMO su administrador (para ayudarla si pasa algo).
    from .views_web import redirect_por_rol
    junta = Junta.objects.filter(slug=str(pase['c'])).first()
    if junta is None:
        return HttpResponseForbidden('Esa junta ya no existe en el Sistema de Agua.')
    if not junta.activa:
        return HttpResponseForbidden('Esa junta está suspendida: actívala primero desde la central.')
    admins = _administradores(junta)
    usuario = admins.filter(username=str(pase['u'])).first() if pase.get('u') else admins.first()
    if usuario is None:
        return HttpResponseForbidden('Esa junta no tiene un administrador activo con quien entrar.')
    login(request, usuario, backend='django.contrib.auth.backends.ModelBackend')
    return redirect(redirect_por_rol(usuario))
