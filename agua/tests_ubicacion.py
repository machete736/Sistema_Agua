"""
Pruebas de "Calle/Nº casa" o "Manzano/Parcela" por junta y del historial
de cambio de número de medidor.
"""
from django.urls import reverse

from . import tenant
from .models import CambioMedidor, Junta, Medidor, Usuario
from .tests_saas import BaseSaaS


class UbicacionTests(BaseSaaS):
    def test_nombres_segun_la_junta(self):
        self.assertEqual(self.a.txt_zona, 'Manzano')
        self.assertEqual(self.a.txt_lote, 'Parcela')
        self.a.ubicacion = Junta.UBICACION_CALLE
        self.assertEqual(self.a.txt_zona, 'Calle')
        self.assertEqual(self.a.txt_lote, 'Nº casa')

    def test_la_pantalla_de_medidores_dice_calle(self):
        Junta.objects.filter(pk=self.a.pk).update(ubicacion=Junta.UBICACION_CALLE)
        self.client.force_login(self.admin_a)
        respuesta = self.client.get(reverse('medidores_lista'))
        self.assertContains(respuesta, 'Calle')
        self.assertNotContains(respuesta, 'Parcela')

    def test_el_dueno_elige_calle_en_la_plataforma(self):
        dueno = Usuario.objects.create_superuser('dueno', password='clave123')
        self.client.force_login(dueno)
        self.client.post(reverse('plataforma_junta_editar', args=[self.a.pk]), {
            'nombre': 'Junta A', 'slug': 'junta-a', 'cobro_qr': 'manual', 'ubicacion': 'calle',
        })
        self.a.refresh_from_db()
        self.assertEqual(self.a.ubicacion, 'calle')


class CambioMedidorTests(BaseSaaS):
    def test_cambiar_el_numero_guarda_el_anterior(self):
        with tenant.en_junta(self.a):
            medidor = Medidor.objects.get(socio=self.socio_a)
        self.client.force_login(self.admin_a)
        self.client.post(reverse('medidor_editar', args=[medidor.pk]), {
            'socio': self.socio_a.pk, 'numero_medidor': 'M-NUEVO', 'manzano': 'Bolívar',
            'parcela': '12', 'estado': 'Activo',
        })
        cambio = CambioMedidor.todos.get(medidor=medidor)
        self.assertEqual((cambio.numero_anterior, cambio.numero_nuevo), ('M-1', 'M-NUEVO'))
        self.assertEqual(cambio.registrado_por, self.admin_a)
        self.assertEqual(cambio.junta, self.a)

    def test_guardar_sin_cambiar_el_numero_no_crea_historial(self):
        with tenant.en_junta(self.a):
            medidor = Medidor.objects.get(socio=self.socio_a)
            medidor.parcela = '5'
            medidor.save()
        self.assertFalse(CambioMedidor.todos.exists())
