"""
Actualizaciones de la app de cada junta (app_juntas).

- /plataforma/juntas/<id>/app/: el dueño del SaaS sube el APK nuevo de una
  junta y elige si la actualización es obligatoria u opcional. La versión se
  lee del mismo APK (apk_info.py), nunca se escribe a mano.
- /api/app/version/?junta=<slug>: la app pregunta al abrirse (sin sesión)
  cuál es la última versión y cuál es la mínima obligatoria.
- /app/<slug>/descargar/: descarga del último APK. Es el enlace que usa el
  botón "Actualizar" de la app y el que se puede mandar por WhatsApp.

Android no deja instalar sin que la persona toque "Instalar": la app descarga
el APK y abre el instalador; como va firmado con la misma clave, se instala
encima sin perder la sesión.
"""
import hashlib

from django.contrib import messages
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .apk_info import APKInvalido, leer_apk
from .models import Junta, VersionApp
from .views_plataforma import solo_dueno

# Cada APK pesa ~50 MB: en el disco del servidor solo se guardan los últimos.
APKS_GUARDADOS = 3


def _limpiar_apks_viejos(junta):
    for version in junta.versiones_app.exclude(apk='').exclude(apk__isnull=True).order_by('-codigo')[APKS_GUARDADOS:]:
        version.apk.delete(save=False)
        version.apk = None
        version.save(update_fields=['apk'])


@solo_dueno
def junta_app(request, pk):
    junta = get_object_or_404(Junta, pk=pk)
    if request.method == 'POST':
        archivo = request.FILES.get('apk')
        if not archivo:
            messages.error(request, 'Elige el archivo .apk.')
            return redirect('plataforma_junta_app', pk=pk)
        try:
            info = leer_apk(archivo)
        except APKInvalido as e:
            messages.error(request, str(e))
            return redirect('plataforma_junta_app', pk=pk)
        if info['package'] != junta.paquete_app:
            messages.error(request, f'Ese APK es de otra junta ({info["package"]}). El de {junta.nombre} '
                                    f'se arma con: .\\compilar_junta.ps1 -Junta {junta.slug} ...')
            return redirect('plataforma_junta_app', pk=pk)
        ultima, _ = junta.version_app()
        if ultima and info['version_code'] <= ultima.codigo:
            messages.error(request, f'Ese APK es la versión {info["version_name"]} ({info["version_code"]}), y ya está '
                                    f'subida la {ultima.nombre} ({ultima.codigo}). Sube el número de versión en '
                                    f'app_juntas/pubspec.yaml y vuelve a compilar.')
            return redirect('plataforma_junta_app', pk=pk)
        archivo.seek(0)
        huella = hashlib.sha256()
        for parte in archivo.chunks():
            huella.update(parte)
        archivo.seek(0)
        with transaction.atomic():
            version = VersionApp(junta=junta, codigo=info['version_code'], nombre=info['version_name'],
                                 paquete=info['package'], tamano=archivo.size, sha256=huella.hexdigest(),
                                 obligatoria=request.POST.get('obligatoria') == 'on',
                                 notas=request.POST.get('notas', '').strip(), subido_por=request.user)
            version.apk.save(f'{junta.slug}-{info["version_code"]}.apk', archivo, save=False)
            version.save()
        _limpiar_apks_viejos(junta)
        tipo = 'obligatoria' if version.obligatoria else 'opcional'
        messages.success(request, f'Versión {version.nombre} subida ({tipo}). Los socios la verán al abrir la app.')
        return redirect('plataforma_junta_app', pk=pk)

    ultima, minima = junta.version_app()
    return render(request, 'plataforma/junta_app.html', {
        'junta': junta,
        'versiones': junta.versiones_app.select_related('subido_por')[:30],
        'ultima': ultima,
        'minima': minima,
        'enlace': request.build_absolute_uri(reverse('app_descargar', args=[junta.slug])),
    })


@solo_dueno
@require_POST
def junta_app_obligatoria(request, pk, version_pk):
    """Cambia una versión ya subida a obligatoria (o la vuelve opcional)."""
    version = get_object_or_404(VersionApp, pk=version_pk, junta_id=pk)
    version.obligatoria = not version.obligatoria
    version.save(update_fields=['obligatoria'])
    messages.success(request, f'La versión {version.nombre} ahora es {"obligatoria" if version.obligatoria else "opcional"}.')
    return redirect('plataforma_junta_app', pk=pk)


def _json_version(version):
    if version is None:
        return None
    return {
        'codigo': version.codigo,
        'nombre': version.nombre,
        'notas': version.notas,
        'obligatoria': version.obligatoria,
        'tamano_mb': round(version.tamano / 1048576, 1),
        'sha256': version.sha256,
        'url': reverse('app_descargar', args=[version.junta.slug]),
    }


@api_view(['GET'])
@authentication_classes([])  # sin sesión: funciona aunque el token del socio haya vencido
@permission_classes([AllowAny])
def version_app_api(request):
    junta = Junta.objects.filter(slug=request.GET.get('junta', '')).first()
    if junta is None:
        return Response({'ultima': None, 'minima': 0})
    ultima, minima = junta.version_app()
    if ultima is not None and not ultima.apk:
        ultima = None  # sin archivo para descargar no se ofrece
    return Response({'ultima': _json_version(ultima), 'minima': minima if ultima else 0})


def descargar_apk(request, slug):
    junta = get_object_or_404(Junta, slug=slug)
    version = junta.versiones_app.exclude(apk='').exclude(apk__isnull=True).order_by('-codigo').first()
    if version is None:
        raise Http404('Esta junta todavía no tiene su app publicada.')
    respuesta = FileResponse(version.apk.open('rb'), as_attachment=True, filename=f'{junta.slug}.apk',
                             content_type='application/vnd.android.package-archive')
    return respuesta
