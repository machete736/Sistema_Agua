"""Las funciones que cada junta tenía por su plan pasan a ser interruptores de la junta."""
from django.db import migrations


def plan_a_interruptores(apps, schema_editor):
    """Cada junta conserva lo que le daba su plan, ahora como interruptores propios."""
    Junta = apps.get_model('agua', 'Junta')
    for junta in Junta.objects.select_related('plan'):
        plan = junta.plan
        if plan is None:
            continue
        junta.app_movil = plan.app_movil
        junta.ocr_lecturas = plan.ocr_lecturas
        junta.cobro_qr = 'manual' if plan.pagos_qr else 'ninguno'
        junta.save(update_fields=['app_movil', 'ocr_lecturas', 'cobro_qr'])


class Migration(migrations.Migration):

    dependencies = [
        ('agua', '0015_junta_funciones_y_banco'),
    ]

    operations = [
        migrations.RunPython(plan_a_interruptores, migrations.RunPython.noop),
    ]
