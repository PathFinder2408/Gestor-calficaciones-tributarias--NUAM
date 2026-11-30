from django.db import migrations


SQL_CREAR_TRIGGER = """
CREATE OR REPLACE FUNCTION fn_validar_suma_factores_8_a_19()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_id_calificacion INTEGER;
    v_suma_8_19       NUMERIC(14,8);
BEGIN
    v_id_calificacion := COALESCE(NEW.id_calificacion, OLD.id_calificacion);

    IF NOT EXISTS (
        SELECT 1 FROM calificacion WHERE id_calificacion = v_id_calificacion AND activo = TRUE
    ) THEN
        RETURN NULL;
    END IF;

    SELECT COALESCE(SUM(valor), 0.00000000)
      INTO v_suma_8_19
      FROM factor_calificacion
     WHERE id_calificacion = v_id_calificacion
       AND numero_columna BETWEEN 8 AND 19;

    IF v_suma_8_19 > 1.00000000 THEN
        RAISE EXCEPTION 'SumaExcedida: La suma de los factores 8 a 19 supera 1.00000000'
            USING ERRCODE = '23514';
    END IF;

    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_validar_suma_factores_8_a_19 ON factor_calificacion;

CREATE CONSTRAINT TRIGGER trg_validar_suma_factores_8_a_19
    AFTER INSERT OR UPDATE ON factor_calificacion
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION fn_validar_suma_factores_8_a_19();
"""

SQL_ELIMINAR_TRIGGER = """
DROP TRIGGER IF EXISTS trg_validar_suma_factores_8_a_19 ON factor_calificacion;
DROP FUNCTION IF EXISTS fn_validar_suma_factores_8_a_19();
"""


def forwards(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(SQL_CREAR_TRIGGER, params=None)


def backwards(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(SQL_ELIMINAR_TRIGGER, params=None)


class Migration(migrations.Migration):

    dependencies = [
        ('calificaciones', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
