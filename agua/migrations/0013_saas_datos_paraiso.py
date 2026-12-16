"""
Convierte el sistema de una sola junta en SaaS sin perder nada:
crea los planes y la junta "Paraíso", y le asigna TODOS los registros
que ya existen (socios, medidores, lecturas, cobros, pagos, usuarios...).
No borra ni modifica ningún dato: solo llena la columna `junta`.
"""
from decimal import Decimal

from django.db import migrations

# Todos los modelos que pertenecen a una junta.
MODELOS_DE_JUNTA = [
    'Socio', 'Medidor', 'Afiliacion', 'Tarifa', 'Lectura', 'Cobro', 'Pago',
    'TransaccionQRBNB', 'QRGenerico', 'CategoriaEgreso', 'Egreso',
    'CategoriaIngreso', 'IngresoExtra', 'Bitacora',
]


def crear_planes_y_paraiso(apps, schema_editor):
    Plan = apps.get_model('agua', 'Plan')
    Junta = apps.get_model('agua', 'Junta')
    Usuario = apps.get_model('agua', 'Usuario')
    Socio = apps.get_model('agua', 'Socio')

    completo, _ = Plan.objects.get_or_create(nombre='Completo', defaults={
        'descripcion': 'Todo el sistema, sin límites de socios ni usuarios.',
        'precio': Decimal('0.00'), 'app_movil': True, 'ocr_lecturas': True,
        'pagos_qr': True, 'orden': 2,
    })
    Plan.objects.get_or_create(nombre='Básico', defaults={
        'descripcion': 'Panel web: socios, lecturas, cobros, egresos y reportes.',
        'precio': Decimal('0.00'), 'max_socios': 150, 'max_usuarios': 3, 'orden': 1,
    })

    # Una base nueva (vacía) no tiene datos de Paraíso que mover. Solo tiene
    # las categorías de ejemplo de las migraciones 0009 y 0010: se quitan,
    # porque cada junta nueva recibe las suyas al crearse en /plataforma/.
    if not (Usuario.objects.exists() or Socio.objects.exists()):
        for nombre in ('CategoriaEgreso', 'CategoriaIngreso'):
            apps.get_model('agua', nombre).objects.filter(junta__isnull=True).delete()
        return

    paraiso, _ = Junta.objects.get_or_create(slug='paraiso', defaults={
        'nombre': 'Junta Vecinal "Paraíso"',
        'nombre_comite': 'Comité de Agua Potable',
        'plan': completo,
        # La app instalada en los celulares no envía la junta: sus socios
        # siguen entrando con su CI, igual que hoy.
        'app_legado': True,
    })

    for nombre in MODELOS_DE_JUNTA:
        apps.get_model('agua', nombre).objects.filter(junta__isnull=True).update(junta=paraiso)

    # Todos los usuarios actuales (administradores, tesoreros, lectores y
    # socios) son de Paraíso. El dueño del SaaS se crea después, aparte.
    Usuario.objects.filter(junta__isnull=True).update(junta=paraiso)


class Migration(migrations.Migration):

    dependencies = [
        ('agua', '0012_saas_juntas'),
    ]

    operations = [
        migrations.RunPython(crear_planes_y_paraiso, migrations.RunPython.noop),
    ]
