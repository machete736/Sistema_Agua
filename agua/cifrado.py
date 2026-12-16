"""
Cifrado de los datos secretos que se guardan en la base (contraseña, llave y
cuenta del banco de cada junta). Igual que en el sistema del hotel.

La clave sale de CIFRADO_CLAVE (variable de entorno, si existe) o, si no, de
SECRET_KEY. Ojo: si se cambia esa clave, los datos guardados ya no se pueden
leer y hay que volver a escribir los datos del banco en la plataforma.
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    clave = getattr(settings, 'CIFRADO_CLAVE', '') or settings.SECRET_KEY
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(clave.encode()).digest()))


def cifrar(texto):
    return _fernet().encrypt(texto.encode()).decode() if texto else ''


def descifrar(texto):
    if not texto:
        return ''
    try:
        return _fernet().decrypt(texto.encode()).decode()
    except InvalidToken:
        return ''
