"""Datos de la junta activa para todas las plantillas (nombre, logo, íconos, funciones)."""
from django.utils.functional import SimpleLazyObject

from . import iconos
from .models import Junta


def _junta_de_la_pagina(request):
    """La junta en uso o, en su página de ingreso (/<dirección>/), la de esa dirección."""
    junta = getattr(request, 'junta', None)
    match = getattr(request, 'resolver_match', None)
    if junta is None and match is not None and match.url_name == 'login_junta':
        junta = Junta.objects.filter(slug=match.kwargs.get('slug')).first()
    return junta


def junta(request):
    return {
        'junta': getattr(request, 'junta', None),
        'iconos': SimpleLazyObject(lambda: iconos.links(_junta_de_la_pagina(request))),
    }
