"""
Activa la junta del usuario en cada petición (ver tenant.py).

  - Usuario de una junta: se activa su junta. Si la junta está suspendida,
    se cierra su sesión.
  - Dueño del SaaS (superusuario sin junta): sin filtro mientras está en el
    panel /plataforma/; si "entra" a una junta desde ahí, se activa esa.
  - Cualquier otro usuario con sesión pero sin junta: no ve nada.
  - Sin sesión (pantalla de login, API móvil antes del JWT): sin filtro; la
    autenticación JWT activa la junta después (ver autenticacion.py).
"""
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

from . import tenant
from .models import Junta

# Clave de sesión con la junta a la que entró el dueño del SaaS.
SESION_JUNTA = 'junta_id'

MENSAJE_SUSPENDIDA = ('El servicio de tu junta está suspendido. '
                      'Comunícate con el proveedor del sistema.')


class JuntaMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.junta = None
        valor = None
        usuario = request.user

        if usuario.is_authenticated:
            if usuario.junta_id:
                junta = Junta.objects.get(pk=usuario.junta_id)
                if not junta.activa:
                    logout(request)
                    messages.error(request, MENSAJE_SUSPENDIDA)
                    return redirect('login')
                request.junta = valor = junta
            elif usuario.is_superuser:
                junta_id = request.session.get(SESION_JUNTA)
                if junta_id:
                    request.junta = Junta.objects.filter(pk=junta_id).first()
                valor = request.junta  # None = sin filtro (panel /plataforma/)
            else:
                valor = tenant.NINGUNA

        token = tenant.activar(valor)
        try:
            return self.get_response(request)
        finally:
            tenant.desactivar(token)
