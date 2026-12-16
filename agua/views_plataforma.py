"""
Panel del dueño del SaaS (/plataforma/): juntas, qué funciones tiene cada una,
los datos de su banco y entrar a una junta.

Solo lo ve el superusuario sin junta (Usuario.es_dueno_saas). Aquí no hay
junta activa, así que las consultas a modelos de junta usan `todos` y
filtran a mano.
"""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render

from . import baneco, cifrado, tenant
from .middleware_junta import SESION_JUNTA
from .models import BancoJunta, Junta, QRBanco, Socio, Usuario

ROLES_PANEL = [Usuario.ROL_ADMIN, Usuario.ROL_TESORERO, Usuario.ROL_LECTOR]


def solo_dueno(vista):
    @wraps(vista)
    @login_required
    def envoltura(request, *args, **kwargs):
        if not request.user.es_dueno_saas:
            messages.error(request, 'Esta sección es solo para el administrador del sistema.')
            return redirect('login')
        return vista(request, *args, **kwargs)
    return envoltura


def socios_vigentes(junta):
    """Socios de la junta sin contar los retirados."""
    return Socio.todos.filter(junta=junta).exclude(estado='RETIRADO')


def usuarios_panel(junta):
    """Usuarios activos del panel (sin contar a los socios)."""
    return Usuario.todos.filter(junta=junta, rol__in=ROLES_PANEL, is_active=True)


@solo_dueno
def inicio(request):
    # Al volver al panel se sale de la junta en la que se estaba trabajando.
    request.session.pop(SESION_JUNTA, None)
    juntas = list(Junta.objects.order_by('nombre'))
    for junta in juntas:
        junta.cantidad_socios = socios_vigentes(junta).count()
        junta.cantidad_usuarios = usuarios_panel(junta).count()
        junta.banco_listo = junta.cobro_qr != Junta.COBRO_BANCO or _banco_listo(junta)
    return render(request, 'plataforma/inicio.html', {
        'juntas': juntas,
        'activas': sum(1 for j in juntas if j.activa),
    })


def _banco_listo(junta):
    """¿La junta ya tiene cargados todos los datos de su banco?"""
    conf = BancoJunta.objects.filter(junta=junta).first()
    return bool(conf and conf.configurado)


def _datos_junta(request, junta):
    """Copia los datos del formulario a la junta. Devuelve la lista de errores."""
    errores = []
    junta.nombre = request.POST.get('nombre', '').strip()
    junta.nombre_comite = request.POST.get('nombre_comite', '').strip() or 'Comité de Agua Potable'
    junta.slug = request.POST.get('slug', '').strip().lower()
    junta.direccion = request.POST.get('direccion', '').strip()
    junta.telefono = request.POST.get('telefono', '').strip()
    junta.contacto = request.POST.get('contacto', '').strip()
    junta.app_movil = request.POST.get('app_movil') == 'on'
    junta.ocr_lecturas = request.POST.get('ocr_lecturas') == 'on'
    junta.asistencia = request.POST.get('asistencia') == 'on'
    cobro_qr = request.POST.get('cobro_qr', '')
    if cobro_qr in dict(Junta.COBRO_QR_CHOICES):
        junta.cobro_qr = cobro_qr
    ubicacion = request.POST.get('ubicacion', '')
    if ubicacion in dict(Junta.UBICACION_CHOICES):
        junta.ubicacion = ubicacion
    if not junta.nombre:
        errores.append('Escribe el nombre de la junta.')
    if request.FILES.get('logo'):
        junta.logo = request.FILES['logo']
    if request.POST.get('quitar_logo') and not request.FILES.get('logo'):
        junta.logo = None
    try:
        junta.clean()
    except ValidationError as error:
        errores.extend(sum(error.message_dict.values(), []))
    if junta.slug and Junta.objects.filter(slug=junta.slug).exclude(pk=junta.pk).exists():
        errores.append(f'Ya hay una junta con la dirección "{junta.slug}".')
    return errores


@solo_dueno
def junta_crear(request):
    junta = Junta()
    admin_usuario = admin_nombre = ''
    if request.method == 'POST':
        errores = _datos_junta(request, junta)
        admin_usuario = request.POST.get('admin_usuario', '').strip().lower()
        admin_nombre = request.POST.get('admin_nombre', '').strip()
        admin_clave = request.POST.get('admin_clave', '')
        if not admin_usuario:
            errores.append('Escribe el usuario del administrador de la junta.')
        elif Usuario.todos.filter(username__iexact=admin_usuario).exists():
            errores.append(f'El usuario "{admin_usuario}" ya existe en el sistema; elige otro.')
        if len(admin_clave) < 6:
            errores.append('La contraseña del administrador debe tener al menos 6 caracteres.')

        if errores:
            for error in errores:
                messages.error(request, error)
        else:
            with transaction.atomic():
                junta.save()
                junta.crear_categorias_iniciales()
                with tenant.en_junta(junta):
                    Usuario.objects.create_user(
                        username=admin_usuario, password=admin_clave, first_name=admin_nombre,
                        rol=Usuario.ROL_ADMIN, junta=junta)
            messages.success(
                request,
                f'Junta "{junta.nombre}" creada. Su página de ingreso es /{junta.slug}/ '
                f'y su administrador entra con el usuario "{admin_usuario}".')
            if junta.cobro_qr == Junta.COBRO_BANCO:
                messages.info(request, 'Ahora carga los datos de su banco para que pueda cobrar con QR.')
                return redirect('plataforma_junta_banco', junta.pk)
            return redirect('plataforma')

    return render(request, 'plataforma/junta_form.html', {
        'junta': junta, 'nueva': True, 'cobros_qr': Junta.COBRO_QR_CHOICES, 'ubicaciones': Junta.UBICACION_CHOICES,
        'admin_usuario': admin_usuario, 'admin_nombre': admin_nombre,
    })


