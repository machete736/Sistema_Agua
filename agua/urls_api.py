from django.urls import path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from . import views_api, views_api_asistencia, views_app
from .token_junta import TokenConJuntaView


urlpatterns = [
    # Login con JWT
    path('token/', TokenConJuntaView.as_view(), name='api_token_obtain_pair'),
    path('token/refresh/', TokenRefreshView.as_view(), name='api_token_refresh'),

    # API móvil del socio
    path('socio/perfil/', views_api.SocioPerfilAPIView.as_view(), name='api_socio_perfil'),
    path('socio/medidores/', views_api.SocioMedidoresAPIView.as_view(), name='api_socio_medidores'),
    path('socio/recibos/', views_api.SocioRecibosAPIView.as_view(), name='api_socio_recibos'),
    path('socio/recibos/<uuid:pk>/', views_api.SocioReciboDetalleAPIView.as_view(), name='api_socio_recibo_detalle'),
    path('socio/pagos/', views_api.SocioPagosAPIView.as_view(), name='api_socio_pagos'),
    path('socio/consumo/', views_api.SocioConsumoAPIView.as_view(), name='api_socio_consumo'),
    path('socio/estado-cuenta/', views_api.SocioEstadoCuentaAPIView.as_view(), name='api_socio_estado_cuenta'),

    # Versión de la app de cada junta (aviso de actualización; sin sesión)
    path('app/version/', views_app.version_app_api, name='api_app_version'),

    # Control de asistencia (solo la app de las juntas nuevas)
    path('socio/asistencia/', views_api_asistencia.AsistenciaSocioAPIView.as_view(), name='api_socio_asistencia'),
    path('socio/asistencia/foto/', views_api_asistencia.AsistenciaFotoAPIView.as_view(), name='api_socio_asistencia_foto'),
    path('socio/asistencia/revisar-pagos/', views_api_asistencia.AsistenciaRevisarPagosAPIView.as_view(),
         name='api_socio_asistencia_revisar_pagos'),
    path('socio/asistencia/multas/<int:pk>/qr-banco/', views_api_asistencia.MultaQRBancoAPIView.as_view(),
         name='api_socio_multa_qr_banco'),
    path('socio/asistencia/multas/<int:pk>/estado-qr-banco/', views_api_asistencia.MultaEstadoQRBancoAPIView.as_view(),
         name='api_socio_multa_estado_qr_banco'),

    # QR BNB preparado para integración nivel 3
    path(
        'socio/recibos/<uuid:pk>/generar-qr-bnb/',
        views_api.SocioGenerarQRBNBAPIView.as_view(),
        name='api_socio_generar_qr_bnb'
    ),

    path(
        'socio/qr-bnb/<uuid:pk>/',
        views_api.SocioConsultarQRBNBAPIView.as_view(),
        name='api_socio_consultar_qr_bnb'
    ),

    path(
        'socio/mis-qr-bnb/',
        views_api.SocioMisQRBNBAPIView.as_view(),
        name='api_socio_mis_qr_bnb'
    ),
]