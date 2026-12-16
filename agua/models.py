import secrets
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone
from django.contrib.auth.models import AbstractUser, UserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Count, Max, Sum
from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver
from django.core.validators import MinValueValidator
from django.urls import Resolver404, resolve
from django.utils.text import slugify

from . import cifrado, tenant
from .middleware_bitacora import get_usuario_actual, get_ip_actual


# =============================================================
# SAAS — JUNTAS (cada junta vecinal es un cliente)
# =============================================================

# Funciones que el dueño del SaaS activa o apaga en cada junta (las vistas
# las exigen con el decorador @requiere). Los nombres 'qr_manual' y
# 'qr_banco' salen del modo de cobro (Junta.cobro_qr).
FUNCIONES_JUNTA = {
    'app_movil': 'App móvil para los socios',
    'ocr_lecturas': 'Lectura inteligente del medidor con la cámara (OCR)',
    'qr_manual': 'Cobro con QR propio y comprobante revisado por el tesorero',
    'qr_banco': 'Cobro con QR del banco (se confirma solo)',
    'asistencia': 'Control de asistencia (reuniones y trabajos comunales)',
}


CATEGORIAS_EGRESO_INICIALES = [
    'Pago a trabajadores', 'Limpieza', 'Compra de repuestos', 'Mantenimiento y reparaciones',
    'Energía eléctrica', 'Material de escritorio', 'Otros',
]
CATEGORIAS_INGRESO_INICIALES = ['Venta de materiales', 'Donación', 'Alquiler', 'Otros ingresos']


class Junta(models.Model):
    """Un cliente del SaaS: una junta vecinal con su comité de agua."""

    nombre = models.CharField(max_length=100, help_text='Ej.: Junta Vecinal "Paraíso"')
    nombre_comite = models.CharField('Nombre del comité', max_length=100,
                                     default='Comité de Agua Potable')
    slug = models.SlugField('Dirección', max_length=50, unique=True,
                            help_text='Su página de ingreso es /<dirección>/ (ej. paraiso).')
    # Qué puede usar la junta (lo decide el dueño del SaaS).
    COBRO_NINGUNO, COBRO_MANUAL, COBRO_BANCO = 'ninguno', 'manual', 'banco'
    COBRO_QR_CHOICES = [
        (COBRO_NINGUNO, 'Sin cobro por QR (solo efectivo en oficina)'),
        (COBRO_MANUAL, 'QR propio + comprobante que revisa el tesorero'),
        (COBRO_BANCO, 'QR del Banco Económico (se confirma solo)'),
    ]
    app_movil = models.BooleanField(FUNCIONES_JUNTA['app_movil'], default=True)
    ocr_lecturas = models.BooleanField(FUNCIONES_JUNTA['ocr_lecturas'], default=False)
    cobro_qr = models.CharField('Cobro por QR', max_length=10, choices=COBRO_QR_CHOICES, default=COBRO_MANUAL,
                                help_text='El efectivo en oficina se puede cobrar siempre.')
    asistencia = models.BooleanField(FUNCIONES_JUNTA['asistencia'], default=False)
    # Ajustes de asistencia: los pone el administrador de la junta. Al crear
    # un evento se copian y ahí se pueden cambiar (según la gravedad).
    MULTAS_EN_RECIBO, MULTAS_APARTE = 'recibo', 'aparte'
    MULTAS_EN_CHOICES = [
        (MULTAS_EN_RECIBO, 'Se suman al próximo recibo de agua'),
        (MULTAS_APARTE, 'Se cobran aparte'),
    ]
    asis_multas_en = models.CharField('Las multas de asistencia', max_length=10,
                                      choices=MULTAS_EN_CHOICES, default=MULTAS_EN_RECIBO)
    asis_tolerancia = models.PositiveSmallIntegerField('Tolerancia (minutos)', default=15)
    asis_multa_falta = models.DecimalField('Multa por falta (sugerida)', max_digits=10,
                                           decimal_places=2, default=Decimal('0.00'))
    asis_multa_atraso = models.DecimalField('Multa por atraso (sugerida)', max_digits=10,
                                            decimal_places=2, default=Decimal('0.00'))
    # Cómo se ubican las casas. En la base siguen siendo los campos
    # Medidor.manzano y Medidor.parcela; solo cambia el nombre en pantalla.
    UBICACION_MANZANO, UBICACION_CALLE = 'manzano', 'calle'
    UBICACION_CHOICES = [
        (UBICACION_MANZANO, 'Manzano y parcela'),
        (UBICACION_CALLE, 'Calle y número de casa'),
    ]
    ubicacion = models.CharField('Las casas se ubican por', max_length=10,
                                 choices=UBICACION_CHOICES, default=UBICACION_MANZANO)
    activa = models.BooleanField(default=True,
                                 help_text='Si se desactiva (por falta de pago), nadie de la junta puede entrar.')
    logo = models.ImageField(upload_to='juntas/logos/', null=True, blank=True)
    direccion = models.CharField('Dirección física', max_length=150, blank=True)
    telefono = models.CharField('Teléfono', max_length=30, blank=True)
    contacto = models.CharField('Contacto (nombre / teléfono)', max_length=120, blank=True,
                                help_text='Persona con quien se habla del servicio. Solo lo ve el dueño del SaaS.')
    # La app de Paraíso que ya está instalada no manda la junta al iniciar
    # sesión, y sus socios entran con su CI tal cual. Las juntas nuevas usan
    # usuarios "<dirección>.<CI>" para que el mismo CI pueda existir en dos juntas.
    app_legado = models.BooleanField(
        'Socios entran con el CI solo (app antigua)', default=False,
        help_text='Solo para Paraíso: su app instalada no envía la junta.')
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'juntas'
        ordering = ['nombre']

    def __str__(self):
        return self.nombre

    @property
    def encabezado(self):
        """Ej.: 'Comité de Agua Potable Junta Vecinal "Paraíso"' (reportes y Excel)."""
        return f'{self.nombre_comite} {self.nombre}'.strip()

    def tiene(self, funcion):
        """¿La junta tiene activada esta función? (ver FUNCIONES_JUNTA)."""
        if funcion == 'qr_manual':
            return self.cobro_qr == self.COBRO_MANUAL
        if funcion == 'qr_banco':
            return self.cobro_qr == self.COBRO_BANCO
        return bool(getattr(self, funcion, False))

    def funciones(self):
        """[(activa, nombre)] para el panel del dueño del SaaS."""
        return [(self.tiene(campo), nombre) for campo, nombre in FUNCIONES_JUNTA.items()]

    def crear_categorias_iniciales(self):
        """Categorías de egreso e ingreso con las que empieza toda junta nueva."""
        for nombre in CATEGORIAS_EGRESO_INICIALES:
            CategoriaEgreso.todos.get_or_create(junta=self, nombre=nombre)
        for nombre in CATEGORIAS_INGRESO_INICIALES:
            CategoriaIngreso.todos.get_or_create(junta=self, nombre=nombre)

    # Nombres en pantalla de Medidor.manzano y Medidor.parcela.
    @property
    def por_calle(self):
        return self.ubicacion == self.UBICACION_CALLE

    @property
    def txt_zona(self):
        return 'Calle' if self.por_calle else 'Manzano'

    @property
    def txt_lote(self):
        return 'Nº casa' if self.por_calle else 'Parcela'

    @property
    def txt_zona_corta(self):
        return 'C.' if self.por_calle else 'Mzno.'

    @property
    def txt_lote_corta(self):
        return 'Nº' if self.por_calle else 'Parc.'

    @property
    def paquete_app(self):
        """Identificador Android de la app de esta junta (ver app_juntas/compilar_junta.ps1)."""
        return 'com.example.agua_juntas.' + self.slug.replace('-', '_')

    def version_app(self):
        """(última versión subida, código de la versión mínima obligatoria) de la app de la junta."""
        ultima = self.versiones_app.order_by('-codigo').first()
        minima = self.versiones_app.filter(obligatoria=True).aggregate(m=Max('codigo'))['m'] or 0
        return ultima, minima

    def usuario_socio(self, ci):
        """Nombre de usuario de la app para el socio con este CI."""
        ci = (ci or '').strip()
        return ci if self.app_legado else f'{self.slug}.{ci}'

    def clean(self):
        self.slug = slugify(self.slug or self.nombre)
        if not self.slug:
            raise ValidationError({'slug': 'Escribe una dirección (solo letras, números y guiones).'})
        # La dirección no puede tapar una pantalla del sistema (ej. /socios/).
        try:
            vista = resolve(f'/{self.slug}/')
            if vista.url_name != 'login_junta':
                raise ValidationError({'slug': 'Esa dirección la usa el sistema; elige otra.'})
        except Resolver404:
            pass


