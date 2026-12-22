"""Consultas de solo lectura a Mercado Pago, para verificar un pago.

El cliente transfiere al alias del dueño y manda su comprobante por
WhatsApp. El número de operación de ese comprobante ES el id del pago en
Mercado Pago, así que se puede verificar contra la API en vez de creerle
al cliente: una captura de pantalla se falsifica en dos minutos.

Este módulo no cobra nada ni crea nada del lado de Mercado Pago. Solo
pregunta. El cobro con link de Checkout Pro (preferencias, webhooks,
páginas de retorno) se sacó del proyecto: era un segundo método de pago
en paralelo, con su propio camino de confirmación, y el dueño cobra todo
por transferencia.
"""
import os
from datetime import timedelta, timezone

import requests

# Mercado Pago informa las fechas de un pago con el offset de donde se hizo,
# que no es necesariamente -03:00. Para compararlas contra las fechas de la
# base (que son hora de Argentina, sin zona) hay que normalizarlas a esta.
ARGENTINA_TZ = timezone(timedelta(hours=-3))


class ErrorMercadoPago(Exception):
    """La consulta a Mercado Pago falló por algo transitorio (red, 500, timeout).

    Se distingue a propósito de "el pago no existe": un pago inexistente es una
    respuesta legítima que significa que el código está mal, mientras que esto
    significa que no sabemos nada todavía y hay que pedirle al cliente que
    reintente -- sin gastarle un intento.
    """


# Timeout corto a propósito. El bot procesa cada mensaje de WhatsApp dentro del
# request HTTP, y el servidor atiende con pocos hilos: una consulta lenta acá
# no demora solo a este cliente, le ocupa un hilo a todos los demás.
TIMEOUT_CONSULTA = 8

_cuenta_propia = None


def _get(ruta):
    """GET autenticado a la API de Mercado Pago. Un problema de red se
    convierte en ErrorMercadoPago (transitorio: no gasta intento)."""
    try:
        return requests.get(
            f"https://api.mercadopago.com{ruta}",
            headers={"Authorization": f"Bearer {os.environ['MP_ACCESS_TOKEN']}"},
            timeout=TIMEOUT_CONSULTA,
        )
    except requests.RequestException as e:
        raise ErrorMercadoPago(str(e))


def obtener_pago(id_pago):
    """GET /v1/payments/{id}.

    Devuelve el pago, o None si Mercado Pago no tiene ninguno con ese id.

    OJO con el 404: significa "esta cuenta no participó de esa transacción",
    que no es lo mismo que "ese pago no existe en el mundo". Con el token de
    otra cuenta, un pago real perfectamente válido también da 404 y ni siquiera
    revela que existe. Por eso el token tiene que ser el de la cuenta del dueño
    -- la misma del alias donde transfiere el cliente.
    """
    respuesta = _get(f"/v1/payments/{id_pago}")

    if respuesta.status_code == 404:
        return None

    if respuesta.status_code != 200:
        raise ErrorMercadoPago(f"HTTP {respuesta.status_code}")

    try:
        return respuesta.json()
    except ValueError as e:
        raise ErrorMercadoPago(f"respuesta ilegible: {e}")


def obtener_cuenta_propia():
    """El id de la cuenta de Mercado Pago detrás del token (GET /users/me).

    Sirve para comprobar que la plata haya entrado a la cuenta del dueño y no a
    otra. Se cachea porque no cambia mientras el proceso esté vivo, y consultarla
    en cada verificación sería un viaje de ida y vuelta de más justo mientras el
    cliente espera.
    """
    global _cuenta_propia

    if _cuenta_propia is not None:
        return _cuenta_propia

    respuesta = _get("/users/me")

    if respuesta.status_code != 200:
        raise ErrorMercadoPago(f"HTTP {respuesta.status_code} al pedir la cuenta propia")

    try:
        _cuenta_propia = str(respuesta.json()["id"])
    except (ValueError, KeyError) as e:
        raise ErrorMercadoPago(f"respuesta ilegible: {e}")

    return _cuenta_propia
