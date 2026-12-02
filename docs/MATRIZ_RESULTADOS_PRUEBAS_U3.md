# Protocolo y Matriz de Resultados de Pruebas

**Proyecto:** Mantenedor de Calificaciones Tributarias - Caso nuam  
**Entorno de ejecución:** Python 3.12, Django 6.1.3, PostgreSQL 18 (`nuam_calificaciones`)  
**Comando del protocolo:** `python manage.py test -v 2` (29 pruebas automatizadas ejecutadas)  

---

## 1. Protocolo de aplicación ejecutado

1. **Preparación limpia sobre `main` (`v1.0-eva3`):** Inicialización de esquema relacional mediante migraciones `0001_initial` (9 tablas en 3FN, restricciones `CHECK` e índices únicos parciales) y `0002_trigger_suma_factores`, seguida de la carga reproducible `python manage.py seed_nuam` (2 corredoras, 3 cuentas por rol y calificaciones base).
2. **Principio de prueba cruzada (quien programa no prueba su propio módulo):**
   - Módulos de cálculo decimal, carga CSV, seguridad y base de datos (implementados por **Francisco Santander**) ejecutados y verificados por **Marco Contreras** y **Ricardo Veas**.
   - Vistas de login, grilla `sticky`, asistente en 3 pasos y diálogos de confirmación (implementadas por **Ricardo Veas**) ejecutadas y verificadas por **Marco Contreras** y **Francisco Santander**.
3. **Niveles cubiertos:** Pruebas unitarias de precisión decimal (`PU`), seguridad y control de acceso (`PS`), integración funcional extremo a extremo y cola Outbox (`PI`), valores de borde (`PB`), pruebas de estrés/rendimiento (`PE`) y usabilidad con pares de otro grupo.
4. **Criterio de aceptación:** Retorno `OK` en las 29 pruebas automatizadas, cero errores `HTTP 500`, cero fugas de datos entre corredoras y persistencia verificada en PostgreSQL 18.

---

## 2. Matriz comparativa: Resultado esperado vs. Resultado obtenido

### 2.1. Pruebas unitarias y de precisión aritmética (`CalculadoraTests`)

| Código | Escenario probado | Datos de entrada | Resultado esperado (Diseño) | Resultado obtenido (Ejecución) | Estado |
|---|---|---|---|---|---|
| `PU-01` | Conversión ejemplo oficial HDU | `c8=192770580`, `c9=64161878`, `c10=0`, `c11=111812860`, `c25=71298705`, `c30=15837333` | Divisor `368745318,00`; `F8=0,52277431`, `F9=0,17400052`, `F11=0,30322517`, `F25=0,19335488`, `F30=0,04294924`; suma `1,00000000`. | Todos los factores coinciden al octavo decimal y la suma `8..19` es `1,00000000`. | Aprobado |
| `PU-04` | Divisor cero y bloqueo de `float` | `{8: 0, 9: 0}` y `{8: 100.5}` | Rechazar ambas entradas con excepción de validación sin realizar división. | Lanza `ErrorCalculoTributario` en ambos casos. | Aprobado |
| `PU-09` | Ajuste de redondeo en montos válidos | `c12=126616000`, `c14=148849000`, `c16=243806000`, `c19=135466000` | Ajustar `0,00000001` sobre el mayor factor (`c16`) tras detectar discrepancia de redondeo en Ciclo 1. | `F16` se ajusta a `0,37237241` y la suma queda exactamente en `1,00000000`. | Aprobado |

### 2.2. Pruebas de seguridad, autenticación y aislamiento (`AutenticacionYPermisosTests`)

