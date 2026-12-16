"""Freno contra quien prueba contraseñas: tras varios ingresos fallidos se bloquea un rato.

- Mismo usuario desde la misma conexión: 5 fallos = 15 minutos sin poder probar.
- Una conexión con muchos usuarios distintos: 20 fallos = 15 minutos (no bloquea a toda una junta por un descuido).
Se usa en el login web (views_web.login_view) y en el de la app móvil (token_junta).
La IP real detrás de Railway es la ÚLTIMA de X-Forwarded-For (las primeras las puede inventar cualquiera).
"""
from django.core.cache import cache

MINUTOS = 15
POR_USUARIO = 5
POR_IP = 20


def ip_de(request):
    reenviada = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if reenviada:
        return reenviada.split(',')[-1].strip()
    return request.META.get('REMOTE_ADDR', '')


def _llaves(request, usuario):
    ip = ip_de(request)
    return f'login:ip:{ip}', f'login:u:{ip}:{(usuario or "").strip().lower()[:150]}'


def bloqueado(request, usuario):
    por_ip, por_usuario = _llaves(request, usuario)
    return cache.get(por_ip, 0) >= POR_IP or cache.get(por_usuario, 0) >= POR_USUARIO


def fallo(request, usuario):
    for llave in _llaves(request, usuario):
        if not cache.add(llave, 1, MINUTOS * 60):
            try:
                cache.incr(llave)
            except ValueError:
                cache.set(llave, 1, MINUTOS * 60)


def acierto(request, usuario):
    cache.delete(_llaves(request, usuario)[1])
