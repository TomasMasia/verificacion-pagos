"""Tests de la verificación de números de operación.

La API de Mercado Pago se reemplaza por una pasarela falsa y la consulta de
"código ya usado" por una función fija, así que corren sin red y en
milisegundos:

    python -m pytest
"""
from datetime import datetime, timedelta

from verificacion.mercadopago import ErrorMercadoPago
from verificacion.verificacion_pago import (
    CANCELAN_LA_RESERVA,
    GRACIA_RELOJ,
    Motivo,
    parece_un_codigo,
    verificar_codigo,
)

MAX_INTENTOS_CODIGO_PAGO = 3

# Datos inventados.
CUENTA_DEL_DUENO = "1000000001"
CODIGO_VALIDO = "123456789012"
SENIA = 100


class PasarelaFalsa:
    """Reemplaza a Mercado Pago: devuelve lo que se le configure y cuenta
    cuántas veces la consultaron, para poder afirmar que un chequeo NO llamó a
    la red."""

    def __init__(self, pago=None, cuenta=CUENTA_DEL_DUENO, explota_pago=False,
                 explota_cuenta=False):
        self._pago = pago
        self._cuenta = cuenta
        self._explota_pago = explota_pago
        self._explota_cuenta = explota_cuenta
        self.consultas_pago = 0
        self.consultas_cuenta = 0

    def obtener_pago(self, id_pago):
        self.consultas_pago += 1
        if self._explota_pago:
            raise ErrorMercadoPago("se cayó la red")
        return self._pago

    def obtener_cuenta_propia(self):
        self.consultas_cuenta += 1
        if self._explota_cuenta:
            raise ErrorMercadoPago("se cayó la red")
        return self._cuenta


def pago(**cambios):
    """Un pago aprobado y correcto, al que cada test le rompe una sola cosa."""
    base = {
        "id": CODIGO_VALIDO,
        "status": "approved",
        "collector_id": int(CUENTA_DEL_DUENO),
        "transaction_amount": 100.0,
        "currency_id": "ARS",
        "date_approved": datetime.now().isoformat() + "-03:00",
    }
    base.update(cambios)
    return base


def verificar(pasarela, texto=CODIGO_VALIDO, senia=SENIA, creada_en=None,
              intentos=0, id_reserva=None, vence_en=None, ya_usado=False):
    """`ya_usado` es lo que contesta la consulta de "código ya usado" (paso 8)."""
    if creada_en is None:
        creada_en = datetime.now() - timedelta(minutes=2)

    return verificar_codigo(
        texto, senia, creada_en, intentos, MAX_INTENTOS_CODIGO_PAGO,
        codigo_ya_usado=lambda codigo, excepto_reserva=None: ya_usado,
        id_reserva=id_reserva, pasarela=pasarela, vence_en=vence_en,
    )


# ---------------------------------------------------------------------------
# Un test por motivo de rechazo
# ---------------------------------------------------------------------------

def test_codigo_correcto_pasa():
    r = verificar(PasarelaFalsa(pago=pago()))
    assert r.ok, r.motivo
    assert r.codigo == CODIGO_VALIDO


def test_codigo_inexistente():
    r = verificar(PasarelaFalsa(pago=None))
    assert not r.ok and r.motivo == Motivo.NO_ENCONTRADO
    assert r.gasta_intento


def test_pago_no_aprobado():
    r = verificar(PasarelaFalsa(pago=pago(status="pending")))
    assert not r.ok and r.motivo == Motivo.NO_APROBADO


def test_pago_a_otra_cuenta():
    r = verificar(PasarelaFalsa(pago=pago(collector_id=999999999)))
    assert not r.ok and r.motivo == Motivo.CUENTA_INCORRECTA


def test_monto_de_menos():
    r = verificar(PasarelaFalsa(pago=pago(transaction_amount=50.0)))
    assert not r.ok and r.motivo == Motivo.MONTO_INCORRECTO


def test_monto_de_mas_tampoco_pasa():
    """Un monto mayor tampoco sirve: si transfirió de más, hay que hablarlo,
    no confirmar en silencio algo que después va a haber que devolver."""
    r = verificar(PasarelaFalsa(pago=pago(transaction_amount=500.0)))
    assert not r.ok and r.motivo == Motivo.MONTO_INCORRECTO


