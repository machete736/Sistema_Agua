from django.contrib import admin
from django.urls import path, include, re_path

from agua import views_central, views_web

urlpatterns = [
    # Panel admin de Django
    path('django-admin/', admin.site.urls),

    # API privada de la plataforma central (antes de agua.urls: ahí la
    # ruta /<slug>/ de ingreso de cada junta atraparía todo lo demás).
    path('central-api/estado/', views_central.estado, name='central_estado'),
    path('central-api/entrar/', views_central.entrar, name='central_entrar'),
    path('central-api/clientes/<slug:slug>/suspender/', views_central.suspender, name='central_suspender'),
    path('central-api/clientes/<slug:slug>/activar/', views_central.activar, name='central_activar'),
    path('central-api/clientes/<slug:slug>/funciones/', views_central.funciones, name='central_funciones'),
    path('central-api/clientes/<slug:slug>/clave/', views_central.nueva_clave, name='central_nueva_clave'),

    # Rutas de la app agua (Panel web + API)
    path('', include('agua.urls')),

    # API móvil
    path('api/', include('agua.urls_api')),
]

# Servir archivos media (fotos de medidores, QRs y comprobantes) en desarrollo
# y producción. Se usa una vista propia para que, si una foto ya no existe,
# se muestre un aviso claro en vez de "Page not found (404)".
urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', views_web.servir_media),
]
