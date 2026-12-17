from django.urls import path, include
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from . import views_lector
from . import views
from . import views_web
from . import views_egresos
from . import views_ingresos
from . import views_reporte_general
from agua.qz_views import qz_certificado, qz_firmar
from .token_junta import TokenConJuntaView
from . import iconos, views_app, views_asistencia, views_banco, views_plataforma

# =============================================================
# API — Django REST Framework
# =============================================================
router = DefaultRouter()
router.register(r'usuarios',  views.UsuarioViewSet,   basename='usuario')
router.register(r'socios',    views.SocioViewSet,     basename='socio')
router.register(r'medidores', views.MedidorViewSet,   basename='medidor')
router.register(r'tarifas',   views.TarifaViewSet,    basename='tarifa')
router.register(r'lecturas',  views.LecturaViewSet,   basename='lectura')
router.register(r'recibos',   views.ReciboViewSet,    basename='recibo')
router.register(r'pagos',     views.PagoViewSet,      basename='pago')
router.register(r'mi-cuenta', views.MiCuentaViewSet,  basename='mi-cuenta')

urlpatterns = [

    # API
    path('api/', include(router.urls)),
    path('api/token/',         TokenConJuntaView.as_view(),   name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(),    name='token_refresh'),
    path('api-auth/',          include('rest_framework.urls')),

    # PANEL WEB — Autenticacion
    path('login/',            views_web.login_view,            name='login'),
    path('logout/',           views_web.logout_view,           name='logout'),
    path('cambiar-password/', views_web.cambiar_password_view, name='cambiar_password'),

    # PANEL WEB — Dashboard
    path('', views_web.dashboard_view, name='dashboard'),

    # PANEL WEB — Ayuda
    path('ayuda/', views_web.ayuda_view, name='ayuda'),
    path('ayuda/videos/', views_web.ayuda_videos_view, name='ayuda_videos'),
    path('ayuda/documentos/', views_web.ayuda_documentos_view, name='ayuda_documentos'),

    # PANEL WEB — Socios
    path('socios/', views_web.socios_lista, name='socios_lista'),
    path('socios/crear/', views_web.socio_crear, name='socio_crear'),
    path('socios/<uuid:pk>/', views_web.socio_detalle, name='socio_detalle'),
    path('socios/<uuid:pk>/editar/', views_web.socio_editar, name='socio_editar'),
    path('socios/<uuid:pk>/estado-cuenta/', views_web.socio_estado_cuenta, name='socio_estado_cuenta'),
    path('socios/<uuid:pk>/crear-usuario-movil/', views_web.socio_crear_usuario_movil, name='socio_crear_usuario_movil'),

    # PANEL WEB — Medidores
    path('medidores/',                  views_web.medidores_lista, name='medidores_lista'),
    path('medidores/nuevo/',            views_web.medidor_crear,   name='medidor_crear'),
    path('medidores/<uuid:pk>/editar/', views_web.medidor_editar,  name='medidor_editar'),

    # PANEL WEB — Lecturas
    path('lecturas/',       views_web.lecturas_lista, name='lecturas_lista'),
    path('lecturas/nueva/', views_web.lectura_crear,  name='lectura_crear'),
    path('lecturas/<uuid:pk>/editar/', views_web.lectura_editar, name='lectura_editar'),
    path('lecturas/ocr-detectar/', views_web.lectura_ocr_detectar, name='lectura_ocr_detectar'),
    path('lecturas/medidor-info/<uuid:pk>/', views_web.lectura_medidor_info, name='lectura_medidor_info'),
 

    # PANEL WEB — Cobros
    path('cobros/', views_web.cobros_lista, name='cobros_lista'),
    path('cobros/generar/', views_web.cobro_generar, name='cobro_generar'),
    path('cobros/<uuid:pk>/', views_web.cobro_detalle, name='cobro_detalle'),
    path('cobros/<uuid:pk>/cargos/', views_web.cobro_editar_cargos, name='cobro_editar_cargos'),
    path('cobros/<uuid:pk>/imprimir/', views_web.cobro_imprimir_termico, name='cobro_imprimir_termico'),
 

    # PANEL WEB — Pagos
    path('pagos/',                         views_web.pagos_lista,    name='pagos_lista'),
    path('pagos/revision/',                views_web.pagos_revision, name='pagos_revision'),
    path('pagos/<uuid:pk>/revisar/',       views_web.pago_revisar,   name='pago_revisar'),
    path('cobros/<uuid:cobro_pk>/pagar/',  views_web.pago_registrar, name='pago_registrar'),
    # Cobro con QR del banco (juntas que cobran con banco)
    path('cobros/<uuid:pk>/qr-banco/',         views_banco.cobro_banco,         name='cobro_banco'),
    path('pagos/banco/<int:pk>/estado/',       views_banco.cobro_banco_estado,  name='cobro_banco_estado'),
    path('pagos/banco/',                       views_banco.pagos_banco_lista,   name='pagos_banco'),
    path('pagos/banco/<int:pk>/resuelto/',     views_banco.pago_banco_resuelto, name='pago_banco_resuelto'),

    # PANEL WEB — Control de asistencia (juntas con la función 'asistencia')
    path('asistencia/',                              views_asistencia.eventos_lista,       name='asistencia_eventos'),
    path('asistencia/nuevo/',                        views_asistencia.evento_crear,        name='asistencia_evento_crear'),
    path('asistencia/<int:pk>/',                     views_asistencia.evento_detalle,      name='asistencia_evento'),
    path('asistencia/<int:pk>/editar/',              views_asistencia.evento_editar,       name='asistencia_evento_editar'),
    path('asistencia/<int:pk>/escanear/',            views_asistencia.evento_escanear,     name='asistencia_escanear'),
    path('asistencia/<int:pk>/marcar/',              views_asistencia.evento_marcar,       name='asistencia_marcar'),
    path('asistencia/<int:pk>/buscar/',              views_asistencia.evento_buscar_socio, name='asistencia_buscar'),
    path('asistencia/<int:pk>/justificar/',          views_asistencia.evento_justificar,   name='asistencia_justificar'),
    path('asistencia/<int:pk>/quitar/<int:asistencia_pk>/', views_asistencia.evento_quitar, name='asistencia_quitar'),
    path('asistencia/<int:pk>/cerrar/',              views_asistencia.evento_cerrar,       name='asistencia_cerrar'),
    path('asistencia/multas/',                       views_asistencia.multas_lista,        name='asistencia_multas'),
    path('asistencia/multas/<int:pk>/cobrar/',       views_asistencia.multa_cobrar,        name='asistencia_multa_cobrar'),
    path('asistencia/multas/<int:pk>/anular/',       views_asistencia.multa_anular,        name='asistencia_multa_anular'),
    path('asistencia/multas/<int:pk>/aparte/',       views_asistencia.multa_aparte,        name='asistencia_multa_aparte'),
    path('asistencia/fotos/',                        views_asistencia.socios_fotos,        name='asistencia_fotos'),
    path('asistencia/fotos/<uuid:pk>/subir/',        views_asistencia.socio_foto_subir,    name='asistencia_foto_subir'),
    path('asistencia/fotos/<uuid:pk>/revisar/',      views_asistencia.socio_foto_revisar,  name='asistencia_foto_revisar'),
    path('asistencia/fotos/<uuid:pk>/nuevo-qr/',     views_asistencia.socio_nuevo_qr,      name='asistencia_nuevo_qr'),
    path('asistencia/carnets/',                      views_asistencia.carnets_imprimir,    name='asistencia_carnets'),
    path('asistencia/ajustes/',                      views_asistencia.ajustes,             name='asistencia_ajustes'),


    # PANEL WEB — Tarifas
    # Tarifas
    path('tarifas/', views_web.tarifas_lista, name='tarifas_lista'),
    path('tarifas/crear/', views_web.tarifa_crear, name='tarifa_crear'),
    path('tarifas/<int:pk>/editar/', views_web.tarifa_editar, name='tarifa_editar'),

    # PANEL WEB — Configuración
    path('configuracion/bitacora/', views_web.bitacora_lista, name='bitacora_lista'),

    # PANEL WEB — Usuarios
    path('usuarios/',                         views_web.usuarios_lista,          name='usuarios_lista'),
    path('usuarios/nuevo/',                   views_web.usuario_crear,           name='usuario_crear'),
    path('usuarios/<int:pk>/reset-password/', views_web.usuario_reset_password,  name='usuario_reset_password'),

    # PANEL WEB — Reportes

    # REPORTES
    # =============================================================
    path('reportes/', views_web.reportes_view, name='reportes'),
    path('reportes/deudas/', views_web.reporte_deudas, name='reporte_deudas'),
    path('reportes/recaudacion/', views_web.reporte_recaudacion, name='reporte_recaudacion'),
    path('reportes/mensual/', views_web.reporte_mensual, name='reporte_mensual'),
    path('reportes/anual/', views_web.reporte_anual, name='reporte_anual'),
    path('reportes/multas/', views_web.reporte_multas, name='reporte_multas'),
    path('reportes/afiliaciones/', views_web.reporte_afiliaciones, name='reporte_afiliaciones'),
    path('reportes/general/', views_reporte_general.reporte_general, name='reporte_general'),
    path('reportes/balance/', views_egresos.reporte_balance, name='reporte_balance'),
    path('reportes/balance/excel/', views_egresos.reporte_balance_excel, name='reporte_balance_excel'),

    # PANEL WEB — Egresos (gastos del comité)
    path('egresos/', views_egresos.egresos_lista, name='egresos_lista'),
    path('egresos/nuevo/', views_egresos.egreso_crear, name='egreso_crear'),
    path('egresos/excel/', views_egresos.egresos_excel, name='egresos_excel'),
    path('egresos/categorias/', views_egresos.categorias_egreso, name='categorias_egreso'),
    path('egresos/<int:pk>/editar/', views_egresos.egreso_editar, name='egreso_editar'),
    path('egresos/<int:pk>/anular/', views_egresos.egreso_anular, name='egreso_anular'),

    # Ingresos extra (venta de materiales, donaciones, alquileres...)
    path('ingresos-extra/', views_ingresos.ingresos_extra_lista, name='ingresos_extra_lista'),
    path('ingresos-extra/nuevo/', views_ingresos.ingreso_extra_crear, name='ingreso_extra_crear'),
    path('ingresos-extra/excel/', views_ingresos.ingresos_extra_excel, name='ingresos_extra_excel'),
    path('ingresos-extra/categorias/', views_ingresos.categorias_ingreso, name='categorias_ingreso'),
    path('ingresos-extra/<int:pk>/editar/', views_ingresos.ingreso_extra_editar, name='ingreso_extra_editar'),
    path('ingresos-extra/<int:pk>/anular/', views_ingresos.ingreso_extra_anular, name='ingreso_extra_anular'),
    path('ingresos-extra/<int:pk>/imprimir/', views_ingresos.ingreso_extra_imprimir, name='ingreso_extra_imprimir'),
    # ajax
    path('ajax/medidor/<uuid:pk>/datos/', views_web.ajax_datos_medidor, name='ajax_datos_medidor'),
    
        # APP LECTOR — web responsiva para el lector de medidores
    path('lector/',                              views_lector.lector_inicio,    name='lector_inicio'),
    path('lector/registrar/',                    views_lector.lector_registrar, name='lector_registrar_scan'),
    path('lector/<uuid:medidor_pk>/registrar/',  views_lector.lector_registrar, name='lector_registrar'),
    path('lector/<uuid:medidor_pk>/historial/',  views_lector.lector_historial, name='lector_historial'),
    path('lector/ocr/',                          views_lector.lector_ocr,       name='lector_ocr'),



    # QRs Genéricos
    path('qrs/', views_web.qrs_lista, name='qrs_lista'),
    path('qrs/crear/', views_web.qr_crear, name='qr_crear'),
    path('qrs/editar/<int:pk>/', views_web.qr_editar, name='qr_editar'),
    path('qrs/eliminar/<int:pk>/', views_web.qr_eliminar, name='qr_eliminar'),

 
# =============================================================
# AGREGA ESTAS 2 RUTAS EN TU urls.py
# =============================================================
 
    path('backup/', views_web.backup_vista, name='backup_vista'),
    path('backup/excel/', views_web.backup_excel, name='backup_excel'),
    path('backup/plantilla/', views_web.descargar_plantilla_excel, name='descargar_plantilla_excel'),
    path('backup/importar/', views_web.importar_excel, name='importar_excel'),



    path('qz/certificado/', qz_certificado, name='qz_certificado'),
    path('qz/firmar/', qz_firmar, name='qz_firmar'),

    # SAAS — panel del dueño del sistema
    path('plataforma/',                          views_plataforma.inicio,        name='plataforma'),
    path('plataforma/juntas/nueva/',             views_plataforma.junta_crear,   name='plataforma_junta_crear'),
    path('plataforma/juntas/<int:pk>/',          views_plataforma.junta_editar,  name='plataforma_junta_editar'),
    path('plataforma/juntas/<int:pk>/entrar/',   views_plataforma.junta_entrar,  name='plataforma_junta_entrar'),
    path('plataforma/salir-de-junta/',           views_plataforma.junta_salir,   name='plataforma_junta_salir'),
    path('plataforma/juntas/<int:pk>/banco/',    views_plataforma.junta_banco,   name='plataforma_junta_banco'),
    path('plataforma/juntas/<int:pk>/app/',      views_app.junta_app,            name='plataforma_junta_app'),
    path('plataforma/juntas/<int:pk>/app/<int:version_pk>/obligatoria/', views_app.junta_app_obligatoria,
         name='plataforma_junta_app_obligatoria'),

    # Descarga del APK de cada junta (botón "Actualizar" de la app y enlace para WhatsApp)
    path('app/<slug:slug>/descargar/',           views_app.descargar_apk,        name='app_descargar'),

    # Íconos (PC, celular, tableta) y manifiesto de cada junta, sacados de su logo
    path('pwa/manifest.json',                    iconos.manifiesto,              name='pwa_manifiesto'),
    path('pwa/<slug:slug>/manifest.json',        iconos.manifiesto,              name='pwa_manifiesto_junta'),
    path('pwa/<slug:slug>/<str:nombre>',         iconos.icono,                   name='pwa_icono_junta'),
    path('pwa/<str:nombre>',                     iconos.icono,                   name='pwa_icono'),

    # Página de ingreso de cada junta (ej. /paraiso/). Va AL FINAL para que
    # nunca tape otra pantalla del sistema con un solo tramo (ej. /socios/).
    path('<slug:slug>/', views_web.login_view, name='login_junta'),
]