class DeJunta(models.Model):
    """
    Base de los modelos que pertenecen a una junta: les agrega el campo
    `junta` y el manager que filtra por la junta activa (ver tenant.py).

    `JUNTA_DESDE` nombra el campo "padre" del que se copia la junta cuando
    no hay una junta activa (ej.: un cobro creado por la señal de la lectura).
    """
    junta = models.ForeignKey(Junta, on_delete=models.PROTECT, related_name='+', editable=False)

    objects = tenant.PorJunta()
    todos = models.Manager()  # sin filtro: para el panel del dueño del SaaS y los comandos

    JUNTA_DESDE = ()

    class Meta:
        abstract = True

    def asignar_junta(self):
        if self.junta_id:
            return
        for campo in self.JUNTA_DESDE:
            padre = getattr(self, campo, None)
            if padre is not None and getattr(padre, 'junta_id', None):
                self.junta_id = padre.junta_id
                return
        self.junta_id = tenant.junta_actual_id()

    def save(self, *args, **kwargs):
        self.asignar_junta()
        super().save(*args, **kwargs)


# =============================================================
# USUARIO PERSONALIZADO CON ROLES
# =============================================================

class Usuario(AbstractUser):

    ROL_ADMIN = 'admin'
    ROL_TESORERO = 'tesorero'
    ROL_LECTOR = 'lector'
    ROL_SOCIO = 'socio'

    ROL_CHOICES = [
        (ROL_ADMIN, 'Administrador'),
        (ROL_TESORERO, 'Tesorero'),
        (ROL_LECTOR, 'Lector de medidores'),
        (ROL_SOCIO, 'Socio'),
    ]

    rol = models.CharField(
        max_length=20,
        choices=ROL_CHOICES,
        default=ROL_SOCIO
    )

    ci = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        verbose_name='Carnet de identidad'
    )

    telefono = models.CharField(
        max_length=20,
        null=True,
        blank=True
    )

    activo = models.BooleanField(default=True)
    fecha_registro = models.DateTimeField(auto_now_add=True)

    # Junta a la que pertenece. Vacío solo para el dueño del SaaS
    # (superusuario que entra al panel /plataforma/).
    junta = models.ForeignKey(Junta, on_delete=models.PROTECT, null=True, blank=True,
                              related_name='usuarios')

    objects = tenant.UsuariosPorJunta()
    todos = UserManager()  # sin filtro: el nombre de usuario es único en todo el sistema

    class Meta:
        db_table = 'usuarios'
        verbose_name = 'Usuario'
        verbose_name_plural = 'Usuarios'
        constraints = [
            models.UniqueConstraint(fields=['junta', 'ci'], name='usuario_ci_unico_por_junta'),
        ]

    def save(self, *args, **kwargs):
        # Un usuario creado dentro de una junta (por su administrador) es de esa junta.
        if not self.junta_id and not self.is_superuser:
            self.junta_id = tenant.junta_actual_id()
        # El dueño del SaaS trabaja como administrador cuando entra a una junta.
        if self.is_superuser and not self.junta_id:
            self.rol = self.ROL_ADMIN
        super().save(*args, **kwargs)

    @property
    def es_dueno_saas(self):
        """El dueño del SaaS: superusuario sin junta (panel /plataforma/)."""
        return self.is_superuser and not self.junta_id

    def __str__(self):
        return f"{self.get_full_name() or self.username} ({self.get_rol_display()})"

    @property
    def es_admin(self):
        return self.rol == self.ROL_ADMIN

    @property
    def es_tesorero(self):
        return self.rol == self.ROL_TESORERO

    @property
    def es_lector(self):
        return self.rol == self.ROL_LECTOR

    @property
    def es_socio(self):
        return self.rol == self.ROL_SOCIO

    @property
    def puede_administrar(self):
        return self.rol in [self.ROL_ADMIN, self.ROL_TESORERO]

    @property
    def puede_registrar_lecturas(self):
        return self.rol in [self.ROL_ADMIN, self.ROL_TESORERO, self.ROL_LECTOR]
    

# =============================================================
# SOCIO
# =============================================================

class Socio(DeJunta):
    id_socio = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    # Usuario opcional para que el socio pueda entrar desde la app móvil
    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='socio_perfil',
        verbose_name='Usuario de acceso móvil'
    )

    ci = models.CharField(
        max_length=20,
        verbose_name='Carnet de identidad'
    )

    codigo_cliente = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        verbose_name='Código de cliente'
    )

    nombre_completo = models.CharField(
        max_length=150,
        verbose_name='Nombre completo'
    )
    telefono = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        verbose_name='Teléfono'
    )

    estado = models.CharField(
        max_length=20,
        default='ACTIVO',
        verbose_name='Estado'
    )

    observacion_retiro = models.TextField(
        null=True,
        blank=True,
        verbose_name='Observación de retiro'
    )

    fecha_retiro = models.DateField(
        null=True,
        blank=True,
        verbose_name='Fecha de retiro'
    )
    
    fecha_registro = models.DateTimeField(
        auto_now_add=True
    )

    # Control de asistencia (solo juntas que lo tienen activado).
    # `foto` es la que vale (sale al escanear y en el carnet). La que sube el
    # socio desde la app queda en `foto_pendiente` hasta que el admin la apruebe.
    foto = models.ImageField(upload_to='socios/fotos/', null=True, blank=True)
    foto_pendiente = models.ImageField(upload_to='socios/fotos_pendientes/', null=True, blank=True)
    foto_pendiente_en = models.DateTimeField(null=True, blank=True)
    # Lo que lleva el QR del carnet. Es un código al azar (no el CI) para que
    # nadie pueda armar el QR de otro; si pierde el carnet se cambia.
    codigo_asistencia = models.CharField(max_length=24, null=True, blank=True, unique=True, editable=False)

    class Meta:
        db_table = 'socios'
        ordering = ['nombre_completo']
        verbose_name = 'Socio'
        verbose_name_plural = 'Socios'
        # El CI y el código se repiten solo entre juntas distintas.
        constraints = [
            models.UniqueConstraint(fields=['junta', 'ci'], name='socio_ci_unico_por_junta'),
            models.UniqueConstraint(fields=['junta', 'codigo_cliente'], name='socio_codigo_unico_por_junta'),
        ]

    def __str__(self):
        return f"{self.nombre_completo} - {self.ci}"

    def codigo_qr(self, nuevo=False):
        """Código del QR de asistencia; lo crea la primera vez (o uno nuevo si se perdió el carnet)."""
        if nuevo or not self.codigo_asistencia:
            self.codigo_asistencia = 'SOC-' + secrets.token_hex(8).upper()
            self.save(update_fields=['codigo_asistencia'])
        return self.codigo_asistencia


# =============================================================
# MEDIDOR
# Los medidores pueden tener mas de un titular (co-titulares).
# Todos los co-titulares ven el mismo historial y deudas.
# =============================================================

class Medidor(DeJunta):
    ESTADO_CHOICES = [
        ('Activo', 'Activo'),
        ('Cortado', 'Cortado'),
        ('Dado de baja', 'Dado de baja'),
    ]

    id_medidor = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Titular principal del medidor
    socio = models.ForeignKey(
        Socio,
        on_delete=models.CASCADE,
        related_name='medidores_titular'
    )
    # Co-titulares: otros socios que pueden ver este medidor
    co_titulares = models.ManyToManyField(
        Socio,
        blank=True,
        related_name='medidores_cotitular',
        verbose_name='Co-titulares'
    )
    numero_medidor = models.CharField(max_length=50, null=True, blank=True)
    manzano = models.CharField(max_length=50, null=True, blank=True)
    parcela = models.CharField(max_length=50, null=True, blank=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default='Activo')

    class Meta:
        db_table = 'medidores'
        ordering = ['numero_medidor']
        constraints = [
            models.UniqueConstraint(fields=['junta', 'numero_medidor'], name='medidor_numero_unico_por_junta'),
        ]

    JUNTA_DESDE = ('socio',)

    def __str__(self):
        return self.numero_medidor or f"Medidor {self.id_medidor}"

    def save(self, *args, **kwargs):
        """
        Además de guardar: si cambió el número (se puso un medidor nuevo),
        guarda el número anterior en CambioMedidor. La vista puede poner `medidor.cambiado_por = usuario`.
        """
        self.asignar_junta()
        numero_anterior = None
        if not self._state.adding:
            numero_anterior = Medidor.todos.filter(pk=self.pk).values_list('numero_medidor', flat=True).first()
        super().save(*args, **kwargs)
        if numero_anterior and numero_anterior != self.numero_medidor:
            CambioMedidor.todos.create(
                junta_id=self.junta_id, medidor=self, numero_anterior=numero_anterior,
                numero_nuevo=self.numero_medidor or '',
                registrado_por=getattr(self, 'cambiado_por', None),
            )

    def todos_los_socios(self):
        """Devuelve el titular + todos los co-titulares."""
        return Socio.objects.filter(
            models.Q(medidores_titular=self) | models.Q(medidores_cotitular=self)
        ).distinct()


