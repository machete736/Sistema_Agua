# Sistema Agua — Comité Agua Paraíso (Django)

Backend del comité de agua: panel web para administrador, tesorero y lector, más la API que usa la app móvil de los socios (`../app_socio_agua/`, repo `machete736/App-Socios-Paraiso`). Responder siempre en español.

Producción: Railway, `https://web-production-a3912.up.railway.app` (`Procfile`: gunicorn + whitenoise, PostgreSQL por `DATABASE_URL`).

## Comandos

```powershell
venv\Scripts\python manage.py runserver
venv\Scripts\python manage.py test agua
venv\Scripts\python manage.py makemigrations agua
venv\Scripts\python manage.py migrate
venv\Scripts\python manage.py crear_datos_prueba      # y eliminar_datos_prueba
venv\Scripts\python manage.py aplicar_recargos
railway logs                                          # logs de producción
```

Configuración por `.env` con `python-decouple`. Nunca leer, mostrar ni subir `.env`.

## Estructura

Una sola app, `agua/`; el proyecto es `config/`.

- `models.py` (910 líneas) — `Usuario` (con rol: admin, tesorero, lector, socio), `Socio`, `Medidor`, `Afiliacion`, `Tarifa`, `Lectura`, `Cobro`, `Pago`, `TransaccionQRBNB`, `QRGenerico`, `Bitacora`. `AUTH_USER_MODEL = 'agua.Usuario'`.
- `views_web.py` (2801 líneas) — todo el panel web con plantillas de `templates/`. Buscar la vista con Grep y leer solo ese rango.
- `views_lector.py` — pantallas del lector (registro de lecturas, lectura de medidor con Google Vision).
- `views_api.py` + `urls_api.py` — API móvil del socio, montada en `/api/` desde `config/urls.py`. JWT con simplejwt.
- `views.py` — ViewSets de DRF registrados en un router dentro de `agua/urls.py`, también bajo `/api/`.
- `serializers.py`, `permissions.py`, `middleware_bitacora.py` (registra acciones en `Bitacora`), `qz_views.py` (firma para impresión térmica con QZ Tray), `services/bnb_qr_service.py`.

## SaaS (varias juntas) — rama `saas`

- Cada junta vecinal es un cliente (`Junta`). Paraíso es la junta `paraiso` (migración `0013` le asignó todos los datos que ya existían). No hay planes ni límites (se quitaron en `0017`): el dueño activa por junta `app_movil`, `ocr_lecturas` y el modo `cobro_qr` (`ninguno`, `manual` o `banco`).
- `tenant.py`: la junta activa vive en un contextvar. `JuntaMiddleware` la activa con el usuario de la sesión; en la API, `autenticacion.JWTConJunta` la activa al leer el JWT.
- Los modelos de una junta heredan de `DeJunta`: `objects` filtra solo por la junta activa, `todos` no filtra (plataforma y comandos). Al crear, `junta` sale de la junta activa o del "padre" (`JUNTA_DESDE`).
- **Fuera de una petición (comandos, shell) no hay filtro**: filtrar a mano por `junta_id` (ej. `Tarifa.vigente(junta_id)`).
- **Nunca armar `Modelo.objects...` a nivel de clase o de módulo** (ej. `queryset = ...` en un ViewSet): se arma sin junta. Los ViewSets usan `PorJuntaMixin`; en serializers pasar el Manager (`queryset=Socio.objects`).
- Únicos por junta: CI y código del socio, número de medidor, número de recibo, categorías, monto del QR, CI del usuario. El **nombre de usuario es único en todo el sistema** (validar con `Usuario.todos`).
- Usuario del socio en la app: `<junta>.<CI>` en las juntas nuevas; el CI solo en Paraíso (`app_legado`, su app instalada no envía la junta). `POST /api/token/` acepta `junta`.
- Dueño del SaaS: superusuario sin junta → `/plataforma/` (juntas, sus funciones, datos del banco, entrar a una junta como admin). El admin de Django es solo para él.
- Funciones de la junta (`FUNCIONES_JUNTA`): se exigen con `@requiere('ocr_lecturas')`, `@requiere('qr_manual')`, `@requiere('qr_banco')`.
- **Cobro con banco** (`cobro_qr='banco'`): `pagos_banco.py` (lógica), `baneco.py` (conector del Banco Económico, copiado del hotel), `views_banco.py` (pantallas del tesorero), endpoints `mi-cuenta/<id>/qr-banco/`, `estado-qr-banco/`, `foto-comprobante-banco/` y `mi-cuenta/revisar-pagos-banco/`. Credenciales por junta en `BancoJunta` (cifradas con `cifrado.py`; las carga el dueño en `/plataforma/juntas/<id>/banco/`). QR por recibo, monto = saldo con recargos y reconexión, vale hasta medianoche, nunca se anula; si el banco cobra un recibo ya pagado queda `duplicado`. Comando `revisar_pagos_banco` para cron.
- **Control de asistencia** (`asistencia`, `views_asistencia.py`, plantillas en `templates/asistencia/`): eventos (reunión o trabajo comunal) con tolerancia y multas propias; se escanea el QR del carnet del socio (`Socio.codigo_asistencia`, código al azar, se cambia si pierde el carnet) al entrar y salir desde el navegador del celular (`static/asistencia/jsQR.js`; la cámara necesita https). Al cerrar, los que no vinieron quedan con falta y se crean `MultaAsistencia`: van al próximo recibo (`Cobro.multas_asistencia`, se cargan en `generar_cobro_automatico`) o aparte (al cobrarse quedan como ingreso extra "Multas de asistencia"). Foto del socio: la del tesorero vale directo; la de la app queda en `foto_pendiente` hasta que se apruebe. Carnets de 15 x 8 cm (`static/asistencia/qrcode.js`). API de la app en `views_api_asistencia.py` (`/api/socio/asistencia/...`: carnet, foto, historial, multas); las multas aparte se pagan con `QRBancoMulta` (`pagos_banco.qr_para_multa`, misma revisión que los recibos). Pruebas en `tests_asistencia.py`.
- **Actualizaciones de la app de cada junta** (`views_app.py`, `apk_info.py`, modelo `VersionApp`): el dueño sube el APK en `/plataforma/juntas/<id>/app/` (versión y paquete se leen del APK; rechaza otra junta o versión repetida; guarda los 3 últimos APK y su SHA-256), puede marcarla obligatoria. La app pregunta en `GET /api/app/version/?junta=<slug>` (sin sesión) y descarga de `/app/<slug>/descargar/` (público, también sirve como enlace para WhatsApp). Pruebas en `tests_app.py`.
- **Calle o manzano** (`Junta.ubicacion`): elige si las casas van por "Manzano/Parcela" o "Calle/Nº casa"; solo cambia el nombre en pantalla (en la base siguen `Medidor.manzano` y `Medidor.parcela`; en plantillas usar `junta.txt_zona` / `junta.txt_lote`). Si cambia el número de un medidor, el anterior queda en `CambioMedidor` (lo pone `Medidor.save`). Pruebas en `tests_ubicacion.py`. (Se probó un mapa 3D de casas y se quitó: gastaba muchos datos y ubicar casas a mano no era práctico.)
- La app de Paraíso (`app_socio_agua`) no cambia; las juntas nuevas usarán otra app (`app_juntas`).
- **API para la plataforma central del dueño** (`views_central.py`, rutas `/central-api/` en `config/urls.py`, antes
  de `agua.urls` por la ruta `/<slug>/`): `GET estado/` (juntas), `POST clientes/<slug>/suspender/` y `.../activar/`
  (cambian `Junta.activa` y lo anotan en la bitácora de la junta) y `POST clientes/<slug>/funciones/`
  (`app_movil`, `ocr_lecturas`, `asistencia` y `cobro_qr`; si un valor no vale no cambia ninguno). Sin planes: `plan` va en null. Protegida con `Authorization: Bearer
  <CENTRAL_API_CLAVE>`; sin esa variable (o con menos de 32 caracteres) la API da 404. No cambiar el contrato: lo
  usan igual todos los sistemas. Pruebas en `tests_central.py`.
