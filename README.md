# Verificación de pagos por transferencia

[![tests](https://github.com/TomasMasia/verificacion-pagos/actions/workflows/tests.yml/badge.svg)](https://github.com/TomasMasia/verificacion-pagos/actions/workflows/tests.yml)

Es una muestra del código de un sistema de reservas de canchas de fútbol por WhatsApp. El sistema completo es privado. Acá está la parte que más trabajo llevó: **cómo confirmar que un cliente pagó la seña sin creerle a su palabra.**

Caso de estudio completo: [tomasmasia.github.io](https://tomasmasia.github.io)

## El problema

El cliente reserva un turno, transfiere la seña al alias del dueño y manda por WhatsApp el comprobante. Pero una captura de pantalla se falsifica en dos minutos, alguien puede mandar el comprobante de una transferencia vieja, y otro puede transferir de menos o a otra cuenta.

## La solución

El número de operación del comprobante **es** el id del pago en Mercado Pago. Entonces no se le cree ni al cliente ni a la imagen: se consulta la API de Mercado Pago y la reserva se confirma solo si el pago pasa ocho chequeos, en este orden.

| # | Chequeo | ¿Consulta la red? | Si falla |
|---|---|---|---|
| 1 | Quedan intentos para este cliente | No | No gasta intento |
| 2 | El número tiene formato de operación real | No | No gasta intento |
| 3 | El pago existe | Sí | Cancela la reserva |
| 4 | Está aprobado | — | Cancela la reserva |
| 5 | Entró a la cuenta del dueño | Sí (una vez, cacheado) | Cancela la reserva |
| 6 | El monto coincide con la seña, en pesos | — | Cancela la reserva |
| 7 | La fecha está dentro del plazo de la reserva | — | Cancela la reserva |
| 8 | No se usó para confirmar otra reserva | Base de datos | Cancela la reserva |

Algunas decisiones que importan:

- **Los chequeos baratos van primero.** Un mensaje como "a las 20hs" no dispara una consulta a la API ni le gasta un intento al cliente.
- **Una falla de red no es culpa del cliente.** `ErrorMercadoPago` se distingue de "el pago no existe": el cliente puede reintentar sin perder nada.
- **La cuenta propia se pide recién cuando hace falta** (paso 5). Si se pidiera antes y fallara, el cliente recibiría "no pude verificar" en vez del motivo real.
- **El dinero se compara con `Decimal`**, pasando el float de la API por `str` para no arrastrar errores de redondeo.
- **Las fechas se normalizan a hora de Argentina.** Mercado Pago no siempre manda `-03:00`.

## Leer el comprobante con IA, sin confiar en la IA

Para que el cliente no tenga que tipear doce dígitos, puede mandar la foto del comprobante. Un modelo de Claude extrae **solo** el número de operación ([`lector_comprobante.py`](verificacion/lector_comprobante.py)).

Ese número entra por el mismo embudo de ocho chequeos que uno escrito a mano. Por eso un error de lectura o una captura falsa no confirman nada: lo que vale es lo que diga Mercado Pago. Esto permite usar el modelo más chico y barato. Si la lectura falla por cualquier motivo, el cliente siempre puede escribir el número.

## Estructura

```
verificacion/
  verificacion_pago.py    los ocho chequeos y los motivos de rechazo
  mercadopago.py          consultas de solo lectura a la API de Mercado Pago
  lector_comprobante.py   lectura del número de operación con Claude
tests/                    38 tests, sin red ni base de datos
```

`verificar_codigo` recibe la pasarela de pagos y la consulta de "código ya usado" como parámetros. En producción son la API de Mercado Pago y la base de datos; en los tests, dobles que además cuentan cuántas veces se los llamó, para poder afirmar que un chequeo **no** fue a la red.

## Correr los tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Todos los datos de los tests son inventados.