class CambioMedidor(DeJunta):
    """Historial de cambios de número de un medidor (se puso uno nuevo)."""
    medidor = models.ForeignKey(Medidor, on_delete=models.CASCADE, related_name='cambios')
    numero_anterior = models.CharField(max_length=50)
    numero_nuevo = models.CharField(max_length=50, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)
    registrado_por = models.ForeignKey('Usuario', on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='+')

    class Meta:
        db_table = 'cambios_medidor'
        ordering = ['-fecha']

    JUNTA_DESDE = ('medidor',)


# =============================================================
# AFILIACIÓN — Cobro de la "acción de agua"
# =============================================================

class Afiliacion(DeJunta):
    """
    Registra el cobro único de la afiliación / acción de agua:
    - Cuando un socio nuevo entra a la asamblea.
    - Cuando una casa se vende y el nuevo dueño compra la acción
      del medidor existente (transferencia de titularidad).

    Es un cobro único por socio (no se repite, no tiene periodo),
    por eso no vive dentro de Cobro/Lectura. Solo se registra que
    ya se pagó (monto + fecha), sin pasar por el flujo de Pago.
    """
    TIPO_CHOICES = [
        ('NUEVO', 'Socio nuevo'),
        ('TRANSFERENCIA', 'Transferencia de medidor'),
    ]

    id_afiliacion = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    socio = models.OneToOneField(
        Socio,
        on_delete=models.CASCADE,
        related_name='afiliacion',
        verbose_name='Socio'
    )

    medidor = models.ForeignKey(
        Medidor,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='afiliaciones',
        verbose_name='Medidor asociado (si es transferencia)'
    )

    tipo = models.CharField(
        max_length=20,
        choices=TIPO_CHOICES,
        default='NUEVO',
        verbose_name='Tipo de afiliación'
    )

    monto = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        verbose_name='Monto de la afiliación'
    )

    fecha_pago = models.DateField(
        verbose_name='Fecha de pago de la acción'
    )

    observacion = models.TextField(
        null=True,
        blank=True,
        verbose_name='Observación'
    )

    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='afiliaciones_registradas',
        verbose_name='Registrado por'
    )

    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'afiliaciones'
        ordering = ['-fecha_pago']
        verbose_name = 'Afiliación'
        verbose_name_plural = 'Afiliaciones'

    JUNTA_DESDE = ('socio',)

    def __str__(self):
        return f"Afiliación {self.socio.nombre_completo} - Bs {self.monto}"


# =============================================================
# TARIFA
# =============================================================
class Tarifa(DeJunta):
    id_tarifa = models.AutoField(primary_key=True)

    nombre = models.CharField(max_length=50)

    costo_por_cubo = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    cuota_fija = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00')
    )

    multa_atraso = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Multa por atraso'
    )

    costo_reconexion = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Costo de reconexión'
    )

    costo_limpieza_tanque = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Costo de limpieza de tanque'
    )

    costo_instalacion_clandestina = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Multa por instalación clandestina'
    )

    costo_multa_alteracion = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Multa por alteración de medidor'
    )

    costo_falta_asamblea = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Multa por falta a asamblea'
    )

    dias_gracia = models.PositiveIntegerField(
        default=0,
        verbose_name='Días de gracia para pago'
    )

    costo_afiliacion = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Costo de afiliación (acción de agua)'
    )

    fecha_vigencia = models.DateField(
        auto_now_add=True,
        null=True,
        blank=True
    )

    activa = models.BooleanField(default=True)

    class Meta:
        db_table = 'tarifas'
        ordering = ['-id_tarifa']

    def __str__(self):
        return self.nombre

    @classmethod
    def vigente(cls, junta_id):
        """La tarifa activa de una junta (filtra a mano: sirve también fuera de una petición)."""
        return (cls.todos.filter(junta_id=junta_id, activa=True)
                .order_by('-id_tarifa').first())

# =============================================================
# LECTURA DE MEDIDOR
# Campo sincronizado eliminado — el sistema es centralizado.
# La foto se guarda como archivo en el servidor.
# =============================================================

class Lectura(DeJunta):
    id_lectura = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    medidor = models.ForeignKey(
        Medidor,
        on_delete=models.CASCADE,
        related_name='lecturas'
    )
    periodo = models.CharField(max_length=20)  # ej: "2025-06"
    fecha_lectura = models.DateTimeField(auto_now_add=True)
    lectura_anterior = models.DecimalField(max_digits=10, decimal_places=2)
    lectura_actual = models.DecimalField(max_digits=10, decimal_places=2)
    consumo_cubos = models.DecimalField(max_digits=10, decimal_places=2,
                                        default=Decimal('0.00'), editable=False)
    foto_evidencia = models.ImageField(
    upload_to='lecturas/fotos/',
    null=True,
    blank=True,
    verbose_name='Foto del medidor'
    )

    observacion = models.TextField(
        null=True,
        blank=True,
        verbose_name='Observación de lectura'
    )
    # Usuario lector que registro la lectura
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lecturas_registradas'
    )

    class Meta:
        db_table = 'lecturas'
        ordering = ['-fecha_lectura']
        constraints = [
            models.UniqueConstraint(
                fields=['medidor', 'periodo'],
                name='unique_lectura_por_periodo'
            )
        ]

    JUNTA_DESDE = ('medidor',)

    def save(self, *args, **kwargs):
        if self.lectura_actual < self.lectura_anterior:
            raise ValidationError(
                "La lectura actual no puede ser menor que la lectura anterior."
            )
        self.consumo_cubos = self.lectura_actual - self.lectura_anterior
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.medidor} - {self.periodo}"

    @property
    def periodo_nombre(self):
        meses = {
            '01': 'ENERO',
            '02': 'FEBRERO',
            '03': 'MARZO',
            '04': 'ABRIL',
            '05': 'MAYO',
            '06': 'JUNIO',
            '07': 'JULIO',
            '08': 'AGOSTO',
            '09': 'SEPTIEMBRE',
            '10': 'OCTUBRE',
            '11': 'NOVIEMBRE',
            '12': 'DICIEMBRE',
        }

        try:
            anio, mes = self.periodo.split('-')
            return f"{meses.get(mes, mes)} {anio}"
        except Exception:
            return self.periodo

# =============================================================
# RECIBO
# =============================================================

