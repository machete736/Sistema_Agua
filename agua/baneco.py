"""Conector del Banco Económico: cliente de su API Market para cobrar con QR. Copiado del sistema del hotel, donde ya
funcionó con credenciales reales. Sin librerías nuevas (urllib).

Rutas y campos tomados de un proyecto público que usa la misma API (github.com/rchalco/qr-banco-economico), porque el
banco no entregó manual [sin verificar con el banco]:
- POST api/authentication/authenticate {userName, password} -> token (dura unos 30 minutos)
- GET  api/authentication/encrypt?text=&aesKey= -> el texto cifrado con la llave del cliente (cuenta, y quizás la clave)
- POST api/qrsimple/generateQR {transactionId, accountCredit, currency, amount, description, dueDate, singleUse,
       modifyAmount} -> {responseCode, message, qrId, qrImage}
- GET  api/qrsimple/v2/statusQR/{qrId} -> {responseCode, message, statusQrCode, payment: [{senderName, senderDocumentId,
       amount, ...}]}
- DELETE api/qrsimple/cancelQR {qrId}
Todas las llamadas pasan por `_llamar` (los tests la reemplazan por un banco simulado).
"""
import json
from datetime import timedelta
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from django.utils import timezone

from .cifrado import cifrar


class BancoError(Exception):
    """El banco no respondió o rechazó la operación (mensaje para mostrar)."""


class NoAutorizado(BancoError):
    pass

ESPERA = 20  # segundos máximos por llamada
CAMPOS_TOKEN = ('token', 'accessToken', 'access_token', 'jwtToken', 'jwt', 'authToken', 'bearerToken')


def _llamar(url, metodo, ruta, cuerpo=None, token='', consulta=None):
    """Una llamada HTTP al banco. Devuelve el JSON (dict/list) o el texto si no es JSON."""
    destino = url.rstrip('/') + '/' + ruta + (f'?{urlencode(consulta)}' if consulta else '')
    cabeceras = {'Accept': 'application/json'}
    datos = None
    if cuerpo is not None:
        datos = json.dumps(cuerpo).encode()
        cabeceras['Content-Type'] = 'application/json'
    if token:
        cabeceras['Authorization'] = f'Bearer {token}'
    try:
        with urlopen(Request(destino, data=datos, headers=cabeceras, method=metodo), timeout=ESPERA) as r:
            texto = r.read().decode('utf-8', 'replace')
    except HTTPError as e:
        if e.code == 401:
            raise NoAutorizado('El banco rechazó el usuario o la contraseña (o el permiso venció).') from e
        raise BancoError(f'El banco respondió con un error ({e.code}).') from e
    except (URLError, TimeoutError, OSError) as e:
        raise BancoError('No se pudo conectar con el banco. Revisa el internet e intenta de nuevo.') from e
    try:
        return json.loads(texto)
    except ValueError:
        return texto


def _revisar(respuesta, que):
    """Las respuestas del banco traen responseCode (0 = bien) y message."""
    if isinstance(respuesta, dict) and str(respuesta.get('responseCode', 0)) not in ('0', '00', '200'):
        raise BancoError(f'{que}: {respuesta.get("message") or "el banco no aceptó la operación"}.')
    return respuesta


def _buscar_token(respuesta):
    if isinstance(respuesta, str):
        return respuesta.strip().strip('"') if respuesta.count('.') == 2 else ''
    if isinstance(respuesta, dict):
        for campo in CAMPOS_TOKEN:
            if isinstance(respuesta.get(campo), str) and respuesta[campo]:
                return respuesta[campo]
        for valor in respuesta.values():  # a veces viene envuelto: {"data": {"token": ...}}
            if isinstance(valor, dict):
                token = _buscar_token(valor)
                if token:
                    return token
    return ''


def cifrar_con_llave(conf, texto):
    """El banco cifra con la llave del cliente (así no hay que adivinar el método de cifrado)."""
    r = _llamar(conf.url, 'GET', 'api/authentication/encrypt', consulta={'text': texto, 'aesKey': conf.llave},
                token=conf.token if conf.token_vence and conf.token_vence > timezone.now() else '')
    if isinstance(r, dict):
        r = _revisar(r, 'No se pudo cifrar').get('text') or r.get('encryptedText') or r.get('result') or r.get('data') or ''
    if not isinstance(r, str) or not r.strip():
        raise BancoError('El banco no devolvió el texto cifrado.')
    return r.strip().strip('"')


