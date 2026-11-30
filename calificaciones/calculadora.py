from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Mapping

ESCALA_8 = Decimal('0.00000001')
UNO = Decimal('1.00000000')
CERO = Decimal('0.00000000')
COLUMNAS_DJ1948 = tuple(range(8, 38))
COLUMNAS_BASE_8_19 = tuple(range(8, 20))


class ErrorCalculoTributario(ValueError):
    pass


def parsear_monto(valor_crudo: str | int | Decimal | None, nombre_campo: str = 'monto') -> Decimal:
    if isinstance(valor_crudo, (float, bool)):
        raise ErrorCalculoTributario(f'{nombre_campo}: tipo inválido (no se permite float ni booleano).')
    if valor_crudo is None:
        return Decimal('0.00')
    texto = str(valor_crudo).strip().replace(',', '.')
    if texto == '':
        return Decimal('0.00')
    try:
        dec = Decimal(texto)
    except InvalidOperation as exc:
        raise ErrorCalculoTributario(f'{nombre_campo}: "{valor_crudo}" no es un número válido.') from exc
    if not dec.is_finite():
        raise ErrorCalculoTributario(f'{nombre_campo}: valor no finito no permitido.')
    if dec < Decimal('0'):
        raise ErrorCalculoTributario(f'{nombre_campo}: no puede ser negativo ({valor_crudo}).')
    exp = dec.as_tuple().exponent
    if isinstance(exp, int) and exp < -2:
        raise ErrorCalculoTributario(f'{nombre_campo}: máximo 2 decimales permitidos en montos ({valor_crudo}).')
    return dec.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def parsear_factor(valor_crudo: str | Decimal | None, col: int) -> Decimal:
    if isinstance(valor_crudo, (float, bool)):
        raise ErrorCalculoTributario(f'c{col}: no se permite float en factores.')
    if valor_crudo is None or str(valor_crudo).strip() == '':
        return CERO
    texto = str(valor_crudo).strip().replace(',', '.')
    try:
        dec = Decimal(texto)
    except InvalidOperation as exc:
        raise ErrorCalculoTributario(f'c{col}: "{valor_crudo}" no es un factor numérico válido.') from exc
    if not dec.is_finite():
        raise ErrorCalculoTributario(f'c{col}: valor no finito.')
    exp = dec.as_tuple().exponent
    if isinstance(exp, int) and exp < -8:
        raise ErrorCalculoTributario(
            f'c{col}: el factor "{valor_crudo}" tiene más de 8 decimales.'
        )
    if dec < CERO:
        raise ErrorCalculoTributario(f'c{col}: el factor no puede ser negativo ({valor_crudo}).')
    if 8 <= col <= 19 and dec > UNO:
        raise ErrorCalculoTributario(f'c{col}: los factores de columnas 8 a 19 deben estar entre 0 y 1.')
    return dec.quantize(ESCALA_8, rounding=ROUND_HALF_UP)


def suma_factores_8_a_19(factores: Mapping[int, Decimal]) -> Decimal:
    return sum((factores.get(c, CERO) for c in COLUMNAS_BASE_8_19), start=CERO).quantize(ESCALA_8)


def validar_factores(factores: Mapping[int, Decimal]) -> dict[int, Decimal]:
    limpios: dict[int, Decimal] = {}
    for col in COLUMNAS_DJ1948:
        limpios[col] = parsear_factor(factores.get(col, CERO), col)
    suma = suma_factores_8_a_19(limpios)
    if suma > UNO:
        suma_str = str(suma).replace('.', ',')
        raise ErrorCalculoTributario(
            f'La suma de los factores de las columnas 8 a 19 es {suma_str} y no puede superar 1,00000000.'
        )
    return limpios


def calcular_factores_desde_montos(
    montos_crudos: Mapping[int, str | int | Decimal | None],
    validar_suma_estricta: bool = True,
    ajustar_residuo_redondeo: bool = True,
) -> tuple[dict[int, Decimal], dict[int, Decimal], Decimal]:
    montos: dict[int, Decimal] = {}
    for col in COLUMNAS_DJ1948:
        montos[col] = parsear_monto(montos_crudos.get(col, Decimal('0')), nombre_campo=f'c{col}')

    denominador = sum((montos[c] for c in COLUMNAS_BASE_8_19), start=Decimal('0.00'))
    if denominador <= Decimal('0.00'):
        raise ErrorCalculoTributario(
            'La suma de los montos de las columnas 8 a 19 es 0; debe existir al menos un monto mayor a 0.'
        )

    factores: dict[int, Decimal] = {}
    for col in COLUMNAS_DJ1948:
        factores[col] = (montos[col] / denominador).quantize(ESCALA_8, rounding=ROUND_HALF_UP)

    if ajustar_residuo_redondeo:
        suma_base = suma_factores_8_a_19(factores)
        if suma_base > UNO:
            exceso = (suma_base - UNO).quantize(ESCALA_8)
            col_mayor = max(COLUMNAS_BASE_8_19, key=lambda c: (factores[c], -c))
            factores[col_mayor] = (factores[col_mayor] - exceso).quantize(ESCALA_8)

    if validar_suma_estricta:
        validar_factores(factores)

    return montos, factores, denominador
