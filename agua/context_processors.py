"""Datos de la junta activa para todas las plantillas (nombre, logo, funciones)."""


def junta(request):
    return {'junta': getattr(request, 'junta', None)}