class Cobro(DeJunta):
    ESTADO_CHOICES = [
        ('Pendiente', 'Pendiente'),
        ('En Revision', 'En Revision'),
        ('Cancelado', 'Cancelado'),
        ('Vencido', 'Vencido'),
    ]

    # Cargos especiales (poco frecuentes): mapea el campo del Cobro con
    # el campo de precio configurado en Tarifa. Se activan/desactivan
    # con un checkbox — el monto nunca se escribe a mano.
    CARGOS_ESPECIALES = {
        'reconexion': 'costo_reconexion',
        'limpieza_tanque': 'costo_limpieza_tanque',
        'instalacion_clandestina': 'costo_instalacion_clandestina',
        'multa_alteracion': 'costo_multa_alteracion',
        'falta_asamblea': 'costo_falta_asamblea',
    }

    id_recibo = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Numeración propia de cada junta (cada una empieza en 1).
    numero_recibo = models.PositiveIntegerField(null=True, blank=True, editable=False)
    socio = models.ForeignKey(
        Socio,
        on_delete=models.CASCADE,
        related_name='recibos'
    )
    lectura = models.OneToOneField(
        Lectura,
        on_delete=models.CASCADE,
        related_name='recibo'
    )
    fecha_emision = models.DateField(auto_now_add=True)

    # Montos calculados automaticamente al guardar
    importe_consumo = models.DecimalField(max_digits=10, decimal_places=2,
                                          default=Decimal('0.00'))
    recargo_falta_pago = models.DecimalField(max_digits=10, decimal_places=2,
                                              default=Decimal('0.00'))
    instalacion_clandestina = models.DecimalField(max_digits=10, decimal_places=2,
                                                   default=Decimal('0.00'))
    multa_alteracion = models.DecimalField(max_digits=10, decimal_places=2,
                                            default=Decimal('0.00'))
    reconexion = models.DecimalField(max_digits=10, decimal_places=2,
                                     default=Decimal('0.00'))
    # True si el tesorero quitó a mano la reconexión de este cobro: así el
    # sistema no la vuelve a sumar sola (ver aplicar_reconexion_automatica).
    reconexion_quitada = models.BooleanField(default=False)
    limpieza_tanque = models.DecimalField(max_digits=10, decimal_places=2,
                                          default=Decimal('0.00'))
    falta_asamblea = models.DecimalField(max_digits=10, decimal_places=2,
                                         default=Decimal('0.00'))
    otros = models.DecimalField(max_digits=10, decimal_places=2,
                                default=Decimal('0.00'))
    # Multas de reuniones y trabajos comunales que la junta suma al recibo
    # (ver MultaAsistencia). No es un cargo especial: no se toca en "Editar cargos".
    multas_asistencia = models.DecimalField(max_digits=10, decimal_places=2,
                                            default=Decimal('0.00'))
    monto_total = models.DecimalField(max_digits=10, decimal_places=2,
                                      default=Decimal('0.00'), editable=False)
    estado_pago = models.CharField(max_length=20, choices=ESTADO_CHOICES,
                                   default='Pendiente')

    class Meta:
        db_table = 'recibos'
        ordering = ['-fecha_emision', '-numero_recibo']
        constraints = [
            models.UniqueConstraint(fields=['junta', 'numero_recibo'], name='recibo_numero_unico_por_junta'),
        ]

    JUNTA_DESDE = ('lectura', 'socio')

    def save(self, *args, **kwargs):
        self.asignar_junta()
        tarifa = Tarifa.vigente(self.junta_id)

        if self.lectura_id and tarifa:
            importe_por_consumo = self.lectura.consumo_cubos * tarifa.costo_por_cubo
            # Se cobra la cuota fija como minimo garantizado: si el importe
            # por consumo no la supera, se cobra solo la cuota fija; si la
            # supera, se cobra unicamente el importe por consumo (nunca se
            # suman ambos).
            if importe_por_consumo <= tarifa.cuota_fija:
                self.importe_consumo = tarifa.cuota_fija
            else:
                self.importe_consumo = importe_por_consumo

        self.monto_total = (
            self.importe_consumo
            + self.recargo_falta_pago
            + self.instalacion_clandestina
            + self.multa_alteracion
            + self.reconexion
            + self.limpieza_tanque
            + self.falta_asamblea
            + self.multas_asistencia
            + self.otros
        )

        if self.numero_recibo is None:
            ultimo = Cobro.todos.filter(junta_id=self.junta_id).aggregate(
                max_num=Max('numero_recibo'))['max_num']
            self.numero_recibo = (ultimo or 0) + 1

        super().save(*args, **kwargs)

    def __str__(self):
        return f"Cobro N° {self.numero_recibo} - {self.socio.nombre_completo}"

    def aplicar_cargos_especiales(self, marcados):
        """
        Activa o desactiva los cargos especiales de este cobro segun los
        checkboxes marcados por el tesorero.

        `marcados` es un iterable con los nombres de campo a activar,
        ej. {'reconexion', 'limpieza_tanque'}. Los que no vengan en
        `marcados` quedan en 0. El monto de cada concepto SIEMPRE se
        toma de la tarifa activa vigente al momento de guardar — nunca
        se escribe a mano, para que no quede desactualizado.
        """
        tarifa = Tarifa.vigente(self.junta_id)
        marcados = set(marcados)

        # Recordar si el tesorero perdonó la reconexión, para no volver a sumarla.
        if 'reconexion' in marcados:
            self.reconexion_quitada = False
        elif self.reconexion > 0:
            self.reconexion_quitada = True

        for campo_cobro, campo_tarifa in self.CARGOS_ESPECIALES.items():
            if campo_cobro in marcados and tarifa:
                setattr(self, campo_cobro, getattr(tarifa, campo_tarifa))
            else:
                setattr(self, campo_cobro, Decimal('0.00'))

        self.save()

    # =========================================================
    # RECARGO AUTOMÁTICO POR ATRASO
    #
    # Reglas del negocio (definidas por la junta):
    #   - El cobro de un periodo se paga durante todo el mes
    #     siguiente al periodo de la lectura. Ej: el cobro de
    #     MAYO (2025-05) se puede pagar sin recargo durante
    #     todo JUNIO.
    #   - Si al 1° del mes subsiguiente sigue sin pagarse, entra
    #     en atraso. Siguiendo el ejemplo: si no se pagó durante
    #     junio, el 1° de JULIO ya se considera atrasado.
    #   - Por cada mes de atraso se suma la multa por atraso de
    #     la tarifa vigente (`multa_atraso`) al campo
    #     `recargo_falta_pago`. 2 meses de atraso = 2x la multa,
    #     3 meses = 3x, etc.
    #   - Los días de gracia (`Tarifa.dias_gracia`) retrasan la
    #     fecha en que empieza a contar el atraso, por si en el
    #     futuro la junta decide usarlos (hoy están en 0).
    # =========================================================

    def _fecha_inicio_atraso(self):
        """
        Primer día en que el cobro se considera atrasado: el 1° del
        segundo mes posterior al periodo de la lectura.
        Ej: periodo "2025-05" -> se puede pagar todo junio ->
        atraso empieza el 2025-07-01.
        """
        if not self.lectura_id:
            return None
        try:
            anio, mes = (int(x) for x in self.lectura.periodo.split('-'))
        except (ValueError, AttributeError):
            return None

        mes_inicio_atraso = mes + 2
        anio_inicio_atraso = anio + (mes_inicio_atraso - 1) // 12
        mes_inicio_atraso = ((mes_inicio_atraso - 1) % 12) + 1
        return date(anio_inicio_atraso, mes_inicio_atraso, 1)

    def calcular_meses_atraso(self, hoy=None, tarifa=None):
        """
        Devuelve cuántos meses de atraso lleva el cobro a la fecha
        indicada (por defecto, hoy). 0 si todavía está dentro del
        plazo de pago o si no se puede calcular (sin lectura/tarifa).
        """
        hoy = hoy or timezone.localdate()
        inicio_atraso = self._fecha_inicio_atraso()
        if inicio_atraso is None:
            return 0

        if tarifa is None:
            tarifa = Tarifa.vigente(self.junta_id)
        dias_gracia = tarifa.dias_gracia if tarifa else 0

        inicio_atraso_efectivo = inicio_atraso + timedelta(days=dias_gracia)
        if hoy < inicio_atraso_efectivo:
            return 0

        meses_atraso = (
            (hoy.year - inicio_atraso.year) * 12
            + (hoy.month - inicio_atraso.month)
            + 1
        )
        return max(meses_atraso, 0)

    def aplicar_recargo_automatico(self, hoy=None, guardar=True):
        """
        Calcula y actualiza el recargo por atraso (`recargo_falta_pago`)
        según los meses de atraso transcurridos, usando la multa por
        atraso de la tarifa activa. No toca cobros ya cancelados.

        Se puede llamar bajo demanda (al abrir el detalle o la lista de
        cobros) o desde una tarea programada (cron) para que corra sola
        todos los días sin depender de que alguien abra el sistema.

        Devuelve True si hubo cambios (y los guardó, si guardar=True).
        """
        # "En Revision" = el socio ya envió su comprobante y espera que el
        # tesorero lo revise: mientras tanto no se le suma recargo.
        if self.estado_pago in ('Cancelado', 'En Revision') or not self.lectura_id:
            return False

        tarifa = Tarifa.vigente(self.junta_id)
        if not tarifa:
            return False

        meses_atraso = self.calcular_meses_atraso(hoy=hoy, tarifa=tarifa)
        nuevo_recargo = (tarifa.multa_atraso * meses_atraso).quantize(Decimal('0.01'))

        hubo_cambio = False

        if nuevo_recargo != self.recargo_falta_pago:
            self.recargo_falta_pago = nuevo_recargo
            hubo_cambio = True

        # Solo pasamos un cobro a "Vencido" automáticamente si estaba
        # "Pendiente". Si tiene un comprobante por revisar ("En Revision")
        # o ya fue "Cancelado", no se toca su estado.
        if meses_atraso > 0 and self.estado_pago == 'Pendiente':
            self.estado_pago = 'Vencido'
            hubo_cambio = True

        if hubo_cambio and guardar:
            self.save()

        return hubo_cambio

    # =========================================================
    # RECONEXIÓN AUTOMÁTICA (3 cobros sin pagar)
    #
    #   - Cuando un medidor junta 3 cobros sin pagar (Pendiente o
    #     Vencido), al 3.er cobro impago se le suma la reconexión
    #     (`Tarifa.costo_reconexion`), aparte de su consumo y de sus
    #     recargos por atraso.
    #   - Se cobra UNA sola vez por racha de deuda: si después sigue sin
    #     pagar más meses no se vuelve a sumar. Recién cuando se pone al
    #     día (no le queda ningún cobro impago) y vuelve a juntar 3, se
    #     cobra otra vez.
    #   - Los cobros "En Revision" no cuentan como impagos (el socio ya
    #     mandó su comprobante).
    # =========================================================
    ESTADOS_IMPAGOS = ('Pendiente', 'Vencido')
    COBROS_PARA_RECONEXION = 3

    @classmethod
    def aplicar_reconexion_automatica(cls, medidor_id):
        """
        Revisa los cobros del medidor y, si corresponde, suma la reconexión
        al 3.er cobro impago. Devuelve el cobro modificado o None.
        """
        medidor = Medidor.todos.filter(pk=medidor_id).first()
        tarifa = Tarifa.vigente(medidor.junta_id) if medidor else None
        if not tarifa or not tarifa.costo_reconexion or tarifa.costo_reconexion <= 0:
            return None

        cobros = list(
            cls.todos.filter(lectura__medidor_id=medidor_id)
            .select_related('lectura')
            .order_by('lectura__periodo')
        )
        impagos = [c for c in cobros if c.estado_pago in cls.ESTADOS_IMPAGOS]
        if len(impagos) < cls.COBROS_PARA_RECONEXION:
            return None

        # ¿Ya se le cobró (o se le perdonó) la reconexión en esta racha de
        # deuda? La racha empieza en el cobro impago más antiguo.
        inicio_racha = impagos[0].lectura.periodo
        if any(c.reconexion > 0 or c.reconexion_quitada
               for c in cobros if c.lectura.periodo >= inicio_racha):
            return None

        cobro = impagos[cls.COBROS_PARA_RECONEXION - 1]
        cobro.reconexion = tarifa.costo_reconexion
        cobro.save()
        return cobro

    @classmethod
    def aplicar_reconexiones_pendientes(cls):
        """Aplica la reconexión a todos los medidores que ya juntaron 3 cobros impagos."""
        medidores = (
            cls.objects.filter(estado_pago__in=cls.ESTADOS_IMPAGOS)
            .values('lectura__medidor_id')
            .annotate(cantidad=Count('id_recibo'))
            .filter(cantidad__gte=cls.COBROS_PARA_RECONEXION)
            .values_list('lectura__medidor_id', flat=True)
        )
        return [c for c in (cls.aplicar_reconexion_automatica(m) for m in medidores) if c]

    def total_pagado_aprobado(self):
        """Suma de los pagos ya aprobados (los únicos que cuentan como cobrados)."""
        return self.pagos.filter(estado='Aprobado').aggregate(
            total=Sum('monto_pagado')
        )['total'] or Decimal('0.00')

    def actualizar_estado_por_pagos(self):
        """
        Recalcula el estado del cobro según sus pagos:
          - Los pagos aprobados cubren el total      -> Cancelado
          - Hay un comprobante esperando revisión    -> En Revision
          - En cualquier otro caso (sin pagos, pago
            parcial o comprobante rechazado)         -> Pendiente / Vencido
        """
        if self.total_pagado_aprobado() >= self.monto_total:
            nuevo_estado = 'Cancelado'
        elif self.pagos.filter(estado='En Revision').exists():
            nuevo_estado = 'En Revision'
        elif self.calcular_meses_atraso() > 0:
            nuevo_estado = 'Vencido'
        else:
            nuevo_estado = 'Pendiente'

        if nuevo_estado != self.estado_pago:
            self.estado_pago = nuevo_estado
            self.save()


