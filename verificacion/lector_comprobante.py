"""Sacar el número de operación de la captura que manda el cliente.

El cliente transfiere, saca una captura del comprobante de Mercado Pago y la
manda por WhatsApp. Acá un modelo lee esa imagen y devuelve UN número: el de
operación. Nada más.

**Esto no confirma ningún pago.** Lo único que hace es ahorrarle al cliente
tipear doce dígitos. El número que salga de acá entra por el mismo embudo que
si lo hubiera escrito a mano: los ocho chequeos de verificacion_pago.py
contra la API de Mercado Pago. Por eso un error de lectura es barato -- un
número inventado no existe en Mercado Pago y se rechaza solo -- y por eso una
captura falsificada tampoco sirve de nada: lo que vale es lo que Mercado Pago
diga de ese número, no lo que diga la imagen.

Esa diferencia es la que permite usar el modelo más chico: si inventa un
número, nadie lo da por bueno sin más, porque después lo revisa Mercado Pago.

Un comprobante tiene varios números largos -- dos CVU de 22 dígitos, dos
CUIT, el importe, la fecha -- y el de operación no es el más largo. Agarrar
"el número más grande" devuelve el CVU. Por eso se le pide al modelo que
busque el que está rotulado, y no que elija por forma.
"""
import base64
import logging
import os

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
MODELO_LECTOR = os.getenv("MODELO_LECTOR", "claude-haiku-5-5")
# Una captura de pantalla normal pesa mucho menos; esto corta archivos raros.
MAX_BYTES_COMPROBANTE = 7 * 1024 * 1024

log = logging.getLogger(__name__).warning

# Los motivos por los que una lectura puede no dar un número. El bot tiene un
# texto distinto para cada uno: decirle
# "no pude leerlo" a alguien que mandó la foto de su gato no lo ayuda a
# entender qué hacer.
NO_ES_COMPROBANTE = "NO_ES_COMPROBANTE"
ILEGIBLE = "ILEGIBLE"
ERROR_LECTOR = "ERROR_LECTOR"

ESQUEMA = {
    "type": "object",
    "properties": {
        "es_comprobante": {
            "type": "boolean",
            "description": "Si la imagen es un comprobante de pago o transferencia.",
        },
        "numero_operacion": {
            "type": "string",
            "description": (
                "Solo los digitos del numero de operacion. Cadena vacia si no "
                "se puede leer o la imagen no es un comprobante."
            ),
        },
        "nota": {
            "type": "string",
            "description": "Si no saliste con un numero, que viste en la imagen. Una linea.",
        },
    },
    "required": ["es_comprobante", "numero_operacion", "nota"],
    "additionalProperties": False,
}

INSTRUCCION = (
    "Esta es la captura de un comprobante de transferencia que mandó un "
    "cliente. Necesito UN dato: el número de operación.\n"
    "\n"
    "En un comprobante de Mercado Pago está rotulado como «N.° de operación» "
    "o «Número de operación», y son once o doce dígitos. En otros bancos o "
    "billeteras puede decir «N° de operación», «Comprobante», «Nro. de "
    "transacción» o «Código de operación».\n"
    "\n"
    "Buscá el número POR SU ROTULO, nunca por su forma. El comprobante trae "
    "varios números largos y el de operación no es el más largo de todos:\n"
    "· El CVU son 22 dígitos. NO es el número de operación.\n"
    "· El CUIT/CUIL son 11 dígitos, normalmente con guiones. NO lo es.\n"
    "· El importe, la fecha y la hora tampoco.\n"
    "Si el único número largo que ves es un CVU, entonces el comprobante no "
    "muestra el número de operación: devolvé la cadena vacía.\n"
    "\n"
    "En `numero_operacion` va SOLO el número, sin puntos, espacios ni "
    "guiones. Si no estás seguro de algún dígito, devolvé la cadena vacía y "
    "decí en `nota` qué pasó. Prefiero mil veces que me digas que no se lee a "
    "que completes un dígito a ojo: un número equivocado hace que al cliente "
    "le rechacemos un pago que hizo bien.\n"
    "\n"
    "Si la imagen no es un comprobante (una foto cualquiera, una captura de "
    "otra cosa), poné `es_comprobante` en false y contá en `nota` qué es."
)


class LectorNoDisponible(Exception):
    """No hay con qué leer la imagen (falta la clave, o la API falló).

    El bot lo trata como "pedile el número escrito": el camino de tipear el
    número sigue existiendo entero, así que quedarse sin lector es una
    molestia, no una funcionalidad caída.
    """


