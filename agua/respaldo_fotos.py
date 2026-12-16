"""
Respaldo con fotos: un .zip con el Excel del backup y las fotos de la junta
(comprobantes, lecturas, QRs, egresos, ingresos, fotos de socios y el logo).

Solo entran las fotos de los registros de la junta activa: `Modelo.objects`
ya filtra por junta (ver tenant.py), así una junta nunca baja fotos de otra.
Los APK de la app no entran (son del dueño del SaaS y pesan mucho).

Las fotos van en la carpeta `fotos/` del zip con la misma ruta que tienen en
/media/, para poder devolverlas a su lugar si alguna vez hace falta.
"""
import tempfile
import zipfile

from django.apps import apps
from django.core.files.storage import default_storage
from django.db import models

from .models import DeJunta


def rutas_de_fotos(junta):
    """Rutas (dentro de /media/) de todas las fotos de la junta activa, sin repetir."""
    rutas = set()
    if junta is not None and junta.logo:
        rutas.add(junta.logo.name)
    for modelo in apps.get_app_config('agua').get_models():
        if not issubclass(modelo, DeJunta):
            continue
        campos = [c.name for c in modelo._meta.fields if isinstance(c, models.ImageField)]
        for campo in campos:
            rutas.update(modelo.objects.exclude(**{campo: ''}).exclude(**{f'{campo}__isnull': True})
                         .values_list(campo, flat=True))
    return sorted(rutas)


def armar_zip(libro, nombre_excel, junta):
    """
    Devuelve (archivo temporal listo para leer, cuántas fotos entraron, cuántas faltan).
    Las fotos que ya no existen en el servidor (de antes del volumen de Railway)
    se anotan en `fotos/FALTAN.txt` en vez de cortar el respaldo.
    """
    # Se arma en disco y no en memoria: las fotos pueden pesar cientos de MB.
    archivo = tempfile.TemporaryFile()
    incluidas, faltan = 0, []
    with zipfile.ZipFile(archivo, 'w') as zf:
        with zf.open(nombre_excel, 'w') as destino:
            libro.save(destino)
        for ruta in rutas_de_fotos(junta):
            if '..' in ruta or ruta.startswith(('/', '\\')):
                continue  # nunca salir de /media/
            try:
                with default_storage.open(ruta, 'rb') as origen, \
                        zf.open(f'fotos/{ruta}', 'w') as destino:
                    # Las fotos (jpg, png) ya vienen comprimidas: se guardan tal cual, más rápido.
                    while bloque := origen.read(1024 * 1024):
                        destino.write(bloque)
                incluidas += 1
            except (FileNotFoundError, OSError):
                faltan.append(ruta)
        if faltan:
            zf.writestr('fotos/FALTAN.txt',
                        'Estas fotos figuran en el sistema pero ya no estaban en el servidor:\n'
                        + '\n'.join(faltan) + '\n')
    archivo.seek(0)
    return archivo, incluidas, len(faltan)