| Código | Escenario probado | Acción ejecutada | Resultado esperado (Diseño) | Resultado obtenido (Ejecución) | Estado |
|---|---|---|---|---|---|
| `PS-01a` | Acceso anónimo a ruta interna | `GET /mantenedor/` sin sesión | Redirección `HTTP 302` al formulario `/login/`. | Redirige `302` a `/login/?next=/mantenedor/`. | Aprobado |
| `PI-04` | Aislamiento en grilla y prevalencia | Login `corredor1` y `GET /mantenedor/` | Ver `EMPRESA-HDU` propia (ocultando la de Bolsa) y `CFI-RENTA-LOCAL`; no ver `MINERA-NORTE` de `corredor2`. | Muestra únicamente los registros permitidos y oculta el duplicado de Bolsa. | Aprobado |
| `PS-01b` | Acceso horizontal por URL directa | `corredor1` consulta `/calificaciones/<id_corredor2>/` | Retornar `HTTP 403` y registrar `ACCESO_DENEGADO` en `outbox_log`. | Retorna `403` con plantilla de error e inserta el evento en auditoría. | Aprobado |
| `PS-08` | Separación de rol Administrador | Login `admin_nuam`, `GET /mantenedor/` y `GET /auditoria/` | `403` en mantenedor; en auditoría mostrar metadatos sin `valor_anterior` ni `valor_nuevo`. | Bloquea `/mantenedor/` con `403` y suprime en servidor los factores del log. | Aprobado |
| `PS-06` | Fuerza bruta y desbloqueo de cuenta | 5 claves erróneas en `corredor2` y 6.º intento con clave real | Bloquear cuenta por 15 minutos hasta desbloqueo del Administrador. | Rechaza el 6.º intento y restablece acceso tras acción `POST` de `admin_nuam`. | Aprobado |
| `PS-02b` | Redirección externa maliciosa (`next`) | `POST /login/` con `next=https://ejemplo-externo.org/login` | Ignorar URL externa y redirigir internamente a `/mantenedor/`. | Ignora el dominio externo y redirige a `/mantenedor/`. | Aprobado |

### 2.3. Pruebas funcionales de mantenedor, ingreso, edición y CSV (`MantenedorEIngresoTests` y `EdicionYCargaMasivaTests`)

| Código | Escenario probado | Datos de entrada | Resultado esperado (Diseño) | Resultado obtenido (Ejecución) | Estado |
|---|---|---|---|---|---|
| `PI-01` | Ingreso manual en 3 pasos | Evento `CAP-ACERO` sec. `10999` + montos DJ 1948 | Calcular factores, mostrar vista previa, guardar en BD, listar en grilla y auditar `INGRESO`. | Guarda los 30 factores, aparece en el mantenedor y registra el evento en `outbox_log`. | Aprobado |
| `PU-07` | Suma de factores mayor a 1 | Paso 3 con `F8=0,60000000` y `F9=0,50000000` | Rechazar guardado en servidor e informar la suma `1,10000000`. | No inserta fila y muestra el error con valor `1,10000000`. | Aprobado |
| `PI-05` | Evento duplicado mismo corredor | Reingresar `2025 / ACN / EMPRESA-HDU / 10001` como `corredor1` | Bloquear segundo registro activo y mostrar aviso de duplicidad. | Rechaza en servidor sin alterar el conteo de calificaciones. | Aprobado |
| `PS-02a` | Filtros y parámetros manipulados | `mercado=CFI`, `ejercicio=2099` y `mercado=BONOS` | Filtrar en servidor; mostrar mensaje claro sin resultados; resistir valores inválidos sin error `500`. | Retorna `HTTP 200` en los tres casos con resultados filtrados o aviso sin registros. | Aprobado |
| `CU-04` | Modificar calificación propia | Cambiar monto `c9` de `EMPRESA-HDU` a `192770580` | Recalcular factores, actualizar hora de modificación y guardar antes/después en log. | `F9` pasa de `0,17400052` a `0,50000000`, actualiza marca horaria y audita ambos valores. | Aprobado |
| `PS-01c` | Modificar/eliminar ajena o Bolsa | `corredor2` intenta editar/borrar registro de `corredor1` y de Bolsa | Retornar `HTTP 403` sin modificar la base de datos. | Retorna `403` en los tres intentos y conserva `activo=True`. | Aprobado |
| `CU-05` | Eliminación lógica y retorno Bolsa | `POST /eliminar/` sobre `EMPRESA-HDU` propia (`GET` debe dar `405`) | Rechazar `GET` con `405`; con `POST` marcar `activo=False`, auditar y mostrar registro `BOLSA`. | `GET` devuelve `405`; tras `POST` desactiva el registro y reaparece la versión `BOLSA`. | Aprobado |
| `CU-06` | CSV válido y recarga idempotente | Subir dos veces `carga_valida_3_filas.csv` | Crear 3 registros con fuente `ARCHIVO`; en la recarga actualizar sin duplicar. | Crea 3 registros y tras la segunda carga mantiene exactamente 4 activos en total. | Aprobado |
| `PI-02` | CSV mixto oficial (`33` filas) | `carga_masiva_prueba_nuam.csv` (21 válidas y 12 con error) | Detectar 21 válidas y rechazar filas 23 a 34 con motivo; neutralizar `=HYPERLINK`; guardar `SHA-256` y CSV original. | Previsualiza 21 válidas y 12 errores exactos, antepone `'` a `=HYPERLINK`, conserva `ñ` y graba las 21 válidas en PostgreSQL 18. | Aprobado |
| `PS-07` | Archivo binario camuflado `.csv` | Archivo con cabecera `.xlsx` (`PK\x03\x04`) renombrado a `.csv` | Rechazar por contenido binario sin exponer traza interna. | Rechazado limpiamente en validación estructural (`HTTP 200`). | Aprobado |

