"""
Íconos de cada junta, sacados de su logo: pestaña de la PC (favicon), ícono del
celular y la tableta (Android e iPhone) y el manifiesto para instalarla como app.

Se arman al pedirlos (no se guardan archivos) y quedan en caché. El logo se
centra sin deformarlo; lo que sobra queda transparente. El iPhone y el ícono
adaptable de Android pintan de negro lo transparente: en esos dos va fondo blanco.
Una junta sin logo (o con un logo que no se puede abrir) usa una gota genérica.
El script que arma la app Android de cada junta baja de aquí su ícono.
"""
import hashlib
import re
from io import BytesIO

from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from PIL import Image, ImageDraw, ImageOps

from .models import Junta

AZUL = '#1a6fa8'
BLANCO = (255, 255, 255, 255)
MAX_LADO_ORIGEN = 2048

# nombre: (lado, fondo, margen). margen = parte de cada borde que queda libre.
ICONOS = {
    'favicon-16x16.png': (16, None, 0),
    'favicon-32x32.png': (32, None, 0),
    'apple-touch-icon.png': (180, BLANCO, 0.06),
    'icon-192.png': (192, None, 0),
    'icon-512.png': (512, None, 0),
    'icon-maskable-512.png': (512, BLANCO, 0.12),  # zona segura de Android
    # Para la app Android (compilar_junta.ps1): frente del ícono adaptable, va sobre fondo blanco
    # y Android recorta un círculo o un cuadrado redondeado, por eso el margen grande.
    'android-frente-1024.png': (1024, None, 0.19),
    'android-1024.png': (1024, BLANCO, 0.08),
}
TAMANOS_ICO = [16, 32, 48]
# El logo con su forma (sin cuadrado alrededor), para la cabecera de la app Android.
LOGO_APP = 'logo-app.png'
SEGUNDOS = 24 * 3600


def gota_generica(lado=1024):
    """Gota de agua azul sobre transparente (dibujada a 4x y reducida, para bordes suaves)."""
    g = lado * 4
    img = Image.new('RGBA', (g, g), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, r = g / 2, g * 0.31
    cy, punta = g * 0.62, g * 0.06
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=AZUL)
    # Los lados de la punta tocan el círculo justo en su tangente: sin quiebre.
    cos = r / (cy - punta)
    sen = (1 - cos * cos) ** 0.5
    d.polygon([(cx, punta), (cx - r * sen, cy - r * cos), (cx + r * sen, cy - r * cos)], fill=AZUL)
    # Brillo (en otra capa, para que se mezcle con el azul y no lo reemplace)
    brillo = Image.new('RGBA', img.size, (0, 0, 0, 0))
    ImageDraw.Draw(brillo).ellipse([cx - r * 0.62, cy - r * 0.10, cx - r * 0.30, cy + r * 0.50],
                                   fill=(255, 255, 255, 120))
    img.alpha_composite(brillo)
    return img.resize((lado, lado), Image.LANCZOS)


def abrir_logo(junta):
    """Imagen RGBA del logo de la junta, recortada a lo que tiene dibujo; None si no hay o no abre."""
    if junta is None or not junta.logo:
        return None
    try:
        with junta.logo.open('rb') as archivo:
            img = Image.open(archivo)
            img.draft('RGB', (MAX_LADO_ORIGEN, MAX_LADO_ORIGEN))
            img = ImageOps.exif_transpose(img).convert('RGBA')
    except Exception:  # archivo que falta o que no es imagen: se usa la gota
        return None
    img.thumbnail((MAX_LADO_ORIGEN, MAX_LADO_ORIGEN))
    caja = img.getchannel('A').getbbox()
    return img.crop(caja) if caja else None