@solo_dueno
def junta_editar(request, pk):
    junta = get_object_or_404(Junta, pk=pk)
    if request.method == 'POST':
        errores = _datos_junta(request, junta)
        junta.activa = request.POST.get('activa') == 'on'
        junta.app_legado = request.POST.get('app_legado') == 'on'
        if errores:
            for error in errores:
                messages.error(request, error)
        else:
            junta.save()
            messages.success(request, f'Junta "{junta.nombre}" actualizada.')
            if junta.cobro_qr == Junta.COBRO_BANCO and not _banco_listo(junta):
                messages.warning(request, 'La junta cobra con banco pero faltan los datos del banco.')
                return redirect('plataforma_junta_banco', junta.pk)
            return redirect('plataforma')

    return render(request, 'plataforma/junta_form.html', {
        'junta': junta, 'nueva': False, 'cobros_qr': Junta.COBRO_QR_CHOICES, 'ubicaciones': Junta.UBICACION_CHOICES,
        'banco_listo': _banco_listo(junta),
        'usuarios': Usuario.todos.filter(junta=junta, rol__in=ROLES_PANEL).order_by('rol', 'username'),
        'cantidad_socios': socios_vigentes(junta).count(),
    })


@solo_dueno
def junta_entrar(request, pk):
    """El dueño trabaja dentro de una junta como su administrador (soporte)."""
    junta = get_object_or_404(Junta, pk=pk)
    if request.method != 'POST':
        return redirect('plataforma')
    request.session[SESION_JUNTA] = junta.pk
    messages.info(request, f'Estás dentro de "{junta.nombre}". Para volver usa "Volver a la plataforma".')
    return redirect('dashboard')


@solo_dueno
def junta_salir(request):
    request.session.pop(SESION_JUNTA, None)
    return redirect('plataforma')


SECRETOS_BANCO = [('clave', 'la contraseña'), ('llave', 'la llave de encriptación'), ('cuenta', 'el número de cuenta')]


@solo_dueno
def junta_banco(request, pk):
    """
    Datos del banco de la junta (usuario, contraseña, llave, url y cuenta). Los
    secretos se guardan cifrados y no se vuelven a mostrar: si un campo se
    deja vacío, se conserva el que ya estaba guardado.
    """
    junta = get_object_or_404(Junta, pk=pk)
    conf = BancoJunta.objects.filter(junta=junta).first() or BancoJunta(junta=junta)

    if request.method == 'POST':
        conf.usuario = request.POST.get('usuario', '').strip()
        conf.url = request.POST.get('url', '').strip() or conf.url
        errores = []
        if not conf.url.startswith('https://'):
            errores.append('La dirección de la API debe empezar con https://')
        for campo, _ in SECRETOS_BANCO:
            valor = request.POST.get(campo, '').strip()
            if campo == 'cuenta':
                valor = valor.replace(' ', '').replace('-', '')
                if valor and not valor.isdigit():
                    errores.append('El número de cuenta solo lleva números.')
                    continue
            if valor:
                setattr(conf, f'{campo}_cifrada', cifrado.cifrar(valor))
        if not conf.usuario:
            errores.append('Escribe el usuario que te dio el banco.')
        for campo, nombre in SECRETOS_BANCO:
            if not getattr(conf, f'{campo}_cifrada'):
                errores.append(f'Falta {nombre}.')

        if errores:
            for error in errores:
                messages.error(request, error)
        else:
            # Si cambiaron los datos, el permiso (token) anterior ya no sirve.
            conf.token_cifrado, conf.token_vence = '', None
            conf.save()
            if request.POST.get('probar'):
                try:
                    messages.success(request, baneco.probar(conf))
                except baneco.BancoError as error:
                    BancoJunta.objects.filter(pk=conf.pk).update(ultimo_error=str(error)[:300])
                    messages.error(request, f'El banco no aceptó los datos: {error}')
            else:
                messages.success(request, 'Datos del banco guardados.')
            return redirect('plataforma_junta_banco', junta.pk)

    ultimos = QRBanco.todos.filter(junta=junta).select_related('recibo')[:15]
    return render(request, 'plataforma/junta_banco.html', {
        'junta': junta, 'conf': conf, 'ultimos': ultimos,
        'guardados': {campo: bool(getattr(conf, f'{campo}_cifrada')) for campo, _ in SECRETOS_BANCO},
    })
