-- Esquema relacional en Tercera Forma Normal (3FN) - PostgreSQL 18
-- Proyecto: Mantenedor de Calificaciones Tributarias - Caso nuam

CREATE TABLE IF NOT EXISTS corredor (
    id_corredor BIGSERIAL PRIMARY KEY,
    rut_corredor VARCHAR(15) NOT NULL UNIQUE,
    razon_social VARCHAR(150) NOT NULL,
    codigo_nuam VARCHAR(30) NOT NULL UNIQUE,
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS perfil_usuario (
    id BIGSERIAL PRIMARY KEY,
    usuario_id INTEGER NOT NULL UNIQUE REFERENCES auth_user(id) ON DELETE CASCADE,
    corredor_id BIGINT NULL REFERENCES corredor(id_corredor) ON DELETE PROTECT,
    rol VARCHAR(20) NOT NULL CHECK (rol IN ('CORREDOR', 'ADMINISTRADOR')),
    intentos_fallidos SMALLINT NOT NULL DEFAULT 0 CHECK (intentos_fallidos >= 0),
    bloqueado_hasta TIMESTAMPTZ NULL,
    CONSTRAINT chk_rol_corredor_coherente CHECK (
        (rol = 'CORREDOR' AND corredor_id IS NOT NULL)
        OR (rol = 'ADMINISTRADOR' AND corredor_id IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS evento_capital (
    id_evento BIGSERIAL PRIMARY KEY,
    ejercicio INTEGER NOT NULL CHECK (ejercicio >= 2000 AND ejercicio <= 2100),
    mercado VARCHAR(10) NOT NULL CHECK (mercado IN ('ACN', 'CFI', 'FM')),
    instrumento VARCHAR(40) NOT NULL,
    fecha_pago DATE NOT NULL,
    secuencia BIGINT NOT NULL CHECK (secuencia > 10000),
    numero_dividendo BIGINT NOT NULL DEFAULT 0 CHECK (numero_dividendo >= 0),
    descripcion VARCHAR(255) NOT NULL DEFAULT '',
    valor_historico NUMERIC(18, 2) NOT NULL DEFAULT 0.00 CHECK (valor_historico >= 0),
    acogido_isfut BOOLEAN NOT NULL DEFAULT FALSE,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_evento_capital UNIQUE (ejercicio, mercado, instrumento, secuencia)
);

CREATE INDEX IF NOT EXISTS idx_evento_filtros
    ON evento_capital (ejercicio, mercado, instrumento);

CREATE TABLE IF NOT EXISTS carga_masiva (
    id_carga BIGSERIAL PRIMARY KEY,
    corredor_id BIGINT NOT NULL REFERENCES corredor(id_corredor) ON DELETE PROTECT,
    usuario_id INTEGER NOT NULL REFERENCES auth_user(id) ON DELETE PROTECT,
    nombre_archivo VARCHAR(255) NOT NULL,
    tipo_carga VARCHAR(20) NOT NULL CHECK (tipo_carga IN ('FACTORES', 'MONTOS', 'MIXTO')),
    sha256 VARCHAR(64) NOT NULL,
    contenido_csv TEXT NOT NULL DEFAULT '',
    total_filas INTEGER NOT NULL DEFAULT 0,
    filas_validas INTEGER NOT NULL DEFAULT 0,
    filas_error INTEGER NOT NULL DEFAULT 0,
    estado VARCHAR(20) NOT NULL DEFAULT 'VALIDADA'
        CHECK (estado IN ('VALIDADA', 'CONFIRMADA', 'PARCIAL', 'RECHAZADA')),
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_carga_corredor_fecha
    ON carga_masiva (corredor_id, creado_en DESC);

CREATE TABLE IF NOT EXISTS calificacion (
    id_calificacion BIGSERIAL PRIMARY KEY,
    evento_id BIGINT NOT NULL REFERENCES evento_capital(id_evento) ON DELETE PROTECT,
    corredor_id BIGINT NULL REFERENCES corredor(id_corredor) ON DELETE PROTECT,
    origen VARCHAR(15) NOT NULL CHECK (origen IN ('BOLSA', 'CORREDOR')),
    fuente_ingreso VARCHAR(15) NOT NULL CHECK (fuente_ingreso IN ('MANUAL', 'ARCHIVO', 'SISTEMA')),
    modo_ingreso VARCHAR(15) NOT NULL DEFAULT 'FACTORES' CHECK (modo_ingreso IN ('FACTORES', 'MONTOS')),
    observacion VARCHAR(255) NOT NULL DEFAULT '',
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    creado_por_id INTEGER NULL REFERENCES auth_user(id) ON DELETE SET NULL,
    modificado_por_id INTEGER NULL REFERENCES auth_user(id) ON DELETE SET NULL,
    carga_origen_id BIGINT NULL REFERENCES carga_masiva(id_carga) ON DELETE SET NULL,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_origen_corredor_consistente CHECK (
        (origen = 'BOLSA' AND corredor_id IS NULL)
        OR (origen = 'CORREDOR' AND corredor_id IS NOT NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_calificacion_bolsa_activa
    ON calificacion (evento_id)
    WHERE activo = TRUE AND origen = 'BOLSA' AND corredor_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_calificacion_corredor_activa
    ON calificacion (corredor_id, evento_id)
    WHERE activo = TRUE AND origen = 'CORREDOR';

CREATE INDEX IF NOT EXISTS idx_calif_corredor_activo
    ON calificacion (corredor_id, activo, origen);

CREATE TABLE IF NOT EXISTS monto_calificacion (
    id BIGSERIAL PRIMARY KEY,
    id_calificacion BIGINT NOT NULL REFERENCES calificacion(id_calificacion) ON DELETE CASCADE,
    numero_columna SMALLINT NOT NULL CHECK (numero_columna >= 8 AND numero_columna <= 37),
    valor NUMERIC(18, 2) NOT NULL DEFAULT 0.00 CHECK (valor >= 0),
    CONSTRAINT uq_monto_calificacion_col UNIQUE (id_calificacion, numero_columna)
);

CREATE TABLE IF NOT EXISTS factor_calificacion (
    id BIGSERIAL PRIMARY KEY,
    id_calificacion BIGINT NOT NULL REFERENCES calificacion(id_calificacion) ON DELETE CASCADE,
    numero_columna SMALLINT NOT NULL CHECK (numero_columna >= 8 AND numero_columna <= 37),
    valor NUMERIC(12, 8) NOT NULL DEFAULT 0.00000000 CHECK (valor >= 0 AND valor <= 1),
    CONSTRAINT uq_factor_calificacion_col UNIQUE (id_calificacion, numero_columna)
);

CREATE TABLE IF NOT EXISTS error_carga (
    id_error BIGSERIAL PRIMARY KEY,
    carga_id BIGINT NOT NULL REFERENCES carga_masiva(id_carga) ON DELETE CASCADE,
    numero_fila INTEGER NOT NULL,
    campo VARCHAR(60) NOT NULL DEFAULT 'general',
    motivo TEXT NOT NULL,
    datos_fila TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS outbox_log (
    id BIGSERIAL PRIMARY KEY,
    evento_uuid VARCHAR(64) NOT NULL UNIQUE,
    calificacion_id_ref BIGINT NULL,
    usuario_id_ref INTEGER NOT NULL,
    corredor_id_ref BIGINT NULL,
    accion VARCHAR(30) NOT NULL,
    fuente VARCHAR(20) NOT NULL DEFAULT 'MANUAL',
    payload JSONB NOT NULL,
    enviado_en TIMESTAMPTZ NULL,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_outbox_corredor_fecha
    ON outbox_log (corredor_id_ref, creado_en DESC);

CREATE INDEX IF NOT EXISTS idx_outbox_accion_fecha
    ON outbox_log (accion, creado_en DESC);

CREATE OR REPLACE FUNCTION fn_validar_suma_factores_8_a_19()
RETURNS TRIGGER AS $$
DECLARE
    v_calificacion_id BIGINT;
    v_suma NUMERIC(14, 8);
BEGIN
    v_calificacion_id := COALESCE(NEW.id_calificacion, OLD.id_calificacion);
    IF v_calificacion_id IS NULL THEN
        RETURN NULL;
    END IF;

    SELECT COALESCE(SUM(valor), 0)
      INTO v_suma
      FROM factor_calificacion
     WHERE id_calificacion = v_calificacion_id
       AND numero_columna BETWEEN 8 AND 19;

    IF v_suma > 1.00000000 THEN
        RAISE EXCEPTION 'Regla DJ 1948 infringida: la suma de factores 8..19 (%) supera 1.00000000 para calificacion %',
            v_suma, v_calificacion_id;
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_validar_suma_factores_8_a_19 ON factor_calificacion;
CREATE CONSTRAINT TRIGGER trg_validar_suma_factores_8_a_19
AFTER INSERT OR UPDATE ON factor_calificacion
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION fn_validar_suma_factores_8_a_19();
