"""
Lee del APK su identificador (package), versionCode y versionName, sin
instalar nada: el AndroidManifest.xml dentro del APK viene en el formato
binario de Android (AXML) y aquí se lee lo justo.

Se usa al subir el APK de una junta en /plataforma/: así la versión nunca se
escribe a mano (si se escribiera mal, la app pediría actualizar sin fin).
"""
import struct
import zipfile

# Ids de los atributos de Android (cuando el nombre del atributo viene vacío).
_IDS = {0x0101021B: 'versionCode', 0x0101021C: 'versionName'}


class APKInvalido(Exception):
    pass


def _cadenas(datos, inicio):
    _, cabecera, _, cantidad, _, banderas, comienzo, _ = struct.unpack_from('<HHIIIIII', datos, inicio)
    utf8 = bool(banderas & 0x100)
    offsets = struct.unpack_from(f'<{cantidad}I', datos, inicio + cabecera)
    base = inicio + comienzo
    cadenas = []
    for off in offsets:
        p = base + off
        if utf8:
            # largo en caracteres y luego en bytes (1 o 2 bytes cada uno)
            for _ in range(2):
                largo = datos[p]
                p += 1
                if largo & 0x80:
                    largo = ((largo & 0x7F) << 8) | datos[p]
                    p += 1
            cadenas.append(datos[p:p + largo].decode('utf-8', 'replace'))
        else:
            largo = struct.unpack_from('<H', datos, p)[0]
            p += 2
            if largo & 0x8000:
                largo = ((largo & 0x7FFF) << 16) | struct.unpack_from('<H', datos, p)[0]
                p += 2
            cadenas.append(datos[p:p + largo * 2].decode('utf-16-le', 'replace'))
    return cadenas


def leer_manifest(datos):
    """Devuelve {'package', 'version_code', 'version_name'} del manifest binario."""
    if struct.unpack_from('<H', datos, 0)[0] != 0x0003:
        raise APKInvalido('El manifest no tiene el formato esperado.')
    cadenas, ids = [], []
    p = struct.unpack_from('<H', datos, 2)[0]
    while p + 8 <= len(datos):
        tipo, cabecera, tamano = struct.unpack_from('<HHI', datos, p)
        if tamano < 8:
            break
        if tipo == 0x0001:
            cadenas = _cadenas(datos, p)
        elif tipo == 0x0180:
            ids = list(struct.unpack_from(f'<{(tamano - cabecera) // 4}I', datos, p + cabecera))
        elif tipo == 0x0102:
            _, nombre, ini_atr, tam_atr, cant_atr = struct.unpack_from('<IIHHH', datos, p + 16)
            if cadenas[nombre] != 'manifest':
                p += tamano
                continue
            info = {}
            for i in range(cant_atr):
                q = p + 16 + ini_atr + i * tam_atr
                _, n, crudo, _, _, tipo_dato, dato = struct.unpack_from('<IIIHBBI', datos, q)
                clave = cadenas[n] if n < len(cadenas) else ''
                if not clave and n < len(ids):
                    clave = _IDS.get(ids[n], '')
                if n < len(ids) and ids[n] in _IDS:
                    clave = _IDS[ids[n]]
                if clave == 'package':
                    info['package'] = cadenas[crudo]
                elif clave == 'versionCode':
                    info['version_code'] = dato
                elif clave == 'versionName':
                    info['version_name'] = cadenas[crudo] if crudo != 0xFFFFFFFF else str(dato)
            if 'version_code' not in info or 'package' not in info:
                raise APKInvalido('No se encontró la versión dentro del APK.')
            info.setdefault('version_name', str(info['version_code']))
            return info
        p += tamano
    raise APKInvalido('No se encontró el manifest dentro del APK.')


def leer_apk(archivo):
    """`archivo`: ruta o archivo abierto. Lanza APKInvalido si no es un APK."""
    try:
        with zipfile.ZipFile(archivo) as apk:
            datos = apk.read('AndroidManifest.xml')
    except (zipfile.BadZipFile, KeyError):
        raise APKInvalido('El archivo no es un APK.')
    try:
        return leer_manifest(datos)
    except (struct.error, IndexError, UnicodeDecodeError):
        raise APKInvalido('No se pudo leer la versión del APK.')