# Alias de compatibilidad: la API de socios (app móvil) y serializers
# importan "Recibo" desde models.py. No renombrar esto sin actualizar
# también serializers.py, views_api.py y urls_api.py.
Recibo = Cobro


@receiver(post_save, sender=Lectura)
def generar_cobro_automatico(sender, instance, created, **kwargs):
    """
    Genera el Cobro automáticamente apenas se registra una nueva lectura,
    sin importar si viene del panel web (manual), del modo móvil/OCR,
    o de cualquier otro punto del sistema que cree una Lectura.

    No se ejecuta en ediciones de lecturas ya existentes (created=False),
    para no duplicar ni recalcular cobros sin que el usuario lo pida.
    """
    if not created:
        return
    # Si por alguna razón ya existe un cobro para esta lectura (OneToOne), no duplicar.
    if hasattr(instance, 'recibo'):
        return
    cobro = Cobro.objects.create(
        socio=instance.medidor.socio,
        lectura=instance,
    )
    # Multas de asistencia que la junta suma al próximo recibo.
    MultaAsistencia.cargar_en_recibo(cobro)
    # Si con este cobro el medidor junta 3 impagos, se suma la reconexión.
    Cobro.aplicar_reconexion_automatica(instance.medidor_id)


# =============================================================
# PAGO
# =============================================================

class Pago(DeJunta):
    METODO_CHOICES = [
        ('efectivo', 'Efectivo'),
        ('qr', 'QR'),
        ('qr_banco', 'QR del banco'),  # confirmado por el banco (pagos_banco.py)
    ]

    # Los pagos que registra el tesorero en el panel nacen "Aprobado".
    # Los que envía el socio desde la app móvil (comprobante QR) nacen
    # "En Revision" y el tesorero/administrador los aprueba o rechaza.
    ESTADO_CHOICES = [
        ('En Revision', 'En Revision'),
        ('Aprobado', 'Aprobado'),
        ('Rechazado', 'Rechazado'),
    ]

    id_pago = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recibo = models.ForeignKey(
        Cobro,
        on_delete=models.CASCADE,
        related_name='pagos'
    )
    fecha_pago = models.DateTimeField(auto_now_add=True)
    monto_pagado = models.DecimalField(max_digits=10, decimal_places=2)
    metodo_pago = models.CharField(max_length=20, choices=METODO_CHOICES,
                                   default='efectivo')
    # Foto del comprobante (pagos por QR)
    foto_comprobante = models.ImageField(
        upload_to='pagos/comprobantes/',
        null=True,
        blank=True,
        verbose_name='Foto del comprobante'
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pagos_registrados'
    )

    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES,
                              default='Aprobado')
    # Número que el OCR detectó en el comprobante. Sirve para avisar al
    # revisor si el mismo comprobante ya fue enviado en otro pago.
    nro_transaccion = models.CharField(max_length=100, blank=True, default='')
    motivo_rechazo = models.CharField(max_length=255, blank=True, default='')
    revisado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pagos_revisados'
    )
    fecha_revision = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'pagos'
        ordering = ['-fecha_pago']

    JUNTA_DESDE = ('recibo',)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Actualizar estado del recibo segun sus pagos
        self.recibo.actualizar_estado_por_pagos()

    def __str__(self):
        return f"Pago {self.recibo} - Bs {self.monto_pagado}"
    
# =============================================================
# TRANSACCIONES QR BNB
# =============================================================

class TransaccionQRBNB(DeJunta):

    ESTADOS = [
        ('GENERADO', 'Generado'),
        ('PAGADO', 'Pagado'),
        ('EXPIRADO', 'Expirado'),
        ('ERROR', 'Error'),
        ('CANCELADO', 'Cancelado'),
    ]

    id_transaccion = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    recibo = models.ForeignKey(
        'Cobro',
        on_delete=models.CASCADE,
        related_name='transacciones_qr'
    )

    qr_id_bnb = models.CharField(
        max_length=100,
        blank=True,
        null=True
    )

    monto = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    qr_base64 = models.TextField(
        blank=True,
        null=True
    )

    estado = models.CharField(
        max_length=20,
        choices=ESTADOS,
        default='GENERADO'
    )

    fecha_creacion = models.DateTimeField(
        auto_now_add=True
    )

    fecha_pago = models.DateTimeField(
        blank=True,
        null=True
    )

    observacion = models.TextField(
        blank=True,
        null=True
    )

    class Meta:
        db_table = 'transacciones_qr_bnb'
        ordering = ['-fecha_creacion']

    JUNTA_DESDE = ('recibo',)

    def __str__(self):
        return f"QR {self.qr_id_bnb} - {self.estado}"
    
# =============================================================
# GEBERADOR DE QR GENERICOS
# =============================================================
    

