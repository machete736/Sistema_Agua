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
  GET  /central-api/estado/                  -> {"sistema", "clientes": [{"id", "nombre", "activo", "datos"}]}
  POST /central-api/clientes/<id>/suspender/ -> {"id", "activo": false}
  POST /central-api/clientes/<id>/activar/   -> {"id", "activo": true}
"""
import hmac
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import tenant
from .models import Bitacora, Junta, Socio, registrar_bitacora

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


def _junta_json(junta):
    return {
        'id': junta.slug,
        'nombre': junta.nombre,
        'activo': junta.activa,
        'datos': {
            'socios': Socio.todos.filter(junta=junta).exclude(estado='RETIRADO').count(),
            'creado': junta.creado.date().isoformat(),
        },
    }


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
