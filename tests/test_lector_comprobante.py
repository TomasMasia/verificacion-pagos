"""Pruebas de la lectura de comprobantes por foto.

No tocan la red: la API de Claude entra por un doble. Lo que se prueba no es
si el modelo lee bien (eso se mide con comprobantes de verdad), sino qué se
hace con cada respuesta posible, incluidas las feas: que no quiera leer, que
se corte, que devuelva un CVU, que devuelva basura.

La regla que fijan casi todos: **cuando la foto falla, el cliente tiene que
quedar con el camino de escribir el número**. Nunca trabado.
"""
from verificacion import lector_comprobante as lector
from verificacion.lector_comprobante import (
    ERROR_LECTOR,
    ILEGIBLE,
    LectorNoDisponible,
    NO_ES_COMPROBANTE,
    leer_numero_operacion,
)

# Un número de operación de ejemplo: 12 dígitos.
NUMERO_REAL = "100200300400"

# Los otros números que trae el mismo comprobante y que NO son el de
# operación. Están acá para que se lea de un vistazo contra qué compite.
CVU_DESTINO = "0000003100000000000001"   # 22 dígitos, el más largo de la hoja
CUIT_DESTINO = "20111111112"             # 11 dígitos, el largo más parecido

IMAGEN = b"\x89PNG\r\n\x1a\n" + b"x" * 500


class BloqueTexto:
    type = "text"

    def __init__(self, texto):
        self.text = texto


class RespuestaFalsa:
    """Lo que devolvería client.messages.create()."""

    def __init__(self, texto=None, stop_reason="end_turn", content=None):
        self.stop_reason = stop_reason
        if content is not None:
            self.content = content
        else:
            self.content = [BloqueTexto(texto)] if texto is not None else []


class ClienteFalso:
    """Un doble de anthropic.Anthropic. Guarda con qué lo llamaron."""

    def __init__(self, respuesta=None, excepcion=None):
        self._respuesta = respuesta
        self._excepcion = excepcion
        self.pedido = None
        self.messages = self

    def create(self, **kwargs):
        self.pedido = kwargs
        if self._excepcion is not None:
            raise self._excepcion
        return self._respuesta


def _json(es_comprobante=True, numero="", nota=""):
    import json
    return json.dumps({
        "es_comprobante": es_comprobante,
        "numero_operacion": numero,
        "nota": nota,
    })


# ------------------------------------------------------------------
# Lectura
# ------------------------------------------------------------------

def test_lee_el_numero_de_operacion():
    cliente = ClienteFalso(RespuestaFalsa(_json(numero=NUMERO_REAL)))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert resultado.ok, f"tendría que haber leído el número: {resultado}"
    assert resultado.numero == NUMERO_REAL, resultado.numero


def test_limpia_lo_que_no_sean_digitos():
    """Si el modelo devuelve el número con puntos o espacios, igual sirve:
    lo que se verifica después son los dígitos pelados."""
    cliente = ClienteFalso(RespuestaFalsa(_json(numero="100.200.300.400")))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert resultado.numero == NUMERO_REAL, resultado.numero


def test_sin_numero_queda_ilegible():
    cliente = ClienteFalso(RespuestaFalsa(_json(numero="", nota="está cortado")))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert not resultado.ok
    assert resultado.motivo == ILEGIBLE, resultado.motivo
    assert resultado.nota == "está cortado", resultado.nota


def test_una_foto_cualquiera_no_es_un_comprobante():
    cliente = ClienteFalso(RespuestaFalsa(
        _json(es_comprobante=False, nota="es un perro")
    ))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert not resultado.ok
    assert resultado.motivo == NO_ES_COMPROBANTE, resultado.motivo


def test_si_el_modelo_se_niega_no_explota():
    """Una negativa del clasificador llega con HTTP 200 y stop_reason
    'refusal'. Si no se mira antes del contenido, se intenta parsear un
    cuerpo que no tiene el JSON y el error que sale no dice nada."""
    cliente = ClienteFalso(RespuestaFalsa(stop_reason="refusal"))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert not resultado.ok
    assert resultado.motivo == NO_ES_COMPROBANTE, resultado.motivo


def test_una_respuesta_cortada_no_pasa_por_buena():
    """Si la respuesta se corta por max_tokens, el JSON queda truncado. Eso
    es un error nuestro, no una imagen ilegible: el cliente tiene que poder
    reintentar."""
    cliente = ClienteFalso(RespuestaFalsa('{"es_comprobante": tru', stop_reason="max_tokens"))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert not resultado.ok
    assert resultado.motivo == ERROR_LECTOR, resultado.motivo