class QRGenerico(DeJunta):
    monto = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Monto exacto (Bs)",
        help_text="Déjalo vacío para crear el QR genérico SIN monto fijo "
                   "(el socio ve cuánto debe y paga esa cantidad manualmente)."
    )
    imagen_qr = models.ImageField(
        upload_to='qrs_genericos/', 
        verbose_name="Imagen del QR"
    )
    activo = models.BooleanField(
        default=True, 
        help_text="Desmarcar si este QR ya no se debe usar"
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "QR Genérico"
        verbose_name_plural = "QRs Genéricos"
        ordering = ['monto']
        constraints = [
            models.UniqueConstraint(fields=['junta', 'monto'], name='qr_monto_unico_por_junta'),
        ]

    def __str__(self):
        if self.monto is None:
            return "QR Genérico (sin monto fijo)"
        return f"QR de {self.monto} Bs."

    @property
    def es_sin_monto(self):
        return self.monto is None


# =============================================================
# COBRO CON QR DEL BANCO (juntas con cobro_qr = 'banco')
#
# Cada junta cobra a SU propia cuenta con SUS credenciales del banco, que
# carga el dueño del SaaS en la plataforma (la junta no las ve). El socio
# genera en la app un QR con el monto exacto del recibo, lo paga desde la
# app de su banco y el sistema le pregunta al banco hasta que lo confirma:
# entonces registra el pago y el recibo queda Cancelado solo
# (ver pagos_banco.py y el conector baneco.py).
# =============================================================

class VersionApp(models.Model):
    """
    Un APK de la app de una junta, subido por el dueño del SaaS en /plataforma/.
    La app pregunta al abrirse cuál es la última versión: si la suya es más
    vieja que la última obligatoria, no deja usarla hasta actualizar.
    """
    junta = models.ForeignKey(Junta, on_delete=models.CASCADE, related_name='versiones_app')
    codigo = models.PositiveIntegerField('versionCode')
    nombre = models.CharField('Versión', max_length=30)
    paquete = models.CharField(max_length=150)
    apk = models.FileField(upload_to='apps/', null=True, blank=True)
    tamano = models.PositiveBigIntegerField(default=0)
    # Huella del archivo: la app la revisa antes de instalar (descarga dañada o cambiada = no se instala).
    sha256 = models.CharField(max_length=64, blank=True)
    obligatoria = models.BooleanField(default=False)
    notas = models.TextField('Qué cambió', blank=True)
    subido = models.DateTimeField(auto_now_add=True)
    subido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'versiones_app'
        ordering = ['-codigo']
        constraints = [
            models.UniqueConstraint(fields=['junta', 'codigo'], name='version_app_unica_por_junta'),
        ]

    def __str__(self):
        return f'{self.junta} v{self.nombre} ({self.codigo})'


URL_BANECO = 'https://apimkt.baneco.com.bo/ApiGateway/'


class BancoJunta(models.Model):
    """Datos del banco de una junta. Contraseña, llave y cuenta van cifradas."""

    BANCO_CHOICES = [('economico', 'Banco Económico')]

    junta = models.OneToOneField(Junta, on_delete=models.CASCADE, related_name='banco')
    banco = models.CharField(max_length=20, choices=BANCO_CHOICES, default='economico')
    url = models.URLField('Dirección de la API', default=URL_BANECO)
    usuario = models.CharField(max_length=100, blank=True)
    clave_cifrada = models.TextField(blank=True, editable=False)
    llave_cifrada = models.TextField(blank=True, editable=False)
    cuenta_cifrada = models.TextField(blank=True, editable=False)
    # Algunos usuarios del banco piden la contraseña cifrada con la llave;
    # "Probar conexión" lo descubre solo.
    cifrar_clave = models.BooleanField(default=False, editable=False)
    token_cifrado = models.TextField(blank=True, editable=False)
    token_vence = models.DateTimeField(null=True, blank=True, editable=False)
    ultimo_error = models.CharField(max_length=300, blank=True, editable=False)
    probado_en = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        db_table = 'bancos_junta'

    def __str__(self):
        return f'{self.get_banco_display()} ({self.junta})'

    clave = property(lambda self: cifrado.descifrar(self.clave_cifrada))
    llave = property(lambda self: cifrado.descifrar(self.llave_cifrada))
    cuenta = property(lambda self: cifrado.descifrar(self.cuenta_cifrada))
    token = property(lambda self: cifrado.descifrar(self.token_cifrado))

    @property
    def cuenta_oculta(self):
        c = self.cuenta
        return f'•••{c[-3:]}' if c else ''

    @property
    def configurado(self):
        return bool(self.usuario and self.clave and self.llave and self.cuenta and self.url)


class QRBanco(DeJunta):
    """Un QR del banco por el monto de un recibo, esperando que el socio lo pague."""

    ESPERANDO, PAGADO, VENCIDO = 'esperando', 'pagado', 'vencido'
    ESTADO_CHOICES = [(ESPERANDO, 'Esperando el pago'), (PAGADO, 'Pagado'), (VENCIDO, 'Vencido')]

    recibo = models.ForeignKey(Cobro, on_delete=models.CASCADE, related_name='qrs_banco')
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    transaccion = models.CharField('N° de transacción enviado al banco', max_length=40, blank=True)
    qr_id = models.CharField('Id del QR en el banco', max_length=100, blank=True)
    imagen = models.TextField(blank=True, help_text='Imagen del QR (PNG en base64) que devuelve el banco.')
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=ESPERANDO)
    creado = models.DateTimeField(default=timezone.now)
    vence = models.DateTimeField()
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='+')
    ultimo_chequeo = models.DateTimeField(null=True, blank=True)
    confirmado_en = models.DateTimeField(null=True, blank=True)
    pagador = models.CharField(max_length=150, blank=True)
    documento_pagador = models.CharField(max_length=40, blank=True)
    monto_pagado = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    pago = models.OneToOneField(Pago, on_delete=models.SET_NULL, null=True, blank=True, related_name='qr_banco')
    # El banco confirmó el pago, pero el recibo ya estaba pagado (por ejemplo,
    # en efectivo en oficina): no se registra otro pago y la junta lo arregla.
    duplicado = models.BooleanField(default=False)
    duplicado_resuelto = models.BooleanField(default=False)

    JUNTA_DESDE = ('recibo',)

    class Meta:
        db_table = 'qrs_banco'
        ordering = ['-creado']

    def __str__(self):
        return f'QR banco Bs {self.monto} ({self.get_estado_display()})'


# =============================================================
# EGRESOS — en qué gasta el comité (sueldos, limpieza, repuestos...)
# =============================================================

class CategoriaEgreso(DeJunta):
    nombre = models.CharField(max_length=80, verbose_name="Nombre")
    # Una categoría con egresos no se borra (se perdería el historial):
    # se desactiva y deja de aparecer al registrar egresos nuevos.
    activo = models.BooleanField(default=True, verbose_name="Activa")

    class Meta:
        db_table = 'categorias_egreso'
        verbose_name = "Categoría de egreso"
        verbose_name_plural = "Categorías de egreso"
        ordering = ['nombre']
        constraints = [
            models.UniqueConstraint(fields=['junta', 'nombre'], name='cat_egreso_unica_por_junta'),
        ]

    def __str__(self):
        return self.nombre