def autenticar(conf):
    """Pide un token nuevo y lo guarda (cifrado) hasta 5 minutos antes de que venza."""
    clave = cifrar_con_llave(conf, conf.clave) if conf.cifrar_clave else conf.clave
    r = _revisar(_llamar(conf.url, 'POST', 'api/authentication/authenticate', {'userName': conf.usuario, 'password': clave}),
                 'El banco no aceptó el ingreso')
    token = _buscar_token(r)
    if not token:
        raise NoAutorizado('El banco no devolvió el permiso de acceso: revisa el usuario y la contraseña.')
    conf.token_cifrado, conf.token_vence = cifrar(token), timezone.now() + timedelta(minutes=25)
    conf.save(update_fields=['token_cifrado', 'token_vence'])
    return token


def _token(conf):
    if conf.token and conf.token_vence and conf.token_vence > timezone.now():
        return conf.token
    return autenticar(conf)


def _con_token(conf, metodo, ruta, cuerpo=None):
    """Llamada con el token; si venció entre medio, se renueva una vez."""
    try:
        return _llamar(conf.url, metodo, ruta, cuerpo, token=_token(conf))
    except NoAutorizado:
        conf.token_vence = None
        return _llamar(conf.url, metodo, ruta, cuerpo, token=autenticar(conf))


def probar(conf):
    """Prueba el ingreso (con la contraseña tal cual y, si no, cifrada) y el cifrado de la cuenta. Devuelve un mensaje."""
    errores = []
    for cifrada in (conf.cifrar_clave, not conf.cifrar_clave):
        conf.cifrar_clave, conf.token_vence = cifrada, None
        try:
            autenticar(conf)
            break
        except BancoError as e:
            errores.append(str(e))
    else:
        raise BancoError(errores[-1])
    cifrar_con_llave(conf, conf.cuenta)
    conf.probado_en, conf.ultimo_error = timezone.now(), ''
    conf.save(update_fields=['cifrar_clave', 'probado_en', 'ultimo_error'])
    return 'Conexión correcta: el banco aceptó el usuario y la contraseña y cifró la cuenta con tu llave.' + \
        (' (La contraseña va cifrada.)' if conf.cifrar_clave else '')


def generar_qr(conf, transaccion, monto, descripcion, vence):
    """Pide un QR de un solo uso por `monto` Bs. Devuelve (qr_id, imagen en base64)."""
    r = _revisar(_con_token(conf, 'POST', 'api/qrsimple/generateQR', {
        'transactionId': transaccion, 'accountCredit': cifrar_con_llave(conf, conf.cuenta), 'currency': 'BOB',
        'amount': float(Decimal(monto).quantize(Decimal('0.01'))), 'description': descripcion[:60],
        'dueDate': f'{vence:%Y-%m-%d}', 'singleUse': True, 'modifyAmount': False,
    }), 'El banco no generó el QR')
    if not isinstance(r, dict) or not r.get('qrId') or not r.get('qrImage'):
        raise BancoError('El banco no devolvió el QR.')
    imagen = r['qrImage'].split(',', 1)[-1]  # por si viene como "data:image/png;base64,..."
    return str(r['qrId']), imagen


def estado_qr(conf, qr_id):
    """{'pagado', 'pagador', 'documento', 'monto'} según el banco: pagado si hay al menos un pago del QR."""
    r = _revisar(_con_token(conf, 'GET', f'api/qrsimple/v2/statusQR/{quote(str(qr_id), safe="")}'), 'No se pudo consultar el QR')
    pagos = (r.get('payment') or r.get('paymentList') or []) if isinstance(r, dict) else []
    if isinstance(pagos, dict):
        pagos = [pagos]
    if not pagos:
        return {'pagado': False}
    p = pagos[0]
    return {'pagado': True, 'pagador': str(p.get('senderName') or '').strip(), 'documento': str(p.get('senderDocumentId') or '').strip(),
            'monto': Decimal(str(p.get('amount') or 0))}


def anular_qr(conf, qr_id):
    """Anula el QR en el banco (si falla no importa: igual vence)."""
    try:
        _con_token(conf, 'DELETE', 'api/qrsimple/cancelQR', {'qrId': qr_id})
    except BancoError:
        pass
