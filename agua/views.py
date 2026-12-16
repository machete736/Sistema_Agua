from django.contrib.auth import get_user_model
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response

import io
import re
import requests
from PIL import Image
from django.conf import settings
from datetime import date, timedelta

from .views_web import llamar_ocr_space

from .models import Medidor, Socio, Tarifa, Lectura, Recibo, Pago, QRGenerico, QRBanco
from . import pagos_banco
from .serializers import (
    UsuarioSerializer, UsuarioCrearSerializer,
    CambiarPasswordSerializer, ResetPasswordAdminSerializer,
    SocioSerializer, MedidorSerializer, TarifaSerializer,
    LecturaSerializer, ReciboSerializer, ReciboSocioSerializer,
    PagoSerializer,
)
from .permissions import EsAdmin, EsLector, EsSocio
from . import tenant


class PorJuntaMixin:
    """
    Las consultas `queryset = Modelo.objects...` de clase se arman al cargar
    el servidor, cuando no hay junta activa: este mixin les aplica el filtro
    de la junta en cada petición, para que la API nunca muestre otra junta.
    """

    def get_queryset(self):
        return tenant.filtrar(super().get_queryset())

Usuario = get_user_model()


# =============================================================
# PERMISOS HELPERS
# =============================================================

def es_admin(user):
    return user.is_authenticated and user.rol == 'admin'

def es_lector(user):
    return user.is_authenticated and user.rol == 'lector'

def es_socio(user):
    return user.is_authenticated and user.rol == 'socio'


# =============================================================
# USUARIOS
# =============================================================