class Egreso(DeJunta):
    fecha = models.DateField(default=timezone.localdate, verbose_name="Fecha del gasto")
    categoria = models.ForeignKey(
        CategoriaEgreso,
        on_delete=models.PROTECT,
        related_name='egresos',
        verbose_name="Categoría"
    )
    descripcion = models.CharField(max_length=255, verbose_name="Descripción")
    pagado_a = models.CharField(max_length=150, blank=True, default='',
                                verbose_name="Pagado a")
    monto = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto (Bs)")
    nro_respaldo = models.CharField(max_length=50, blank=True, default='',
                                    verbose_name="N.º de factura o recibo")
    foto_respaldo = models.ImageField(
        upload_to='egresos/respaldos/',
        null=True,
        blank=True,
        verbose_name="Foto de la factura o recibo"
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='egresos_registrados'
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    # Un egreso no se borra: se anula con su motivo, para que siempre
    # quede constancia de la plata que se registró como gastada. Los
    # anulados no suman en los totales ni en el balance.
    anulado = models.BooleanField(default=False, verbose_name="Anulado")
    motivo_anulacion = models.CharField(max_length=255, blank=True, default='',
                                        verbose_name="Motivo de anulación")

    class Meta:
        db_table = 'egresos'
        verbose_name = "Egreso"
        verbose_name_plural = "Egresos"
        ordering = ['-fecha', '-fecha_registro']

    def __str__(self):
        return f"Egreso N.º {self.pk} - {self.categoria} - Bs {self.monto}"


# =============================================================
# INGRESOS EXTRA — dinero que entra fuera de los cobros de agua y las
# afiliaciones (venta de materiales sobrantes, donaciones, alquileres...)
# =============================================================

class CategoriaIngreso(DeJunta):
    nombre = models.CharField(max_length=80, verbose_name="Nombre")
    # Igual que en egresos: una categoría usada no se borra, se desactiva.
    activo = models.BooleanField(default=True, verbose_name="Activa")

    class Meta:
        db_table = 'categorias_ingreso'
        verbose_name = "Categoría de ingreso"
        verbose_name_plural = "Categorías de ingreso"
        ordering = ['nombre']
        constraints = [
            models.UniqueConstraint(fields=['junta', 'nombre'], name='cat_ingreso_unica_por_junta'),
        ]

    def __str__(self):
        return self.nombre


class IngresoExtra(DeJunta):
    METODO_CHOICES = [
        ('efectivo', 'Efectivo'),
        ('qr', 'QR'),
        ('transferencia', 'Transferencia'),
    ]

    fecha = models.DateField(default=timezone.localdate, verbose_name="Fecha del ingreso")
    categoria = models.ForeignKey(
        CategoriaIngreso,
        on_delete=models.PROTECT,
        related_name='ingresos',
        verbose_name="Categoría"
    )
    descripcion = models.CharField(max_length=255, verbose_name="Descripción")
    recibido_de = models.CharField(max_length=150, blank=True, default='',
                                   verbose_name="Recibido de")
    metodo = models.CharField(max_length=20, choices=METODO_CHOICES, default='efectivo',
                              verbose_name="Método")
    monto = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto (Bs)")
    
    foto_respaldo = models.ImageField(
        upload_to='ingresos/respaldos/',
        null=True,
        blank=True,
        verbose_name="Foto del recibo o documento"
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ingresos_extra_registrados'
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    # No se borra: se anula con su motivo. Los anulados no suman.
    anulado = models.BooleanField(default=False, verbose_name="Anulado")
    motivo_anulacion = models.CharField(max_length=255, blank=True, default='',
                                        verbose_name="Motivo de anulación")

    class Meta:
        db_table = 'ingresos_extra'
        verbose_name = "Ingreso extra"
        verbose_name_plural = "Ingresos extra"
        ordering = ['-fecha', '-fecha_registro']

    def __str__(self):
        return f"Ingreso extra N.º {self.pk} - {self.categoria} - Bs {self.monto}"


# =============================================================
# CONTROL DE ASISTENCIA — reuniones y trabajos comunales
# (solo juntas con la función 'asistencia'; ver views_asistencia.py)
#
#   - El admin o el tesorero crea el evento con su hora, tolerancia y multas.
#   - En la puerta escanea el QR del carnet (o de la app) al entrar y al salir.
#     Puede venir cualquier familiar: basta con una persona por socio.
#   - Al cerrar el evento, el que no vino queda con falta y se crean las
#     multas: se suman al próximo recibo de agua o se cobran aparte.
# =============================================================

class EventoAsistencia(DeJunta):
    REUNION, TRABAJO = 'reunion', 'trabajo'
    TIPO_CHOICES = [(REUNION, 'Reunión / asamblea'), (TRABAJO, 'Trabajo comunal')]
    ABIERTO, CERRADO = 'abierto', 'cerrado'
    ESTADO_CHOICES = [(ABIERTO, 'Abierto'), (CERRADO, 'Cerrado')]

    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES, default=REUNION)
    titulo = models.CharField('Título', max_length=150)
    fecha = models.DateField(default=timezone.localdate)
    hora_inicio = models.TimeField('Hora de inicio')
    hora_fin = models.TimeField('Hora de fin', null=True, blank=True)
    lugar = models.CharField(max_length=150, blank=True)
    tolerancia = models.PositiveSmallIntegerField('Tolerancia (minutos)', default=15)
    multa_falta = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    multa_atraso = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    multas_en = models.CharField(max_length=10, choices=Junta.MULTAS_EN_CHOICES, default=Junta.MULTAS_EN_RECIBO)
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=ABIERTO)
    creado = models.DateTimeField(auto_now_add=True)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='+')
    cerrado_en = models.DateTimeField(null=True, blank=True)
    cerrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                    null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'eventos_asistencia'
        ordering = ['-fecha', '-hora_inicio']

    def __str__(self):
        return f'{self.titulo} ({self.fecha:%d/%m/%Y})'

    @property
    def abierto(self):
        return self.estado == self.ABIERTO

    def limite_atraso(self):
        """Hasta esta hora se entra sin atraso (inicio + tolerancia)."""
        inicio = timezone.make_aware(datetime.combine(self.fecha, self.hora_inicio))
        return inicio + timedelta(minutes=self.tolerancia)


class Asistencia(DeJunta):
    """Un socio en un evento: a qué hora entró y salió, y cómo quedó."""

    PRESENTE, ATRASO, FALTA, JUSTIFICADO = 'presente', 'atraso', 'falta', 'justificado'
    ESTADO_CHOICES = [(PRESENTE, 'Presente'), (ATRASO, 'Atraso'),
                      (FALTA, 'Falta'), (JUSTIFICADO, 'Justificado')]

    evento = models.ForeignKey(EventoAsistencia, on_delete=models.CASCADE, related_name='asistencias')
    socio = models.ForeignKey(Socio, on_delete=models.CASCADE, related_name='asistencias')
    entrada = models.DateTimeField(null=True, blank=True)
    salida = models.DateTimeField(null=True, blank=True)
    estado = models.CharField(max_length=12, choices=ESTADO_CHOICES, default=PRESENTE)
    # Marcado a mano (olvidó el carnet y el celular) en vez de escaneado.
    manual = models.BooleanField(default=False)
    marcado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                    null=True, blank=True, related_name='+')
    observacion = models.CharField(max_length=255, blank=True)

    JUNTA_DESDE = ('evento', 'socio')

    class Meta:
        db_table = 'asistencias'
        ordering = ['socio__nombre_completo']
        constraints = [
            models.UniqueConstraint(fields=['evento', 'socio'], name='asistencia_unica_por_evento'),
        ]

    def __str__(self):
        return f'{self.socio} - {self.get_estado_display()}'


class MultaAsistencia(DeJunta):
    """
    Multa por faltar o llegar tarde. Si la junta la suma al recibo, queda
    "pendiente" hasta que se genera el próximo recibo de agua del socio. Si se
    cobra aparte, se paga en oficina y se registra como ingreso extra.
    """
    FALTA, ATRASO = 'falta', 'atraso'
    MOTIVO_CHOICES = [(FALTA, 'Falta'), (ATRASO, 'Atraso')]
    PENDIENTE, EN_RECIBO, PAGADA, ANULADA = 'pendiente', 'en_recibo', 'pagada', 'anulada'
    ESTADO_CHOICES = [(PENDIENTE, 'Pendiente'), (EN_RECIBO, 'En recibo de agua'),
                      (PAGADA, 'Pagada'), (ANULADA, 'Anulada')]

    socio = models.ForeignKey(Socio, on_delete=models.CASCADE, related_name='multas_asistencia')
    evento = models.ForeignKey(EventoAsistencia, on_delete=models.CASCADE, related_name='multas')
    asistencia = models.OneToOneField(Asistencia, on_delete=models.CASCADE, related_name='multa')
    motivo = models.CharField(max_length=10, choices=MOTIVO_CHOICES)
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    destino = models.CharField(max_length=10, choices=Junta.MULTAS_EN_CHOICES)
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=PENDIENTE)
    recibo = models.ForeignKey(Cobro, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='multas_de_asistencia')
    creado = models.DateTimeField(auto_now_add=True)
    pagada_en = models.DateTimeField(null=True, blank=True)
    metodo_pago = models.CharField(max_length=20, blank=True)
    cobrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                    null=True, blank=True, related_name='+')
    ingreso = models.OneToOneField(IngresoExtra, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='multa_asistencia')
    motivo_anulacion = models.CharField(max_length=255, blank=True)

    JUNTA_DESDE = ('evento', 'socio')

    class Meta:
        db_table = 'multas_asistencia'
        ordering = ['-creado']

    def __str__(self):
        return f'Multa {self.get_motivo_display()} Bs {self.monto} - {self.socio}'

    @property
    def descripcion(self):
        return f'{self.get_motivo_display()}: {self.evento.titulo} ({self.evento.fecha:%d/%m/%Y})'

    @classmethod
    def cargar_en_recibo(cls, cobro):
        """Suma al recibo recién creado las multas que esperan el próximo recibo del socio."""
        multas = list(cls.todos.filter(socio_id=cobro.socio_id, destino=Junta.MULTAS_EN_RECIBO,
                                       estado=cls.PENDIENTE))
        if not multas:
            return
        cobro.multas_asistencia += sum((m.monto for m in multas), Decimal('0.00'))
        cobro.save()
        cls.todos.filter(pk__in=[m.pk for m in multas]).update(estado=cls.EN_RECIBO, recibo=cobro)

    def anular(self, motivo=''):
        """
        Quita la multa (justificado o error). Si ya estaba en un recibo sin
        pagar, se resta de ese recibo. Una multa ya pagada no se anula.
        """
        if self.estado == self.PAGADA:
            raise ValidationError('La multa ya está pagada.')
        if self.estado == self.EN_RECIBO and self.recibo_id:
            recibo = Cobro.todos.get(pk=self.recibo_id)
            if recibo.estado_pago == 'Cancelado':
                raise ValidationError('El recibo con esta multa ya está pagado.')
            recibo.multas_asistencia = max(recibo.multas_asistencia - self.monto, Decimal('0.00'))
            recibo.save()
        self.estado = self.ANULADA
        self.motivo_anulacion = motivo[:255]
        self.save()