def test_json_roto_no_explota():
    cliente = ClienteFalso(RespuestaFalsa("esto no es json"))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert not resultado.ok
    assert resultado.motivo == ERROR_LECTOR, resultado.motivo


def test_se_saltea_el_bloque_de_pensamiento():
    """Con pensamiento activado el primer bloque no es el texto. Agarrar
    content[0] a ciegas rompía acá."""
    class BloquePensamiento:
        type = "thinking"
        thinking = "veamos..."

    cliente = ClienteFalso(RespuestaFalsa(
        content=[BloquePensamiento(), BloqueTexto(_json(numero=NUMERO_REAL))]
    ))
    resultado = leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    assert resultado.numero == NUMERO_REAL, resultado


def test_un_error_de_la_api_se_distingue_de_una_imagen_mala():
    """Que la API falle no es culpa de la foto. Tiene que levantar
    LectorNoDisponible para que el bot ofrezca escribir el número."""
    cliente = ClienteFalso(excepcion=RuntimeError("503"))

    try:
        leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)
    except LectorNoDisponible:
        return
    raise AssertionError("tendría que haber levantado LectorNoDisponible")


def test_una_imagen_gigante_ni_se_manda():
    """El límite de la API son 10 MB ya en base64, que agranda un tercio.
    Cortarlo acá ahorra subir 8 MB para que los rechacen del otro lado."""
    cliente = ClienteFalso(RespuestaFalsa(_json(numero=NUMERO_REAL)))
    gigante = b"x" * (lector.MAX_BYTES_COMPROBANTE + 1)

    resultado = leer_numero_operacion(gigante, "image/png", cliente=cliente)

    assert not resultado.ok
    assert resultado.motivo == ILEGIBLE, resultado.motivo
    assert cliente.pedido is None, "no tendría que haber llamado a la API"


# ------------------------------------------------------------------
# Cómo se le pide al modelo
# ------------------------------------------------------------------

def test_le_manda_la_imagen_en_base64_con_su_mime():
    import base64

    cliente = ClienteFalso(RespuestaFalsa(_json(numero=NUMERO_REAL)))
    leer_numero_operacion(IMAGEN, "image/jpeg", cliente=cliente)

    contenido = cliente.pedido["messages"][0]["content"]
    bloque_imagen = next(b for b in contenido if b["type"] == "image")

    assert bloque_imagen["source"]["media_type"] == "image/jpeg"
    assert bloque_imagen["source"]["data"] == base64.standard_b64encode(IMAGEN).decode("ascii")


def test_pide_esfuerzo_bajo_y_json():
    """Dos cosas que no son cosméticas: el esfuerzo bajo evita que el modelo
    razone hasta comerse el presupuesto de salida antes de escribir el JSON
   , y el esquema evita tener que adivinar el formato de
    una respuesta en prosa."""
    cliente = ClienteFalso(RespuestaFalsa(_json(numero=NUMERO_REAL)))
    leer_numero_operacion(IMAGEN, "image/png", cliente=cliente)

    salida = cliente.pedido["output_config"]
    assert salida["effort"] == "low", salida
    assert salida["format"]["type"] == "json_schema", salida


def test_el_esquema_no_deja_campos_sueltos():
    propiedades = set(lector.ESQUEMA["properties"])
    assert propiedades == {"es_comprobante", "numero_operacion", "nota"}, propiedades
    assert lector.ESQUEMA["additionalProperties"] is False
    assert set(lector.ESQUEMA["required"]) == propiedades


def test_la_instruccion_descarta_los_numeros_que_confunden():
    """El comprobante tiene cinco números largos y el de operación NO es el
    más largo: el CVU tiene 22 dígitos contra sus 12. Si la instrucción deja
    de nombrarlos, el modelo puede empezar a devolver el CVU y nadie se
    entera hasta que a un cliente le rechacen un pago bueno."""
    instruccion = lector.INSTRUCCION.lower()

    for nombrado in ("cvu", "cuit", "importe"):
        assert nombrado in instruccion, f"la instrucción ya no nombra el {nombrado}"
    assert "rotulo" in instruccion or "rótulo" in instruccion, (
        "la instrucción tiene que pedir que lo busque por el rótulo, no por la forma"
    )


def test_el_modelo_es_el_barato():
    """Si alguien lo sube a un modelo caro sin querer, que se note acá: cada
    lectura se paga, y leer un comprobante nítido no lo necesita."""
    assert "haiku" in lector.MODELO_LECTOR.lower(), lector.MODELO_LECTOR
