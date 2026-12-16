"""
Multi-junta (SaaS): cada consulta ve solo los datos de la junta activa.

Cómo funciona, en sencillo:
  - En cada petición, `JuntaMiddleware` (y, en la API móvil, la autenticación
    JWT) "activa" la junta del usuario en una variable de contexto.
  - Los modelos de una junta usan el manager `PorJunta`, que agrega solo el
    filtro `junta = junta activa`. Así ninguna pantalla puede mostrar por
    error datos de otra junta, aunque la vista no diga nada de juntas.
  - Al crear un registro, su campo `junta` toma la junta activa (o la de su
    "padre": un cobro la toma de su lectura, un pago la de su cobro...).

Fuera de una petición (shell, migraciones, comandos como aplicar_recargos)
no hay junta activa y no se filtra nada: ahí el código debe filtrar a mano.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.contrib.auth.models import UserManager
from django.db import models

_actual = ContextVar('junta_actual', default=None)

# Usuario con sesión pero sin junta (y que no es el dueño del SaaS): no ve nada.
NINGUNA = 'ninguna'


def actual():
    """La junta activa, o None."""
    junta = _actual.get()
    return None if junta is NINGUNA else junta


def activar(junta):
    """Activa una junta (o NINGUNA / None) y devuelve el token para `desactivar`."""
    return _actual.set(junta)


def desactivar(token):
    _actual.reset(token)


@contextmanager
def en_junta(junta):
    """Para comandos y pruebas: `with en_junta(paraiso): ...`"""
    token = activar(junta)
    try:
        yield junta
    finally:
        desactivar(token)


def junta_actual_id():
    junta = actual()
    return junta.pk if junta else None


def filtrar(qs):
    """Aplica a mano el filtro de la junta activa a una consulta ya armada."""
    return _filtrar(qs)


def _filtrar(qs):
    junta = _actual.get()
    if junta is None:
        return qs
    if junta is NINGUNA:
        return qs.none()
    return qs.filter(junta_id=junta.pk)


class PorJunta(models.Manager):
    """Manager que muestra solo los registros de la junta activa."""

    def get_queryset(self):
        return _filtrar(super().get_queryset())


class UsuariosPorJunta(UserManager):
    """Igual que PorJunta, pero conserva create_user / create_superuser."""

    def get_queryset(self):
        return _filtrar(super().get_queryset())