class QRBancoMulta(DeJunta):
    """
    QR del banco para pagar desde la app una multa de asistencia que se cobra
    aparte. Funciona igual que QRBanco (pagos_banco.py), pero sin recibo:
    al confirmarse, la multa queda pagada y entra como ingreso extra.
    """
    ESPERANDO, PAGADO, VENCIDO = QRBanco.ESPERANDO, QRBanco.PAGADO, QRBanco.VENCIDO
    ESTADO_CHOICES = QRBanco.ESTADO_CHOICES

    multa = models.ForeignKey(MultaAsistencia, on_delete=models.CASCADE, related_name='qrs_banco')
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    transaccion = models.CharField(max_length=40, blank=True)
    qr_id = models.CharField(max_length=100, blank=True)
    imagen = models.TextField(blank=True)
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=ESPERANDO)
    creado = models.DateTimeField(default=timezone.now)
    vence = models.DateTimeField()
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='+')
    ultimo_chequeo = models.DateTimeField(null=True, blank=True)
    confirmado_en = models.DateTimeField(null=True, blank=True)
    pagador = models.CharField(max_length=150, blank=True)
    documento_pagador = models.CharField(max_length=40, blank=True)
    monto_pagado = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # El banco cobró una multa que ya estaba pagada o anulada: la junta lo arregla.
    duplicado = models.BooleanField(default=False)

    JUNTA_DESDE = ('multa',)

    class Meta:
        db_table = 'qrs_banco_multas'
        ordering = ['-creado']

    def __str__(self):
        return f'QR banco multa Bs {self.monto} ({self.get_estado_display()})'


# =============================================================
# BITÁCORA / AUDITORÍA — quién crea, edita o elimina qué
# =============================================================

class Bitacora(DeJunta):
    ACCION_CREAR = 'CREAR'
    ACCION_EDITAR = 'EDITAR'
    ACCION_ELIMINAR = 'ELIMINAR'
    ACCION_EXPORTAR = 'EXPORTAR'   # backup / descarga excel
    ACCION_IMPORTAR = 'IMPORTAR'   # restaurar / subir excel

    ACCION_CHOICES = [
        (ACCION_CREAR, 'Creación'),
        (ACCION_EDITAR, 'Edición'),
        (ACCION_ELIMINAR, 'Eliminación'),
        (ACCION_EXPORTAR, 'Exportación / Backup'),
        (ACCION_IMPORTAR, 'Importación / Restauración'),
    ]

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='acciones_bitacora',
        verbose_name='Usuario'
    )
    usuario_nombre = models.CharField(
        max_length=150,
        blank=True,
        help_text="Copia del nombre del usuario, por si su cuenta se elimina después."
    )
    accion = models.CharField(max_length=15, choices=ACCION_CHOICES)
    modelo = models.CharField(max_length=100, verbose_name="Módulo/Modelo afectado")
    objeto_id = models.CharField(max_length=50, blank=True, null=True)
    objeto_repr = models.CharField(
        max_length=255,
        blank=True,
        verbose_name="Descripción del registro afectado"
    )
    detalles = models.TextField(blank=True, help_text="Información adicional, si aplica.")
    ip = models.GenericIPAddressField(null=True, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Registro de Bitácora"
        verbose_name_plural = "Bitácora"
        ordering = ['-fecha']

    # Sin junta activa (ej. un comando), la acción queda en la junta del usuario.
    JUNTA_DESDE = ('usuario',)

    def __str__(self):
        return f"[{self.fecha:%d/%m/%Y %H:%M}] {self.usuario_nombre or 'Sistema'} — {self.get_accion_display()} — {self.modelo}"


def registrar_bitacora(accion, modelo, objeto_id='', objeto_repr='', detalles='', usuario=None):
    """
    Registro manual para acciones que no son un simple save()/delete() de un
    modelo (ej: generar un backup, importar un Excel). Se puede llamar
    directamente desde una vista.
    """
    usuario = usuario or get_usuario_actual()
    junta_id = tenant.junta_actual_id() or getattr(usuario, 'junta_id', None)
    if not junta_id:
        return  # acción del dueño del SaaS fuera de una junta: no hay bitácora a la que ir
    Bitacora.objects.create(
        junta_id=junta_id,
        usuario=usuario if (usuario and getattr(usuario, 'is_authenticated', False)) else None,
        usuario_nombre=usuario.get_full_name() or usuario.username if (usuario and getattr(usuario, 'is_authenticated', False)) else 'Sistema',
        accion=accion,
        modelo=modelo,
        objeto_id=str(objeto_id) if objeto_id else '',
        objeto_repr=objeto_repr[:255],
        detalles=detalles,
        ip=get_ip_actual(),
    )


def _registrar_desde_signal(sender, instance, accion):
    usuario = get_usuario_actual()
    detalles = ''

    if accion == Bitacora.ACCION_EDITAR:
        valores_antes = getattr(instance, '_bitacora_valores_antes', None)
        if valores_antes is not None:
            valores_despues = _serializar_valores_modelo(instance)
            cambios = []
            for campo, valor_nuevo in valores_despues.items():
                valor_viejo = valores_antes.get(campo)
                if str(valor_viejo) != str(valor_nuevo):
                    cambios.append(f"{campo}: '{valor_viejo}' → '{valor_nuevo}'")
            detalles = '\n'.join(cambios) if cambios else 'No se detectaron cambios en los campos.'

    junta_id = (getattr(instance, 'junta_id', None) or tenant.junta_actual_id()
                or getattr(usuario, 'junta_id', None))
    if not junta_id:
        return  # registro del dueño del SaaS (ej. su propio usuario): no es de ninguna junta
    Bitacora.objects.create(
        junta_id=junta_id,
        usuario=usuario if usuario else None,
        usuario_nombre=(usuario.get_full_name() or usuario.username) if usuario else 'Sistema',
        accion=accion,
        modelo=sender.__name__,
        objeto_id=str(instance.pk),
        objeto_repr=str(instance)[:255],
        detalles=detalles[:3000],
        ip=get_ip_actual(),
    )


# Campos que nunca se guardan en la bitácora (contraseñas, tokens, etc.)
_CAMPOS_EXCLUIDOS_AUDITORIA = {'password', 'last_login'}


def _serializar_valores_modelo(instance):
    """Devuelve {nombre_legible_del_campo: valor_como_texto} para comparar antes/después."""
    valores = {}
    for field in instance._meta.fields:
        if field.name in _CAMPOS_EXCLUIDOS_AUDITORIA:
            continue
        try:
            valor = getattr(instance, field.name)
        except Exception:
            continue
        etiqueta = str(field.verbose_name) if getattr(field, 'verbose_name', None) else field.name
        valores[etiqueta] = valor
    return valores


def _handler_pre_save(sender, instance, **kwargs):
    """Antes de guardar, si el registro ya existía, guarda sus valores actuales
    (los de la BD) para poder compararlos después en el post_save."""
    if not instance.pk:
        return  # Es una creación nueva, no hay "antes" que comparar
    try:
        anterior = sender._base_manager.get(pk=instance.pk)
    except sender.DoesNotExist:
        return
    instance._bitacora_valores_antes = _serializar_valores_modelo(anterior)


# Modelos a auditar: Tarifa, QRGenerico, Usuario, Socio, Medidor y egresos.
_MODELOS_AUDITADOS = [Tarifa, QRGenerico, Usuario, Socio, Medidor, CategoriaEgreso, Egreso,
                      CategoriaIngreso, IngresoExtra]


def _handler_post_save(sender, instance, created, **kwargs):
    _registrar_desde_signal(sender, instance, Bitacora.ACCION_CREAR if created else Bitacora.ACCION_EDITAR)


def _handler_post_delete(sender, instance, **kwargs):
    _registrar_desde_signal(sender, instance, Bitacora.ACCION_ELIMINAR)


for _modelo in _MODELOS_AUDITADOS:
    pre_save.connect(_handler_pre_save, sender=_modelo, weak=False,
                      dispatch_uid=f'bitacora_pre_save_{_modelo.__name__}')
    post_save.connect(_handler_post_save, sender=_modelo, weak=False,
                       dispatch_uid=f'bitacora_save_{_modelo.__name__}')
    post_delete.connect(_handler_post_delete, sender=_modelo, weak=False,
                         dispatch_uid=f'bitacora_delete_{_modelo.__name__}')