class UsuarioViewSet(PorJuntaMixin, viewsets.ModelViewSet):
    """
    Solo el admin puede crear, ver y editar usuarios.
    """
    queryset = Usuario.objects.all()
    serializer_class = UsuarioSerializer
    permission_classes = [IsAuthenticated, EsAdmin]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['username', 'first_name', 'last_name', 'ci', 'rol']
    ordering_fields = ['last_name', 'rol', 'fecha_registro']
    ordering = ['last_name']

    def get_serializer_class(self):
        if self.action == 'create':
            return UsuarioCrearSerializer
        return UsuarioSerializer

    @action(detail=True, methods=['post'], url_path='reset-password')
    def reset_password(self, request, pk=None):
        """Admin resetea la contrasena de cualquier usuario."""
        usuario = self.get_object()
        serializer = ResetPasswordAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        usuario.set_password(serializer.validated_data['password_nuevo'])
        usuario.save()
        return Response({'mensaje': 'Contraseña restablecida correctamente.'})

    @action(detail=False, methods=['post'], url_path='cambiar-password',
            permission_classes=[IsAuthenticated])
    def cambiar_password(self, request):
        """Cualquier usuario cambia su propia contrasena."""
        serializer = CambiarPasswordSerializer(
            data=request.data, context={'request': request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response({'mensaje': 'Contraseña cambiada correctamente.'})

    @action(detail=False, methods=['get'], url_path='perfil',
            permission_classes=[IsAuthenticated])
    def perfil(self, request):
        """Devuelve los datos del usuario autenticado."""
        serializer = UsuarioSerializer(request.user)
        return Response(serializer.data)


# =============================================================
# SOCIOS
# =============================================================

class SocioViewSet(PorJuntaMixin, viewsets.ModelViewSet):
    queryset = Socio.objects.all()
    serializer_class = SocioSerializer
    permission_classes = [IsAuthenticated, EsAdmin]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['ci', 'codigo_cliente', 'nombre_completo']
    ordering_fields = ['nombre_completo', 'ci', 'fecha_registro']
    ordering = ['nombre_completo']

    @action(detail=True, methods=['get'], url_path='medidores')
    def medidores(self, request, pk=None):
        """Medidores donde este socio es titular o co-titular."""
        socio = self.get_object()
        medidores = Medidor.objects.filter(
            Q(socio=socio) | Q(co_titulares=socio)
        ).distinct()
        serializer = MedidorSerializer(medidores, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='recibos')
    def recibos(self, request, pk=None):
        """Recibos del socio ordenados del mas reciente al mas antiguo."""
        socio = self.get_object()
        recibos = socio.recibos.all().order_by('-fecha_emision')
        serializer = ReciboSerializer(recibos, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='deuda-total')
    def deuda_total(self, request, pk=None):
        """Suma de recibos pendientes del socio."""
        socio = self.get_object()
        pendientes = socio.recibos.filter(
            estado_pago__in=['Pendiente', 'En Revision', 'Vencido']
        )
        total = pendientes.aggregate(total=Sum('monto_total'))['total'] or 0
        return Response({
            'socio': socio.nombre_completo,
            'deuda_total': total,
            'recibos_pendientes': pendientes.count(),
        })


# =============================================================
# MEDIDORES
# =============================================================

class MedidorViewSet(PorJuntaMixin, viewsets.ModelViewSet):
    queryset = Medidor.objects.select_related('socio').all()
    serializer_class = MedidorSerializer
    permission_classes = [IsAuthenticated, EsAdmin]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = [
        'numero_medidor', 'manzano', 'parcela',
        'socio__nombre_completo', 'socio__ci',
    ]
    ordering_fields = ['numero_medidor', 'manzano', 'parcela', 'estado']
    ordering = ['numero_medidor']

    @action(detail=True, methods=['get'], url_path='lecturas')
    def lecturas(self, request, pk=None):
        """Historial de lecturas del medidor."""
        medidor = self.get_object()
        lecturas = medidor.lecturas.all().order_by('-fecha_lectura')
        serializer = LecturaSerializer(lecturas, many=True)
        return Response(serializer.data)


# =============================================================
# TARIFAS
# =============================================================

class TarifaViewSet(PorJuntaMixin, viewsets.ModelViewSet):
    queryset = Tarifa.objects.all()
    serializer_class = TarifaSerializer
    permission_classes = [IsAuthenticated, EsAdmin]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['nombre']
    ordering = ['-id_tarifa']

    @action(detail=False, methods=['get'], url_path='vigente',
            permission_classes=[IsAuthenticated])
    def vigente(self, request):
        """Devuelve la tarifa activa mas reciente."""
        tarifa = Tarifa.objects.filter(activa=True).order_by('-id_tarifa').first()
        if tarifa is None:
            return Response(
                {'detalle': 'No hay tarifa activa registrada.'},
                status=status.HTTP_404_NOT_FOUND
            )
        return Response(TarifaSerializer(tarifa).data)


# =============================================================
# LECTURAS
# Solo el admin y el lector pueden registrar lecturas.
# =============================================================

class LecturaViewSet(PorJuntaMixin, viewsets.ModelViewSet):
    queryset = Lectura.objects.select_related(
        'medidor', 'medidor__socio', 'creado_por'
    ).all()
    serializer_class = LecturaSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = [
        'periodo',
        'medidor__numero_medidor',
        'medidor__socio__nombre_completo',
    ]
    ordering_fields = ['fecha_lectura', 'periodo', 'consumo_cubos']
    ordering = ['-fecha_lectura']

    def get_permissions(self):
        """
        Crear/editar/eliminar: solo admin o lector.
        Ver: cualquier autenticado (los socios ven a traves de su propio endpoint).
        """
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsAuthenticated(), EsAdmin() if es_admin(self.request.user)
                    else EsLector()]
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = super().get_queryset()
        medidor_id = self.request.query_params.get('medidor')
        periodo = self.request.query_params.get('periodo')
        if medidor_id:
            queryset = queryset.filter(medidor_id=medidor_id)
        if periodo:
            queryset = queryset.filter(periodo__icontains=periodo)
        return queryset


# =============================================================
# RECIBOS
# =============================================================

class ReciboViewSet(PorJuntaMixin, viewsets.ModelViewSet):
    queryset = Recibo.objects.select_related(
        'socio', 'lectura', 'lectura__medidor'
    ).all()
    serializer_class = ReciboSerializer
    permission_classes = [IsAuthenticated, EsAdmin]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = [
        'numero_recibo',
        'socio__ci',
        'socio__nombre_completo',
        'lectura__periodo',
    ]
    ordering_fields = ['fecha_emision', 'numero_recibo', 'monto_total', 'estado_pago']
    ordering = ['-fecha_emision', '-numero_recibo']

    def get_queryset(self):
        queryset = super().get_queryset()
        socio_id = self.request.query_params.get('socio')
        estado = self.request.query_params.get('estado')
        numero = self.request.query_params.get('numero')
        if socio_id:
            queryset = queryset.filter(socio_id=socio_id)
        if estado:
            queryset = queryset.filter(estado_pago=estado)
        if numero:
            queryset = queryset.filter(numero_recibo=numero)
        return queryset

    @action(detail=False, methods=['get'], url_path='pendientes')
    def pendientes(self, request):
        """Todos los recibos con deuda pendiente (para el panel web)."""
        recibos = self.get_queryset().filter(
            estado_pago__in=['Pendiente', 'En Revision', 'Vencido']
        )
        serializer = ReciboSerializer(recibos, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'], url_path='pagos')
    def pagos(self, request, pk=None):
        """Pagos registrados para este recibo."""
        recibo = self.get_object()
        serializer = PagoSerializer(recibo.pagos.all(), many=True)
        return Response(serializer.data)


# =============================================================
# PAGOS
# =============================================================

class PagoViewSet(PorJuntaMixin, viewsets.ModelViewSet):
    queryset = Pago.objects.select_related(
        'recibo', 'recibo__socio', 'registrado_por'
    ).all()
    serializer_class = PagoSerializer
    permission_classes = [IsAuthenticated, EsAdmin]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = [
        'recibo__numero_recibo',
        'recibo__socio__nombre_completo',
        'metodo_pago',
    ]
    ordering_fields = ['fecha_pago', 'monto_pagado', 'metodo_pago']
    ordering = ['-fecha_pago']

    def get_queryset(self):
        queryset = super().get_queryset()
        recibo_id = self.request.query_params.get('recibo')
        metodo = self.request.query_params.get('metodo')
        if recibo_id:
            queryset = queryset.filter(recibo_id=recibo_id)
        if metodo:
            queryset = queryset.filter(metodo_pago=metodo)
        return queryset


# =============================================================
# APP MOVIL — SOCIO
# Endpoints que usa la app Flutter del socio.
# El socio solo puede ver sus propios datos.
# =============================================================

class MiCuentaViewSet(viewsets.ViewSet):
    """
    Endpoints para la app del socio.
    El socio autenticado accede a su historial, recibos y deudas.
    """
    permission_classes = [IsAuthenticated]

    def _get_socio(self, user):
        """Obtiene el perfil de socio del usuario autenticado."""
        try:
            return user.socio_perfil
        except Socio.DoesNotExist:
            return None

    @action(detail=False, methods=['get'], url_path='mis-medidores')
    def mis_medidores(self, request):
        socio = self._get_socio(request.user)
        if not socio:
            return Response(
                {'detalle': 'No tienes un perfil de socio asociado.'},
                status=status.HTTP_404_NOT_FOUND
            )
        medidores = Medidor.objects.filter(
            Q(socio=socio) | Q(co_titulares=socio)
        ).distinct()
        return Response(MedidorSerializer(medidores, many=True).data)

    @action(detail=False, methods=['get'], url_path='mis-recibos')
    def mis_recibos(self, request):
        socio = self._get_socio(request.user)
        if not socio:
            return Response(
                {'detalle': 'No tienes un perfil de socio asociado.'},
                status=status.HTTP_404_NOT_FOUND
            )
        recibos = socio.recibos.all().order_by('-fecha_emision')
        return Response(ReciboSocioSerializer(recibos, many=True).data)

    @action(detail=False, methods=['get'], url_path='mi-deuda')
    def mi_deuda(self, request):
        socio = self._get_socio(request.user)
        if not socio:
            return Response(
                {'detalle': 'No tienes un perfil de socio asociado.'},
                status=status.HTTP_404_NOT_FOUND
            )
        pendientes = socio.recibos.filter(
            estado_pago__in=['Pendiente', 'En Revision', 'Vencido']
        )
        total = pendientes.aggregate(total=Sum('monto_total'))['total'] or 0
        return Response({
            'deuda_total': total,
            'recibos_pendientes': pendientes.count(),
        })

    @action(detail=False, methods=['get'], url_path='mi-historial')
    def mi_historial(self, request):
        """Historial de consumos del socio (para graficas en la app)."""
        socio = self._get_socio(request.user)
        if not socio:
            return Response(
                {'detalle': 'No tienes un perfil de socio asociado.'},
                status=status.HTTP_404_NOT_FOUND
            )
        medidores = Medidor.objects.filter(
            Q(socio=socio) | Q(co_titulares=socio)
        ).distinct()
        lecturas = Lectura.objects.filter(
            medidor__in=medidores
        ).order_by('-fecha_lectura').values(
            'periodo', 'consumo_cubos', 'lectura_actual',
            'fecha_lectura', 'medidor__numero_medidor'
        )
        return Response(list(lecturas))
    
    @action(detail=True, methods=['get'], url_path='obtener-qr-generico')
    def obtener_qr_generico(self, request, pk=None):
        """
        Endpoint que busca el QR genérico correspondiente al monto del recibo.
        Si la deuda es de 30 Bs, busca el QR de 30 Bs y envía la imagen a la app.
        """
        socio = self._get_socio(request.user)
        if not socio:
            return Response({'error': 'No tienes perfil de socio.'}, status=404)

        try:
            # Buscamos el recibo que el socio quiere pagar
            recibo = socio.recibos.get(pk=pk)
        except Exception:
            return Response({'error': 'Recibo no encontrado.'}, status=404)

        monto_deuda = recibo.monto_total

        # 1) Buscamos primero un QR activo con el monto exacto de la deuda
        qr_match = QRGenerico.objects.filter(monto=monto_deuda, activo=True).first()
        con_monto_fijo = True

        # 2) Si no existe uno exacto, caemos al QR genérico sin monto (el
        #    socio ve cuánto debe y escribe esa cantidad al pagar)
        if not qr_match:
            qr_match = QRGenerico.objects.filter(monto__isnull=True, activo=True).first()
            con_monto_fijo = False

        if not qr_match:
            return Response({
                'error': f'No hay un QR disponible para pagar {monto_deuda} Bs. Por favor, comunícate con la junta vecinal o paga en oficinas.'
            }, status=404)

        # Si el QR existe, construimos el enlace completo (http://...) para que Flutter pueda dibujar la imagen
        url_imagen_qr = request.build_absolute_uri(qr_match.imagen_qr.url)

        return Response({
            'exitoso': True,
            'qr_image_url': url_imagen_qr,
            'referencia': f"Recibo #{recibo.numero_recibo}",
            'monto': str(monto_deuda),
            'con_monto_fijo': con_monto_fijo,
            'estado': 'Generado',
            'periodo_nombre': recibo.lectura.periodo
        })
    
    @action(detail=True, methods=['post'], url_path='validar-pago-ocr')
    def validar_pago_ocr(self, request, pk=None):
        """
        Recibe la foto del comprobante que el socio envía desde la app,
        comprueba que sea una imagen y que el OCR encuentre el monto del
        recibo, y registra el pago "En Revision". El recibo NO queda
        cancelado: pasa a "Cancelado" recién cuando el tesorero o el
        administrador aprueban el comprobante en el panel web.
        """
        socio = self._get_socio(request.user)
        if not socio:
            return Response({'error': 'No tienes perfil de socio.'}, status=404)

        if not socio.junta.tiene('qr_manual'):
            return Response({'error': 'Tu junta no recibe comprobantes de pago por la app. '
                                      'Paga con el QR del banco o en oficina.'}, status=403)

        try:
            recibo = socio.recibos.get(pk=pk)
        except Exception:
            return Response({'error': 'Recibo no encontrado.'}, status=404)

        if recibo.estado_pago == 'Cancelado':
            return Response({'error': 'Este recibo ya se encuentra cancelado.'}, status=400)

        if recibo.pagos.filter(estado='En Revision').exists():
            return Response({
                'error': 'Ya enviaste un comprobante para este recibo y está en revisión. Espera la respuesta de la junta.',
                'codigo': 'YA_EN_REVISION',
                'estado': 'En Revision',
            }, status=400)

        # El código REENVIAR_COMPROBANTE le indica a la app que debe pedirle
        # al socio que vuelva a enviar la foto.
        def pedir_reenvio(mensaje):
            return Response({'error': mensaje, 'codigo': 'REENVIAR_COMPROBANTE'}, status=400)

        foto = request.FILES.get('comprobante')
        if not foto:
            return pedir_reenvio('No se recibió ninguna imagen. Envíe de nuevo la foto del comprobante.')

        if foto.size > 10 * 1024 * 1024:
            return pedir_reenvio('La imagen es demasiado pesada (máximo 10 MB). Envíe de nuevo la foto del comprobante.')

        # 1. Comprobar que el archivo sea realmente una imagen
        contenido = foto.read()
        try:
            Image.open(io.BytesIO(contenido)).verify()
        except Exception:
            return pedir_reenvio('El archivo enviado no es una imagen válida. Envíe de nuevo la foto del comprobante.')

        # 2. Leer la imagen con OCR
        resultado_ocr = llamar_ocr_space(contenido)

        if not resultado_ocr['exitoso']:
            return pedir_reenvio('No se pudo leer la imagen. Envíe de nuevo la foto del comprobante, bien enfocada y completa.')

        texto_detectado = resultado_ocr.get('texto', '').upper()
        monto_deuda = recibo.monto_total

        # 3. Validar monto: buscamos si el monto exacto está impreso en el
        # comprobante. Cubrimos varios formatos, ej para 30 Bs: "30", "30.00", "30,00"
        monto_str_1 = str(int(monto_deuda))
        monto_str_2 = f"{monto_deuda:.2f}"
        monto_str_3 = monto_str_2.replace('.', ',')

        if not (monto_str_1 in texto_detectado or monto_str_2 in texto_detectado or monto_str_3 in texto_detectado):
            return pedir_reenvio(
                f'No se encontró el monto de {monto_deuda} Bs. en la imagen. '
                'Envíe de nuevo la foto del comprobante, bien enfocada y completa.'
            )

        # 4. Número de transacción: los comprobantes de los bancos suelen
        # tener entre 6 y 20 dígitos seguidos. Se guarda para que el revisor
        # vea si el mismo comprobante ya fue enviado en otro pago.
        numeros_largos = re.findall(r'\b\d{6,20}\b', texto_detectado)
        nro_transaccion = max(numeros_largos, key=len) if numeros_largos else ''

        # 5. Registrar el pago en revisión
        try:
            foto.seek(0)
            Pago.objects.create(
                recibo=recibo,
                monto_pagado=monto_deuda,
                metodo_pago='qr',
                foto_comprobante=foto,
                registrado_por=request.user,
                estado='En Revision',
                nro_transaccion=nro_transaccion,
            )

            return Response({
                'exitoso': True,
                'estado': 'En Revision',
                'mensaje': 'Comprobante recibido. Tu pago está en revisión; la junta lo confirmará pronto.',
                'nro_transaccion': nro_transaccion,
            })

        except Exception as e:
            return Response({'error': f'Error al guardar el pago: {str(e)}'}, status=500)

    # ---------------------------------------------------------
    # PAGO CON QR DEL BANCO (juntas que cobran con banco; ver pagos_banco.py)
    # Rutas nuevas: la app antigua de Paraíso no las usa.
    # ---------------------------------------------------------

    def _recibo_del_socio(self, request, pk):
        socio = self._get_socio(request.user)
        if not socio:
            return None, Response({'error': 'No tienes perfil de socio.'}, status=404)
        recibo = socio.recibos.select_related('lectura', 'junta').filter(pk=pk).first()
        if recibo is None:
            return None, Response({'error': 'Recibo no encontrado.'}, status=404)
        return recibo, None

    @staticmethod
    def _qr_json(qr):
        recibo = qr.recibo
        return {
            'id': qr.pk,
            'id_recibo': str(recibo.pk),
            'numero_recibo': recibo.numero_recibo,
            'periodo': recibo.lectura.periodo if recibo.lectura_id else '',
            'periodo_nombre': recibo.lectura.periodo_nombre if recibo.lectura_id else '',
            'monto': str(qr.monto),
            'qr_base64': qr.imagen,
            'vence': qr.vence.isoformat(),
            'estado': qr.estado,
            'estado_recibo': recibo.estado_pago,
            'pagado': qr.estado == QRBanco.PAGADO,
            'pago': ReciboSocioSerializer.datos_pago_banco(qr),
        }

    @action(detail=True, methods=['post'], url_path='qr-banco')
    def qr_banco(self, request, pk=None):
        """Genera (o devuelve el vigente) el QR del banco por el monto exacto del recibo."""
        recibo, error = self._recibo_del_socio(request, pk)
        if error:
            return error
        try:
            qr = pagos_banco.qr_para_recibo(recibo, request.user)
        except pagos_banco.QRError as e:
            return Response({'error': str(e)}, status=400)
        return Response(self._qr_json(qr))

    @action(detail=True, methods=['get'], url_path='estado-qr-banco')
    def estado_qr_banco(self, request, pk=None):
        """¿Ya se pagó? Le pregunta al banco por el último QR del recibo (la app lo llama cada pocos segundos)."""
        recibo, error = self._recibo_del_socio(request, pk)
        if error:
            return error
        qr = QRBanco.todos.filter(recibo=recibo).order_by('-creado').first()
        if qr is None:
            return Response({'error': 'Este recibo no tiene un QR del banco.'}, status=404)
        aviso = ''
        for pendiente in QRBanco.todos.filter(recibo=recibo, estado=QRBanco.ESPERANDO):
            _, aviso = pagos_banco.revisar(pendiente)
        qr = QRBanco.todos.filter(recibo=recibo, estado=QRBanco.PAGADO).order_by('-confirmado_en').first() or             QRBanco.todos.get(pk=qr.pk)
        qr.recibo.refresh_from_db()
        datos = self._qr_json(qr)
        datos['aviso'] = aviso
        return Response(datos)

    @action(detail=False, methods=['get'], url_path='revisar-pagos-banco')
    def revisar_pagos_banco(self, request):
        """
        Revisa con el banco todos los QR del socio que siguen esperando y
        devuelve los pagos confirmados de los últimos 7 días. La app lo llama
        en segundo plano (cada 15 minutos) para avisar "Tu pago fue confirmado".
        """
        socio = self._get_socio(request.user)
        if not socio:
            return Response({'error': 'No tienes perfil de socio.'}, status=404)
        mios = QRBanco.todos.filter(recibo__socio=socio)
        pagos_banco.revisar_pendientes(mios, maximo=10)
        desde = timezone.now() - timedelta(days=7)
        confirmados = mios.filter(estado=QRBanco.PAGADO, confirmado_en__gte=desde).select_related('recibo__lectura')
        return Response({'confirmados': [self._qr_json(qr) for qr in confirmados]})

    @action(detail=True, methods=['post'], url_path='foto-comprobante-banco')
    def foto_comprobante_banco(self, request, pk=None):
        """
        El socio puede guardar la foto de su comprobante en un recibo ya pagado
        con el banco. Es solo para su respaldo: no cambia nada, el banco ya
        confirmó el pago.
        """
        recibo, error = self._recibo_del_socio(request, pk)
        if error:
            return error
        foto = request.FILES.get('comprobante')
        if not foto:
            return Response({'error': 'Adjunta la foto del comprobante.'}, status=400)
        pago = recibo.pagos.filter(metodo_pago='qr_banco', estado='Aprobado').order_by('-fecha_pago').first()
        if pago is None:
            return Response({'error': 'Este recibo todavía no tiene un pago confirmado por el banco.'}, status=400)
        pago.foto_comprobante = foto
        pago.save()
        return Response({'exitoso': True, 'mensaje': 'Foto guardada.',
                         'comprobante_url': pago.foto_comprobante.url})

    @action(detail=True, methods=['post'], url_path='generar-qr-bnb')
    def generar_qr_bnb(self, request, pk=None):
        from datetime import date, timedelta
        import requests
        
        try:
            socio = self._get_socio(request.user)
            if not socio:
                return Response({'error': 'No tienes perfil de socio.'}, status=404)

            recibo = socio.recibos.get(pk=pk)

            # 1. Pedir Token al BNB
            url_token = "http://test.bnb.com.bo/ClientAuthentication.API/api/v1/auth/token"
            credenciales = {
                "accountId": "s9CG8FE7Id75ef2jeX9bUA==", # Credencial de prueba
                "authorizationId": "713K7PvTIACs1gdmv9jGgA==" # Clave de prueba
            }
            res_token = requests.post(url_token, json=credenciales, timeout=10)
            res_token.raise_for_status()
            token_banco = res_token.json().get('message')

            # 2. Pedir Imagen QR al BNB
            url_qr = "http://test.bnb.com.bo/QRSimple.API/api/v1/main/getQRWithImageAsync"
            headers_qr = {
                "Authorization": f"Bearer {token_banco}",
                "Content-Type": "application/json"
            }
            
            fecha_expiracion = (date.today() + timedelta(days=1)).strftime('%Y-%m-%d')
            datos_pago = {
                "currency": "BOB",
                "gloss": f"Pago Agua - Recibo {recibo.numero_recibo}",
                "amount": float(recibo.monto_total),
                "singleUse": True,
                "expirationDate": fecha_expiracion,
                "additionalData": str(recibo.pk),
                "destinationAccountId": "1" 
            }

            res_qr = requests.post(url_qr, headers=headers_qr, json=datos_pago, timeout=15)
            res_qr.raise_for_status()
            
            respuesta_banco = res_qr.json()

            if respuesta_banco.get('success'):
                return Response({
                    'qr_image': respuesta_banco.get('message'),
                    'referencia': f"Recibo #{recibo.numero_recibo}",
                    'monto': str(recibo.monto_total),
                    'estado': 'Generado',
                    'periodo_nombre': recibo.lectura.periodo
                })
            else:
                return Response({'error': respuesta_banco.get('message')}, status=400)

        except Exception as e:
            return Response({'error': f'Problema con el banco: {str(e)}'}, status=500)