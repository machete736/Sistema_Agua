"""
Autenticación de la API móvil con juntas (SaaS).
(La vista del token está en token_junta.py: si estuviera aquí, DRF caería
en una importación circular al cargar esta clase desde settings.)

Inicio de sesión (POST /api/token/):
  - La app de cada junta nueva envía {"junta": "<dirección>", "username": CI, "password": ...}.
    El usuario real del socio es "<dirección>.<CI>", así el mismo CI puede
    estar en dos juntas sin chocar.
  - La app de Paraíso que ya está instalada no envía "junta": sigue entrando
    con su CI tal cual (junta con `app_legado`).

En cada petición con JWT se activa la junta del usuario, para que la API
solo vea sus datos (el middleware no puede hacerlo: el JWT se lee después).
"""
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from . import tenant
from .middleware_junta import MENSAJE_SUSPENDIDA
from .models import Junta, Usuario


def _revisar_junta(usuario):
    """Corta el acceso si la junta está suspendida o no tiene activada la app."""
    if not usuario.junta_id:
        return None
    junta = Junta.objects.get(pk=usuario.junta_id)
    if not junta.activa:
        raise AuthenticationFailed(MENSAJE_SUSPENDIDA)
    if usuario.rol == Usuario.ROL_SOCIO and not junta.tiene('app_movil'):
        raise AuthenticationFailed('Tu junta no tiene activada la app móvil.')
    return junta


class JWTConJunta(JWTAuthentication):
    def authenticate(self, request):
        resultado = super().authenticate(request)
        if resultado is not None:
            junta = _revisar_junta(resultado[0])
            if junta is not None:
                # El middleware restaura el valor anterior al terminar la petición.
                tenant.activar(junta)
        return resultado