def hacer_icono(origen, lado, fondo=None, margen=0.0):
    """Cuadrado de `lado` px con el logo centrado y sin deformar (agranda o achica)."""
    lienzo = Image.new('RGBA', (lado, lado), fondo or (0, 0, 0, 0))
    interior = max(1, round(lado * (1 - 2 * margen)))
    escala = interior / max(origen.size)
    ancho, alto = max(1, round(origen.width * escala)), max(1, round(origen.height * escala))
    logo = origen.resize((ancho, alto), Image.LANCZOS)
    lienzo.alpha_composite(logo, ((lado - ancho) // 2, (lado - alto) // 2))
    return lienzo


def version(junta):
    """Cambia cuando cambia el logo: va en los links para que el navegador no use el viejo."""
    nombre = junta.logo.name if junta is not None and junta.logo else 'gota'
    return hashlib.md5(nombre.encode()).hexdigest()[:8]


def _bytes(junta, nombre):
    clave = f'icono:{junta.pk if junta else "-"}:{version(junta)}:{nombre}'
    datos = cache.get(clave)
    if datos is None:
        origen = abrir_logo(junta) or gota_generica()
        buf = BytesIO()
        if nombre == 'favicon.ico':
            hacer_icono(origen, 48).save(buf, 'ICO', sizes=[(t, t) for t in TAMANOS_ICO])
        elif nombre == LOGO_APP:
            logo = origen.copy()
            logo.thumbnail((800, 800))
            logo.save(buf, 'PNG', optimize=True)
        else:
            hacer_icono(origen, *ICONOS[nombre]).save(buf, 'PNG', optimize=True)
        datos = buf.getvalue()
        cache.set(clave, datos, SEGUNDOS)
    return datos


def _junta(slug):
    return get_object_or_404(Junta.objects.all(), slug=slug) if slug else None


def icono(request, nombre, slug=None):
    if nombre not in ICONOS and nombre not in ('favicon.ico', LOGO_APP):
        raise Http404
    tipo = 'image/x-icon' if nombre == 'favicon.ico' else 'image/png'
    respuesta = HttpResponse(_bytes(_junta(slug), nombre), content_type=tipo)
    respuesta['Cache-Control'] = f'public, max-age={SEGUNDOS}'
    return respuesta


def links(junta):
    """Rutas de los íconos de una junta (o los genéricos), con su versión."""
    v = version(junta)
    if junta is not None:
        ruta = lambda n: reverse('pwa_icono_junta', args=[junta.slug, n]) + f'?v={v}'
    else:
        ruta = lambda n: reverse('pwa_icono', args=[n]) + f'?v={v}'
    return {n.split('.')[0].replace('-', '_'): ruta(n) for n in [*ICONOS, 'favicon.ico']} | {
        'manifiesto': (reverse('pwa_manifiesto_junta', args=[junta.slug]) if junta is not None
                       else reverse('pwa_manifiesto')) + f'?v={v}',
    }


PREFIJOS = re.compile(r'^(junta vecinal|junta|comit[eé] de agua( potable)?|otb)\s+', re.IGNORECASE)


def nombre_corto(nombre):
    """El que sale debajo del ícono del celular: 'Junta Vecinal "Paraíso"' -> 'Paraíso' (máx. 15 letras)."""
    corto = PREFIJOS.sub('', nombre.strip()).strip(' "\'«»“”') or nombre
    return corto if len(corto) <= 15 else corto[:14].rstrip() + '…'


def manifiesto(request, slug=None):
    junta = _junta(slug)
    iconos = links(junta)
    nombre = junta.nombre if junta else 'Sistema de Agua Potable'
    inicio = f'/{junta.slug}/' if junta else '/'
    datos = {
        'id': inicio,
        'name': nombre,
        'short_name': nombre_corto(nombre),
        'description': 'Cobros, lecturas y pagos del agua potable.',
        'lang': 'es',
        'start_url': inicio,
        'scope': '/',
        'display': 'standalone',
        'orientation': 'any',
        'background_color': '#ffffff',
        'theme_color': AZUL,
        'icons': [
            {'src': iconos['icon_192'], 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
            {'src': iconos['icon_512'], 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
            {'src': iconos['icon_maskable_512'], 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
        ],
    }
    respuesta = JsonResponse(datos, json_dumps_params={'ensure_ascii': False})
    respuesta['Content-Type'] = 'application/manifest+json'
    respuesta['Cache-Control'] = 'public, max-age=3600'
    return respuesta
