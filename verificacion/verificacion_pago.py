"""Verificación del número de operación que manda el cliente.

Cuando el dueño cobra por transferencia, el cliente transfiere a su alias y
después escribe por WhatsApp el número de operación del comprobante. Este
módulo es lo que hace que eso sea seguro: **nunca se le cree al cliente**. El
número se verifica contra la API real de Mercado Pago, y solo se confirma la
reserva si pasa todos los chequeos, en este orden, cortando en el primero que
falla:

  1. No haber agotado los intentos (salida temprana, sin gastar una consulta).
  2. Formato: suficientes dígitos como para ser un id real de Mercado Pago.
  3. El pago existe.
  4. Está aprobado.
  5. Entró a la cuenta del dueño y no a otra.
  6. El monto coincide con la seña que se le pidió.
  7. La fecha del pago está dentro del plazo: no es un comprobante viejo, de
     antes de que existiera esta reserva, ni un pago hecho después de que
     venciera (reserva_fecha_limite_pago).
  8. No se usó ya para confirmar otra reserva.

Cualquiera de los chequeos 3 a 8 que falle cancela la reserva (ver
CANCELAN_LA_RESERVA): el cliente tiene una sola oportunidad de mandar el
comprobante correcto, y si pagó bien y algo no cierra, el reclamo lo resuelve
el dueño.

El orden no es casual. Los chequeos que no cuestan una llamada a la red van
primero, y la consulta de "cuál es mi propia cuenta" se hace recién cuando de
verdad hace falta (paso 5): pedirla antes significaba que, si esa consulta
fallaba, al cliente le llegaba "no pude verificar el pago" en vez del motivo
real ("ese pago todavía no está aprobado").

Dos motivos de rechazo NO gastan intento: el formato inválido (alguien
escribiendo "a las 20hs" mientras espera no debería quedarse sin intentos) y
el error transitorio de la API (no es culpa del cliente). Tampoco lo gasta
haber llegado ya al límite: si no, cada mensaje posterior seguiría sumando al
contador para siempre.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from verificacion import mercadopago as mercadopago_service
from verificacion.mercadopago import ARGENTINA_TZ, ErrorMercadoPago

# Los ids de pago de Mercado Pago tienen 11-12 dígitos. Se pide bastante menos
# para no rechazar un formato nuevo, pero lo suficiente como para que un
# número suelto en medio de una charla ("2", "20hs", "3 horas") no dispare una
# consulta a la API ni gaste un intento.
LARGO_MINIMO_CODIGO = 6

# Margen para el desfasaje de reloj entre Mercado Pago y la base. Sin esto, un
# pago hecho segundos antes de que la reserva quedara registrada se rechazaría
# como "comprobante viejo".
GRACIA_RELOJ = timedelta(minutes=5)


class Motivo:
    FORMATO_INVALIDO = "FORMATO_INVALIDO"
    LIMITE_INTENTOS = "LIMITE_INTENTOS"
    NO_ENCONTRADO = "NO_ENCONTRADO"
    ERROR_API = "ERROR_API"
    NO_APROBADO = "NO_APROBADO"
    CUENTA_INCORRECTA = "CUENTA_INCORRECTA"
    MONTO_INCORRECTO = "MONTO_INCORRECTO"
    COMPROBANTE_VIEJO = "COMPROBANTE_VIEJO"
    FUERA_DE_PLAZO = "FUERA_DE_PLAZO"
    CODIGO_YA_USADO = "CODIGO_YA_USADO"


NO_CUENTAN_COMO_INTENTO = frozenset({
    Motivo.FORMATO_INVALIDO,
    Motivo.ERROR_API,
    Motivo.LIMITE_INTENTOS,
})

# Los rechazos que dicen algo del PAGO -- no existe, no llegó a esta cuenta,
# el monto o la fecha no coinciden, ya se usó -- y que por eso cancelan la
# reserva. Los demás no son culpa del cliente o no llegaron a mirar el pago, y
# lo dejan mandar el comprobante de nuevo.
CANCELAN_LA_RESERVA = frozenset({
    Motivo.NO_ENCONTRADO,
    Motivo.NO_APROBADO,
    Motivo.CUENTA_INCORRECTA,
    Motivo.MONTO_INCORRECTO,
    Motivo.COMPROBANTE_VIEJO,
    Motivo.FUERA_DE_PLAZO,
    Motivo.CODIGO_YA_USADO,
})


class Resultado:
    """Qué pasó con un número de operación.

    `codigo` es el número ya limpio (solo dígitos), para que quien confirme
    guarde exactamente lo que se verificó y no el texto crudo del mensaje.
    """

    def __init__(self, ok, motivo=None, codigo=None, monto=None):
        self.ok = ok
        self.motivo = motivo
        self.codigo = codigo
        # Lo que Mercado Pago dice que entro de verdad. Se guarda con la
        # reserva porque, si despues hay que devolver esta sena, el dueno la
        # transfiere a mano y necesita el monto confirmado por Mercado Pago, no
        # el que se le habia pedido al cliente.
        self.monto = monto

    @property
    def gasta_intento(self):
        """Si este rechazo le descuenta un intento al cliente.

        Se deduce del motivo en vez de pasarse a mano en cada rechazo: la
        regla de "cuáles no cuentan" ya vive en NO_CUENTAN_COMO_INTENTO, y
        tenerla escrita también en cada return era la forma segura de que un
        motivo nuevo se olvidara de marcarla (o de que las dos versiones se
        contradijeran).
        """
        return self.motivo is not None and self.motivo not in NO_CUENTAN_COMO_INTENTO

    @property
    def cancela_la_reserva(self):
        return self.motivo in CANCELAN_LA_RESERVA

    def __repr__(self):
        return f"Resultado(ok={self.ok}, motivo={self.motivo}, codigo={self.codigo})"


def solo_digitos(texto):
    return "".join(c for c in (texto or "") if c.isdigit())


def parece_un_codigo(texto):
    """Si vale la pena tratar este mensaje como un intento de pago.

    Se usa antes de entrar a verificar, para poder distinguir "el cliente está
    mandando su comprobante" de "el cliente está escribiendo cualquier otra
    cosa" sin gastarle un intento ni consultar la red.
    """
    return len(solo_digitos(texto)) >= LARGO_MINIMO_CODIGO


def verificar_codigo(texto_crudo, senia_esperada, creada_en, intentos_usados,
                     max_intentos, codigo_ya_usado, id_reserva=None,
                     pasarela=None, vence_en=None):
    """Corre los ocho chequeos. No confirma nada: eso es responsabilidad de
    quien llama.

    `codigo_ya_usado(codigo, excepto_reserva)` responde si ese número de
    operación ya confirmó otra reserva (paso 8). En el sistema real es una
    consulta a la base, respaldada por un índice único.

    `vence_en` es reserva_fecha_limite_pago: un pago aprobado después de esa
    hora no confirma la reserva. Sin él no se controla ese límite.

    `pasarela` existe para poder probar esto sin red: cualquier objeto con
    obtener_pago(id) y obtener_cuenta_propia() sirve.
    """
    if pasarela is None:
        pasarela = mercadopago_service

    if intentos_usados >= max_intentos:
        return Resultado(False, Motivo.LIMITE_INTENTOS)

    codigo = solo_digitos(texto_crudo)
    if len(codigo) < LARGO_MINIMO_CODIGO:
        return Resultado(False, Motivo.FORMATO_INVALIDO)

    try:
        pago = pasarela.obtener_pago(codigo)
    except ErrorMercadoPago:
        return Resultado(False, Motivo.ERROR_API, codigo)

    if pago is None:
        return Resultado(False, Motivo.NO_ENCONTRADO, codigo)

    if pago.get("status") != "approved":
        return Resultado(False, Motivo.NO_APROBADO, codigo)

    # Recién acá hace falta saber cuál es la cuenta propia: pedirla para un
    # pago que igual se iba a rechazar por no estar aprobado es una consulta
    # de más, y encima confundía el motivo del rechazo si esa consulta fallaba.
    try:
        cuenta_propia = pasarela.obtener_cuenta_propia()
    except ErrorMercadoPago:
        return Resultado(False, Motivo.ERROR_API, codigo)

    if not _entro_a_la_cuenta_correcta(pago, cuenta_propia):
        return Resultado(False, Motivo.CUENTA_INCORRECTA, codigo)

    if not _monto_correcto(pago, senia_esperada):
        return Resultado(False, Motivo.MONTO_INCORRECTO, codigo)

    if not _es_de_esta_reserva(pago, creada_en):
        return Resultado(False, Motivo.COMPROBANTE_VIEJO, codigo)

    if vence_en is not None and not _pagado_a_tiempo(pago, vence_en):
        return Resultado(False, Motivo.FUERA_DE_PLAZO, codigo)

    if codigo_ya_usado(codigo, excepto_reserva=id_reserva):
        return Resultado(False, Motivo.CODIGO_YA_USADO, codigo)

    return Resultado(True, None, codigo, monto=_monto_del_pago(pago))


def _monto_del_pago(pago):
    """El importe del pago, como Decimal. Devuelve None si viniera ilegible:
    no confirmar por eso seria peor, el resto de los chequeos ya paso."""
    try:
        return Decimal(str(pago.get("transaction_amount")))
    except (InvalidOperation, TypeError):
        return None


def _entro_a_la_cuenta_correcta(pago, cuenta_propia):
    """Que la plata haya entrado a la cuenta del dueño.

    Es el único chequeo que protege contra un alias mal cargado: no hay ninguna
    API que permita confirmar de antemano que un alias pertenece a una cuenta.
    Si el alias que se le muestra al cliente es de otra cuenta, esto rechaza
    todos los pagos -- molesto, pero infinitamente mejor que dar por buena
    plata que en realidad se fue a otro lado.
    """
    if not cuenta_propia:
        return False

    collector = pago.get("collector_id")
    if collector is None:
        collector = (pago.get("collector") or {}).get("id")

    return collector is not None and str(collector) == str(cuenta_propia)


def _monto_correcto(pago, senia_esperada):
    """Que haya transferido lo que se le pidió, ni más ni menos.

    transaction_amount viene como float en el JSON de Mercado Pago; se pasa por
    Decimal(str(...)) y no directo a Decimal(float) para no arrastrar el
    redondeo binario del float a una comparación de plata.
    """
    if pago.get("currency_id") != "ARS":
        return False

    try:
        monto = Decimal(str(pago.get("transaction_amount", "0")))
        esperado = Decimal(str(senia_esperada))
    except (InvalidOperation, TypeError):
        return False

    return monto == esperado


def _fecha_del_pago(pago):
    """Cuándo se aprobó el pago, en hora de Argentina y sin zona horaria
    (como las fechas de la base), o None si no viene o no se entiende."""
    crudo = pago.get("date_approved") or pago.get("date_created")
    if not crudo:
        return None

    try:
        from datetime import datetime
        aprobado = datetime.fromisoformat(crudo)
    except (ValueError, TypeError):
        return None

    # date_approved viene con offset propio (no necesariamente -03:00, aunque
    # el pago se haya hecho en Argentina), y la fecha de la reserva sale de la
    # base sin zona horaria, en hora de Argentina. Comparar una contra la otra
    # sin normalizar tira TypeError.
    if aprobado.tzinfo is not None:
        aprobado = aprobado.astimezone(ARGENTINA_TZ).replace(tzinfo=None)

    return aprobado


def _es_de_esta_reserva(pago, creada_en):
    """Que el comprobante no sea de antes de que existiera esta reserva.

    Sin esto, alguien podría reservar y mandar el número de una transferencia
    vieja que ya usó para otra cosa (o de un pago cualquiera que le hizo al
    dueño el mes pasado).
    """
    aprobado = _fecha_del_pago(pago)
    if aprobado is None or creada_en is None:
        return False

    return aprobado >= creada_en - GRACIA_RELOJ


def _pagado_a_tiempo(pago, vence_en):
    """Que el pago se haya hecho antes de que venciera el plazo de la reserva.

    Sin margen, a diferencia del chequeo de arriba: el plazo es lo que se le
    anunció al cliente, y pasado ese momento el horario ya pudo haberse
    liberado para otro.
    """
    aprobado = _fecha_del_pago(pago)
    return aprobado is not None and aprobado <= vence_en