- Pruebas: heredar de `TestJunta` (`tests.py`); las del SaaS están en `tests_saas.py` y las del banco (con banco simulado) en `tests_banco.py`.

## Cuidado con

- **Dos grupos de rutas comparten el prefijo `/api/`**: el router de `agua/urls.py` (se incluye primero) y `agua/urls_api.py`. Al agregar una ruta, revisar que no choque con la otra.
- **Un cambio en `serializers.py` o `views_api.py` puede romper la app móvil ya instalada** en los celulares de los socios, que no se actualiza sola. No renombrar ni quitar campos de la API; agregar campos nuevos sí se puede.
- Todo cambio en `models.py` lleva su migración, y la migración tiene que poder aplicarse sobre los datos reales de producción (campos nuevos con `default` o `null=True`).
- **En producción `DEBUG` muestra la página amarilla de error**, pero un error de plantilla sigue tumbando la pantalla. En las plantillas, nunca usar `|default:objeto.campo` si `objeto` puede estar vacío (por ejemplo `registrado_por`, `creado_por`): Django falla con `VariableDoesNotExist`. Usar `{% if objeto %}...{% else %}—{% endif %}`.
- Las fotos de `media/` (QRs, comprobantes, respaldos de egresos) se guardan en el disco de Railway, que se borra en cada despliegue si no hay un volumen montado.
- `STATICFILES_STORAGE` en `settings.py` no tiene efecto en Django 5.2 (se reemplazó por `STORAGES`).
- Las vistas de egresos y del balance están en `views_egresos.py`, y el reporte general (gráficas e interpretación automática) en `views_reporte_general.py`, no en `views_web.py`.
- Al agregar un modelo nuevo, sumarlo también al backup (`backup_excel` en `views_web.py`: su hoja y la hoja Resumen).
  El backup puede bajar además las fotos (casilla "Incluir las fotos" → `.zip` con el Excel y `fotos/`): `respaldo_fotos.py`
  toma todos los `ImageField` de los modelos `DeJunta` (solo de la junta activa) y el logo; un modelo nuevo con foto entra solo.
- Los reportes se imprimen con `window.print()`: la impresora se elige en el diálogo del navegador, la página no puede elegirla.
- Zona horaria `America/La_Paz`, idioma `es-bo`.

## Estilo

Nombres y comentarios en español, explicando el porqué en lenguaje sencillo.

## Para trabajar gastando poco

- No leer ni buscar en `venv/`, `staticfiles/`, `media/`, `__pycache__/`.
- Las migraciones solo se leen si el problema es de migraciones.
- Los archivos están en UTF-8: leerlos con la herramienta Read, no con `Get-Content`.
