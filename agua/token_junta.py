"""Inicio de sesión de la app móvil por junta (ver autenticacion.py)."""
from rest_framework.exceptions import AuthenticationFailed, Throttled
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from . import intentos
from .autenticacion import _revisar_junta
from .models import Junta, Usuario


class TokenConJuntaSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        request = self.context.get('request')
        nombre = str(self.initial_data.get(self.username_field) or '')
        if request is not None and intentos.bloqueado(request, nombre):
            raise Throttled(detail=f'Demasiados intentos fallidos. Espera {intentos.MINUTOS} minutos y vuelve a probar.')
        try:
            datos = self._validar(attrs)
        except AuthenticationFailed:
            if request is not None:
                intentos.fallo(request, nombre)
            raise
        if request is not None:
            intentos.acierto(request, nombre)
        return datos

    def _validar(self, attrs):
        slug = (self.initial_data.get('junta') or '').strip().lower()
        junta = None
        if slug:
            junta = Junta.objects.filter(slug=slug).first()
            if junta is None:
                raise AuthenticationFailed('La junta indicada no existe.')
            usuario = (attrs.get(self.username_field) or '').strip()
            con_prefijo = junta.usuario_socio(usuario)
            if Usuario.todos.filter(username=con_prefijo, junta=junta).exists():
                attrs[self.username_field] = con_prefijo

        datos = super().validate(attrs)

        if junta is not None and self.user.junta_id != junta.pk:
            # Usuario y contraseña correctos, pero de otra junta.
            raise AuthenticationFailed('Usuario o contraseña incorrectos.')
        _revisar_junta(self.user)
        return datos


class TokenConJuntaView(TokenObtainPairView):
    serializer_class = TokenConJuntaSerializer
