from datetime import datetime
from decimal import Decimal

from django import forms

from .calculadora import ErrorCalculoTributario, parsear_factor, parsear_monto
from .models import MercadoChoices, OrigenChoices, TipoCargaChoices

PREFIJOS_FORMULA = ('=', '+', '-', '@')


def neutralizar_formula_texto(valor: str | None) -> str:
    if not valor:
        return ''
    limpio = valor.strip()
    if limpio and limpio.lstrip('\t\r\n ').startswith(PREFIJOS_FORMULA):
        return f"'{limpio}"
    return limpio


class FiltroMantenedorForm(forms.Form):
    mercado = forms.ChoiceField(
        required=False,
        choices=[('', 'Todos los mercados'), *MercadoChoices.choices],
        error_messages={'invalid_choice': 'Seleccione un mercado válido (ACN, CFI o FM).'},
    )
    origen = forms.ChoiceField(
        required=False,
        choices=[('', 'Todos los orígenes'), *OrigenChoices.choices],
        error_messages={'invalid_choice': 'Seleccione un origen válido (Corredor o Bolsa).'},
    )
    ejercicio = forms.IntegerField(
        required=False,
        min_value=2000,
        max_value=2100,
        error_messages={
            'invalid': 'El ejercicio debe ser un año numérico válido.',
            'min_value': 'El ejercicio debe estar entre 2000 y 2100.',
            'max_value': 'El ejercicio debe estar entre 2000 y 2100.',
        },
    )
    instrumento = forms.CharField(
        required=False,
        max_length=40,
    )

    def clean_instrumento(self) -> str:
        return (self.cleaned_data.get('instrumento') or '').strip()


class EventoPaso1Form(forms.Form):
    mercado = forms.ChoiceField(
        choices=[('', 'Seleccione mercado...'), *MercadoChoices.choices],
        required=True,
        error_messages={
            'required': 'Seleccione el mercado del evento.',
            'invalid_choice': 'El mercado debe ser ACN, CFI o FM.',
        },
    )
    instrumento = forms.CharField(
        max_length=40,
        required=True,
        error_messages={
            'required': 'El código del instrumento es obligatorio.',
            'max_length': 'El instrumento no puede superar 40 caracteres.',
        },
    )
    ejercicio = forms.IntegerField(
        min_value=2000,
        max_value=2100,
        required=True,
        initial=2025,
        error_messages={
            'required': 'El ejercicio comercial es obligatorio.',
            'invalid': 'Ingrese un año numérico válido (ej. 2025).',
            'min_value': 'El ejercicio debe estar entre 2000 y 2100.',
            'max_value': 'El ejercicio debe estar entre 2000 y 2100.',
        },
    )
    secuencia = forms.IntegerField(
        required=True,
        error_messages={
            'required': 'El número de secuencia del evento es obligatorio.',
            'invalid': 'La secuencia debe ser un número entero.',
        },
    )
    fecha_pago = forms.CharField(
        required=True,
        error_messages={'required': 'La fecha de pago es obligatoria.'},
    )
    numero_dividendo = forms.IntegerField(
        required=False,
        min_value=0,
        initial=0,
        error_messages={
            'invalid': 'El número de dividendo debe ser un entero.',
            'min_value': 'El número de dividendo no puede ser negativo.',
        },
    )
    valor_historico = forms.CharField(
        required=False,
        initial='0,00',
    )
    descripcion = forms.CharField(
        required=False,
        max_length=255,
    )
    tipo_ingreso = forms.ChoiceField(
        choices=TipoCargaChoices.choices,
        initial=TipoCargaChoices.MONTOS,
        required=True,
        error_messages={'invalid_choice': 'Seleccione una modalidad de ingreso válida.'},
    )
    es_isfut = forms.BooleanField(required=False, initial=False)
    factor_actualizacion = forms.CharField(required=False, initial='1,00000000')

    def clean_instrumento(self) -> str:
        raw = (self.cleaned_data.get('instrumento') or '').strip().upper()
        if not raw:
            raise forms.ValidationError('El código del instrumento no puede estar vacío.')
        if raw.startswith(PREFIJOS_FORMULA):
            raise forms.ValidationError('El código del instrumento contiene un prefijo no permitido.')
        return raw

    def clean_secuencia(self) -> int:
        sec = self.cleaned_data.get('secuencia')
        if sec is None or sec <= 10000:
            raise forms.ValidationError(
                'La secuencia del evento debe ser mayor a 10.000 (ej. 10001).'
            )
        return sec

    def clean_fecha_pago(self):
        texto = (self.cleaned_data.get('fecha_pago') or '').strip()
        for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y'):
            try:
                return datetime.strptime(texto, fmt).date()
            except ValueError:
                continue
        raise forms.ValidationError(
            f'La fecha de pago "{texto}" no es válida (use AAAA-MM-DD o DD-MM-AAAA).'
        )

    def clean_numero_dividendo(self) -> int:
        val = self.cleaned_data.get('numero_dividendo')
        return 0 if val is None else val

    def clean_valor_historico(self) -> Decimal:
        raw = self.cleaned_data.get('valor_historico')
        try:
            return parsear_monto(raw, nombre_campo='Valor histórico')
        except ErrorCalculoTributario as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_descripcion(self) -> str:
        return neutralizar_formula_texto(self.cleaned_data.get('descripcion'))

    def clean_factor_actualizacion(self) -> Decimal:
        raw = (self.cleaned_data.get('factor_actualizacion') or '').strip()
        if not raw:
            return Decimal('1.00000000')
        try:
            return parsear_factor(raw, 20)
        except ErrorCalculoTributario as exc:
            raise forms.ValidationError(f'Factor de actualización inválido: {exc}') from exc


class SubirCsvForm(forms.Form):
    MODOS_CARGA = [
        ('SEGUN_ARCHIVO', 'Según columna tipo_carga del CSV (MONTOS y FACTORES)'),
        ('SOLO_MONTOS', 'Solo filas por MONTOS'),
        ('SOLO_FACTORES', 'Solo filas por FACTORES'),
    ]

    archivo_csv = forms.FileField(
        required=True,
        error_messages={'required': 'Seleccione un archivo CSV desde su equipo.'},
    )
    modo_tipo_carga = forms.ChoiceField(
        choices=MODOS_CARGA,
        initial='SEGUN_ARCHIVO',
        required=True,
    )