class Lectura:
    """Qué salió de mirar la imagen.

    `numero` viene con solo dígitos, listo para verificar. Si es None, en
    `motivo` está por qué, y `nota` trae lo que el modelo vio (va al log, no
    al cliente: puede decir cualquier cosa).
    """

    def __init__(self, numero=None, motivo=None, nota=None):
        self.numero = numero
        self.motivo = motivo
        self.nota = nota

    @property
    def ok(self):
        return self.numero is not None

    def __repr__(self):
        return f"Lectura(numero={self.numero}, motivo={self.motivo})"


def _cliente():
    """Se arma recién cuando hace falta, no al importar el módulo.

    Importar este archivo no puede depender de que la clave esté cargada: de
    él depende el bot entero. Una clave faltante
    tiene que apagar la lectura de capturas, no el bot.
    """
    if not ANTHROPIC_API_KEY:
        raise LectorNoDisponible("falta ANTHROPIC_API_KEY")

    try:
        import anthropic
    except ImportError as e:
        raise LectorNoDisponible(f"falta la librería anthropic: {e}")

    return anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)


def leer_numero_operacion(imagen, mime, cliente=None):
    """Mira la imagen y devuelve una Lectura.

    `cliente` existe para poder probar esto sin red ni clave: cualquier objeto
    con .messages.create(...) sirve.
    """
    if len(imagen) > MAX_BYTES_COMPROBANTE:
        return Lectura(motivo=ILEGIBLE, nota=f"la imagen pesa {len(imagen)} bytes")

    if cliente is None:
        cliente = _cliente()

    try:
        respuesta = cliente.messages.create(
            model=MODELO_LECTOR,
            max_tokens=4000,
            # Transcribir lo que dice una pantalla no es un problema de
            # razonamiento, es mirar bien. En esfuerzo alto el modelo piensa
            # de más y, como pensar cuenta como salida, se puede comer el
            # presupuesto antes de escribir el JSON y la lectura muere
            # truncada.
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": ESQUEMA},
            },
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": mime,
                            "data": base64.standard_b64encode(imagen).decode("ascii"),
                        },
                    },
                    {"type": "text", "text": INSTRUCCION},
                ],
            }],
        )
    except Exception as e:
        # Cualquier cosa que pase del otro lado (red, 429, 500, clave
        # vencida) es lo mismo para el cliente: no se pudo leer ahora.
        log(f"Error leyendo el comprobante con {MODELO_LECTOR}: {type(e).__name__}: {e}")
        raise LectorNoDisponible(str(e))

    return _interpretar(respuesta)


def _interpretar(respuesta):
    """Saca el número de la respuesta del modelo, o dice por qué no hay."""
    # Una negativa del clasificador llega con HTTP 200: hay que mirar
    # stop_reason antes que el contenido.
    stop = getattr(respuesta, "stop_reason", None)
    if stop == "refusal":
        log("El lector no quiso leer la imagen (stop_reason=refusal)")
        return Lectura(motivo=NO_ES_COMPROBANTE, nota="el modelo no quiso leer la imagen")
    if stop == "max_tokens":
        log("La lectura del comprobante se cortó por max_tokens")
        return Lectura(motivo=ERROR_LECTOR, nota="la respuesta se cortó")

    datos = _json_de(respuesta)
    if datos is None:
        return Lectura(motivo=ERROR_LECTOR, nota="la respuesta no traía JSON")

    nota = (datos.get("nota") or "").strip()

    if not datos.get("es_comprobante"):
        return Lectura(motivo=NO_ES_COMPROBANTE, nota=nota)

    numero = "".join(c for c in str(datos.get("numero_operacion") or "") if c.isdigit())
    if not numero:
        return Lectura(motivo=ILEGIBLE, nota=nota)

    return Lectura(numero=numero, nota=nota)


def _json_de(respuesta):
    """El JSON del primer bloque de texto, o None.

    Se recorre el contenido en vez de agarrar content[0]: con pensamiento
    activado el primer bloque puede ser uno de thinking, y ahí no hay JSON.
    """
    import json

    for bloque in getattr(respuesta, "content", None) or []:
        if getattr(bloque, "type", None) != "text":
            continue
        try:
            return json.loads(bloque.text)
        except (ValueError, TypeError) as e:
            log(f"La lectura del comprobante no era JSON válido: {e}")
            return None

    return None