def test_moneda_que_no_es_pesos():
    r = verificar(PasarelaFalsa(pago=pago(currency_id="USD")))
    assert not r.ok and r.motivo == Motivo.MONTO_INCORRECTO


def test_comprobante_viejo():
    """Una transferencia de ayer no puede confirmar una reserva de hoy."""
    ayer = (datetime.now() - timedelta(days=1)).isoformat() + "-03:00"
    r = verificar(PasarelaFalsa(pago=pago(date_approved=ayer)))
    assert not r.ok and r.motivo == Motivo.COMPROBANTE_VIEJO


def test_pago_despues_del_vencimiento():
    """Un pago hecho después de reserva_fecha_limite_pago no confirma: a esa
    altura el horario ya pudo haberse liberado para otro."""
    vence_en = datetime.now() - timedelta(minutes=1)
    r = verificar(PasarelaFalsa(pago=pago()), vence_en=vence_en)
    assert not r.ok and r.motivo == Motivo.FUERA_DE_PLAZO


def test_pago_antes_del_vencimiento_pasa():
    vence_en = datetime.now() + timedelta(minutes=10)
    r = verificar(PasarelaFalsa(pago=pago()), vence_en=vence_en)
    assert r.ok, r.motivo


def test_vencimiento_con_otro_offset_no_rompe():
    """Mercado Pago puede mandar la fecha en UTC: se compara igual en hora
    de Argentina contra el vencimiento de la base."""
    from verificacion.mercadopago import ARGENTINA_TZ
    from datetime import timezone

    ahora_arg = datetime.now(ARGENTINA_TZ)
    en_utc = ahora_arg.astimezone(timezone.utc).isoformat()
    vence_en = ahora_arg.replace(tzinfo=None) + timedelta(minutes=5)
    r = verificar(PasarelaFalsa(pago=pago(date_approved=en_utc)),
                  creada_en=vence_en - timedelta(minutes=15), vence_en=vence_en)
    assert r.ok, r.motivo


def test_que_rechazos_cancelan_la_reserva():
    """Los rechazos que dicen algo del pago (no existe, no está aprobado, fue
    a otra cuenta, el monto o la fecha no coinciden) cancelan. Una falla nuestra o un mensaje que no era un número, no:
    el cliente puede volver a mandarlo."""
    cancelan = [
        verificar(PasarelaFalsa(pago=None)),
        verificar(PasarelaFalsa(pago=pago(status="pending"))),
        verificar(PasarelaFalsa(pago=pago(collector_id=1))),
        verificar(PasarelaFalsa(pago=pago(transaction_amount=50.0))),
        verificar(PasarelaFalsa(pago=pago()), vence_en=datetime.now() - timedelta(minutes=1)),
    ]
    for r in cancelan:
        assert r.cancela_la_reserva, f"{r.motivo} tenía que cancelar la reserva"

    no_cancelan = [
        verificar(PasarelaFalsa(explota_pago=True)),
        verificar(PasarelaFalsa(pago=pago()), texto="20hs"),
    ]
    for r in no_cancelan:
        assert not r.cancela_la_reserva, f"{r.motivo} no tenía que cancelar la reserva"


def test_pago_apenas_anterior_a_la_reserva_se_acepta():
    """Dentro de la gracia por desfasaje de reloj sí entra: si no, un pago
    hecho segundos antes de que la reserva quedara registrada se rechazaría."""
    creada_en = datetime.now()
    apenas_antes = (creada_en - GRACIA_RELOJ + timedelta(minutes=1)).isoformat() + "-03:00"
    r = verificar(PasarelaFalsa(pago=pago(date_approved=apenas_antes)), creada_en=creada_en)
    assert r.ok, r.motivo


def test_fecha_con_otro_offset_no_rompe():
    """Mercado Pago no siempre manda -03:00 aunque el pago sea argentino.
    Comparar una fecha con zona contra una sin zona tira TypeError; esto
    verifica que se normalicen antes."""
    en_utc = (datetime.now() + timedelta(hours=3)).isoformat() + "+00:00"
    r = verificar(PasarelaFalsa(pago=pago(date_approved=en_utc)))
    assert r.ok, r.motivo