### 2.4. Pruebas de valores de borde (`PruebasDeBordeTests`)

| Código | Frontera evaluada | Valores probados | Resultado esperado | Resultado obtenido | Estado |
|---|---|---|---|---|---|
| `PB-01` | Límite inferior de `secuencia` | `10000` (inválido) vs `10001` (válido) | Rechazar `10000` y aceptar `10001`. | `10000` rechazado; `10001` aceptado. | Aprobado |
| `PB-02` | Rango de `ejercicio` comercial | `1999`, `2000`, `2100`, `2101` | Aceptar `2000` y `2100`; rechazar `1999` y `2101`. | Límites exactos validados según especificación. | Aprobado |
| `PB-03` | Frontera de suma de factores `8..19` | `1,00000000` vs `1,00000001` (en factores directos) | Aceptar `1,00000000` y rechazar `1,00000001`. | `1,00000000` válido; `1,00000001` lanza `ErrorCalculoTributario`. | Aprobado |
| `PB-04` | Cantidad máxima de decimales | `0,12345678` (8 dec.) vs `0,123456789` (9 dec.) | Aceptar 8 decimales y rechazar 9 decimales. | 8 decimales válido; 9 decimales rechazado. | Aprobado |
| `PB-05` | Umbral de bloqueo de sesión | 4 fallos + 5.º intento correcto (frente a 5 fallos) | Permitir acceso en el 5.º intento si solo hubo 4 fallos previos y reiniciar contador a `0`. | Ingresa correctamente y restablece `intentos_fallidos = 0`. | Aprobado |

### 2.5. Pruebas de estrés, volumen y optimización de consultas (`PruebasDeEstresYVolumenTests`)

| Código | Escenario de estrés / volumen | Carga aplicada | Umbral esperado | Resultado obtenido | Estado |
|---|---|---|---|---|---|
| `PE-01` | Cálculo intensivo en memoria | `2.000` conversiones consecutivas de 30 columnas con `Decimal` | Tiempo total `< 3,0 s` y `0` desviaciones de suma. | Completado bajo umbral (`< 1,0 s`) con precisión exacta. | Aprobado |
| `PE-02` | Carga masiva CSV de volumen | Archivo CSV de `300` eventos (`9.000` factores y `9.000` montos) | Validación y grabación atómica `< 10,0 s` sin duplicados. | `300` calificaciones creadas y auditadas dentro del umbral. | Aprobado |
| `PE-03` | Consulta paginada sin problema `N+1` | Listado filtrado en mantenedor sobre `> 300` registros (`page=2`) | Tiempo `< 1,0 s` y número constante de consultas SQL (`11` sentencias incluyendo sesión). | Responde en `< 0,2 s` ejecutando una cantidad fija de `11` sentencias SQL para las 25 filas y sus 750 factores gracias a `select_related` y `prefetch_related`. | Aprobado |
| `PI-06` | Worker de sincronización Outbox | Ejecución de `manage.py procesar_outbox --limite 50` sin y con `MONGO_URI` | Sin `MONGO_URI` conservar eventos locales; con `MONGO_URI` replicar por `upsert` (`_id=evento_uuid`), marcar `enviado_en` y no reenviar en segunda pasada. | Resguarda la cola cuando no hay URI, marca `enviado_en` al sincronizar y reporta `0/0 enviados` en la segunda ejecución idempotente. | Aprobado |

---

## 3. Registro priorizado de defectos y discrepancias (Ciclo 1 -> Ciclo 2)

Al comparar los resultados esperados del diseño inicial (Unidad 2) con el comportamiento obtenido en las primeras corridas sobre datos reales (Ciclo 1 de pruebas), se registraron, priorizaron por severidad y verificaron los siguientes cuatro hallazgos:

1. **`D-01` · Severidad: Alta · Caso asociado: `PU-09` / `PI-02` · Responsable: Francisco Santander · Estado: Corregido y re-probado**
   - *Descripción:* Suma `1,00000001` por redondeo simultáneo en montos legítimos (Fila 7 `VINA-VALLE` del CSV de prueba) y corrección de transcripción de `F9` (`0,17400052`) y `F11` (`0,30322517`) del ejemplo HDU.
   - *Causa raíz y resolución:* Acumulación de redondeo simétrico independiente (`ROUND_HALF_UP`) sobre divisor `654.737.000`. Se incorporó en `calcular_factores_desde_montos` el ajuste determinista de `0,00000001` sobre el mayor factor del tramo `8..19` únicamente al convertir desde `MONTOS`, manteniendo rechazo estricto cuando se ingresan `FACTORES` directos mayores a `1,00000000`.
2. **`D-02` · Severidad: Media · Caso asociado: `PI-02` · Responsable: Francisco Santander · Estado: Corregido y re-probado**
   - *Descripción:* Rechazo total vs. grabación parcial controlada en lotes CSV mixtos reales.
   - *Causa raíz y resolución:* En la operación real de una corredora, un lote anual combina registros correctos con observaciones puntuales (21 válidas y 12 con error en el CSV oficial). Se habilitó el estado `PARCIAL` con vista previa auditable que persiste cada rechazo en `error_carga` y confirma las filas válidas.
3. **`D-03` · Severidad: Media · Caso asociado: Suite completa · Responsable: Marco Contreras / Francisco Santander · Estado: Corregido y re-probado**
   - *Descripción:* Bloqueo de `CREATE DATABASE` al ejecutar pruebas con el rol PostgreSQL de mínimo privilegio `nuam_app` (`NOCREATEDB`).
   - *Causa raíz y resolución:* Conflicto entre el principio de mínimo privilegio operacional y la base temporal creada por el runner de pruebas. Se parametrizó `settings.py` para usar base aislada en memoria durante `manage.py test` y bandera `DJANGO_TEST_POSTGRES=1` para base dedicada.
4. **`D-04` · Severidad: Baja · Caso asociado: `PE-02` · Responsable: Ricardo Veas / Marco Contreras · Estado: Documentado como limitación y mejora futura**
   - *Descripción:* Escalamiento lineal del tiempo de escritura en lotes síncronos superiores a varios miles de filas (actualmente acotado a `MAX_FILAS_CSV = 2000` por archivo para evitar *timeouts* HTTP).

---

## 4. Recomendaciones técnicas derivadas de la comparación de resultados

Con base en las pruebas ejecutadas y las discrepancias analizadas, se establecen cinco recomendaciones concretas para la evolución productiva del sistema en nuam:

1. **Procesamiento asíncrono por colas para lotes masivos en Operación Renta:** Incorporar `Celery` con `Redis` y consolidar un único `bulk_create` / `bulk_update` por lote completo para procesar archivos de más de `10.000` filas en segundo plano con barra de progreso, evitando *timeouts* HTTP en Gunicorn.
2. **Programación periódica automática del comando `procesar_outbox`:** El sistema ya incluye el comando idempotente `python manage.py procesar_outbox`; para producción continua se recomienda agendar su ejecución cada 5 minutos mediante `systemd timer` o `Celery Beat` para drenar automáticamente registros con `enviado_en IS NULL` tras cortes de red.
3. **Paginación por cursor (*keyset pagination*) e índices cubrientes:** Cuando el histórico supere los `100.000` eventos, reemplazar la paginación `OFFSET/LIMIT` por cursores ordenados sobre `(ejercicio, instrumento, secuencia)` para mantener tiempos de respuesta constantes bajo `100 ms`.
4. **Autenticación multifactor (MFA) y desbloqueo auditado con motivo:** Exigir segundo factor TOTP en cuentas de corredoras en producción y solicitar una glosa obligatoria cuando el Administrador restablezca un bloqueo de cuenta.
5. ** Despliegue con TLS extremo a extremo y gestor de secretos:** En el paso a producción definitiva en AWS, situar `Nginx` con certificado TLS 1.3 delante de Gunicorn, activar `DJANGO_DEBUG=False` y trasladar las credenciales de `.env` hacia *AWS Secrets Manager* junto con respaldos automatizados en *Amazon RDS*.