def test_error_de_red_no_gasta_intento():
    r = verificar(PasarelaFalsa(explota_pago=True))
    assert not r.ok and r.motivo == Motivo.ERROR_API
    assert not r.gasta_intento


def test_error_al_pedir_la_cuenta_propia_no_se_confunde_con_otro_motivo():
    """Si falla /users/me, el motivo tiene que ser el error de API y no
    'cuenta incorrecta': son cosas distintas y el cliente recibe mensajes
    distintos."""
    r = verificar(PasarelaFalsa(pago=pago(), explota_cuenta=True))
    assert not r.ok and r.motivo == Motivo.ERROR_API


# ---------------------------------------------------------------------------
# Regresiones de bugs encontrados en el camino
# ---------------------------------------------------------------------------

def test_un_numero_corto_no_gasta_intento_ni_llama_a_la_api():
    """Un cliente escribiendo "20hs" o "2" mientras espera para pagar no puede
    quedarse sin intentos por eso, ni disparar una consulta a Mercado Pago."""
    pasarela = PasarelaFalsa(pago=pago())
    r = verificar(pasarela, texto="a las 20hs")
    assert not r.ok and r.motivo == Motivo.FORMATO_INVALIDO
    assert not r.gasta_intento
    assert pasarela.consultas_pago == 0, "no tendría que haber consultado la API"


def test_una_vez_en_el_limite_no_se_sigue_sumando():
    """Llegado al tope, cada mensaje siguiente ya está rechazado de antemano:
    si contara como intento, el contador crecería sin techo mientras el
    cliente siga escribiendo."""
    pasarela = PasarelaFalsa(pago=pago())
    r = verificar(pasarela, intentos=MAX_INTENTOS_CODIGO_PAGO)
    assert not r.ok and r.motivo == Motivo.LIMITE_INTENTOS
    assert not r.gasta_intento
    assert pasarela.consultas_pago == 0, "no tendría que haber consultado la API"


def test_la_cuenta_propia_se_pide_recien_cuando_hace_falta():
    """Para un pago no aprobado no hace falta saber a qué cuenta entró: esa
    consulta es un viaje de más y, si falla, atribuye mal el rechazo."""
    pasarela = PasarelaFalsa(pago=pago(status="rejected"))
    verificar(pasarela)
    assert pasarela.consultas_cuenta == 0


def test_collector_anidado_tambien_se_reconoce():
    """Según el endpoint, la cuenta que cobró viene como collector_id o
    anidada en collector.id."""
    p = pago()
    del p["collector_id"]
    p["collector"] = {"id": int(CUENTA_DEL_DUENO)}
    r = verificar(PasarelaFalsa(pago=p))
    assert r.ok, r.motivo


def test_parece_un_codigo():
    assert parece_un_codigo("123456789012")
    assert parece_un_codigo("Operación: 1234 5678 9012")
    assert not parece_un_codigo("2")
    assert not parece_un_codigo("hola")
    assert not parece_un_codigo("")


def test_codigo_ya_usado_se_rechaza_y_cancela():
    r = verificar(PasarelaFalsa(pago=pago()), ya_usado=True)
    assert not r.ok and r.motivo == Motivo.CODIGO_YA_USADO, r
    assert r.cancela_la_reserva


def test_la_consulta_de_codigo_usado_recibe_la_reserva_propia():
    """Al reintentar la misma reserva, su propio código no cuenta como usado."""
    vistos = []

    def ya_usado(codigo, excepto_reserva=None):
        vistos.append((codigo, excepto_reserva))
        return False

    r = verificar_codigo(
        CODIGO_VALIDO, SENIA, datetime.now() - timedelta(minutes=2), 0,
        MAX_INTENTOS_CODIGO_PAGO, codigo_ya_usado=ya_usado, id_reserva=42,
        pasarela=PasarelaFalsa(pago=pago()),
    )
    assert r.ok, r.motivo
    assert vistos == [(CODIGO_VALIDO, 42)]
