# Mantenedor de Calificaciones Tributarias - nuam

Aplicación web desarrollada en Python y Django para registrar, validar y consultar calificaciones tributarias de eventos de capital asociadas a la Declaración Jurada 1948 (SII).

## Integrantes y organización del equipo

- **Marco Contreras** (`marco.contreras11@inacapmail.cl`) - Coordinación funcional, validación de reglas de negocio y plan de pruebas (QA).
- **Francisco Santander** (`francisco.santander16@inacapmail.cl`) - Desarrollo backend, modelo de datos en PostgreSQL, cálculo decimal y carga CSV.
- **Ricardo Veas** (`ricardo.veas@inacapmail.cl`) - Interfaces HTML/CSS responsivas, navegación por roles y configuración en servidor Linux.

Flujo de trabajo en Git:
- `main`: versión estable lista para demostración y despliegue, actualizada únicamente mediante integraciones desde `dev`.
- `dev`: rama activa de desarrollo y pruebas donde se construyen y validan los módulos antes de integrarlos en `main`.

## Requisitos del entorno

- Python `3.12` o superior.
- PostgreSQL `16` a `18` (si no se define `DB_ENGINE` en `.env`, el proyecto levanta automáticamente con SQLite local).
- Dependencias en `requirements.txt`: `Django==6.1.3`, `gunicorn==27.0.1`, `psycopg[binary]`, `pymongo`, `python-dotenv`, `pytest`, `pytest-django`.

## Estructura del proyecto

```text
gestor-calificaciones-tributarias/
├── _site/                          # Configuración principal de Django, rutas raíz y WSGI
├── calificaciones/                 # Aplicación principal del negocio
│   ├── migrations/                 # Esquema 3FN (9 tablas) y trigger PL/pgSQL de suma <= 1
│   ├── management/commands/        # Comandos seed_nuam (semilla) y procesar_outbox (sincronización log)
│   ├── models.py                   # Modelos relacionales y restricciones de integridad
│   ├── calculadora.py              # Conversión exacta de montos a 30 factores (Decimal, 8 dec.)
│   ├── carga_csv.py                # Validación fila por fila e importación idempotente de CSV
│   ├── forms.py                    # Validación de filtros, evento de capital y archivo CSV
│   ├── seguridad.py                # Decorador por rol y validación de pertenencia por corredor
│   ├── auditoria.py                # Registro en outbox_log y envío opcional a MongoDB Atlas
│   ├── views.py                    # Vistas de login, mantenedor, ingreso, edición, borrado y CSV
│   └── tests.py                    # 29 pruebas automatizadas (unidad, permisos, borde y estrés)
├── templates/                      # Plantilla base, manejo de error 403 y vistas de la aplicación
├── static/                         # Hoja de estilos nuam.css y logotipos SVG
├── datos_prueba/                   # Archivos CSV listos para pruebas de carga masiva
├── docs/                           # Matriz de pruebas, DDL PostgreSQL 18 y esquema MongoDB
└── .env.example                    # Plantilla de variables de entorno sin credenciales
```

## Instalación paso a paso desde cero

### 1. Clonar el repositorio y crear el entorno virtual

En Windows (PowerShell):
```powershell
git clone https://github.com/PathFinder2408/Gestor-calficaciones-tributarias--NUAM.git
cd Gestor-calficaciones-tributarias--NUAM
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

En Linux / macOS:
```bash
git clone https://github.com/PathFinder2408/Gestor-calficaciones-tributarias--NUAM.git
cd Gestor-calficaciones-tributarias--NUAM
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Crear la base de datos en PostgreSQL

Conectarse a PostgreSQL (`psql` o pgAdmin 4) y ejecutar:

```sql
CREATE ROLE nuam_app WITH LOGIN PASSWORD 'TuPasswordSegura2026' NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE DATABASE nuam_calificaciones OWNER nuam_app ENCODING 'UTF8';
\c nuam_calificaciones
GRANT ALL ON SCHEMA public TO nuam_app;
```

### 3. Configurar variables de entorno (`.env`)

Copiar `.env.example` a `.env` (excluido en `.gitignore`):

```powershell
# Windows
Copy-Item .env.example .env
```
```bash
# Linux / macOS
cp .env.example .env
```

Editar `.env` ingresando una clave para `DJANGO_SECRET_KEY` y la contraseña definida en `DB_PASSWORD`. Si se desea replicar el log hacia MongoDB Atlas, completar `MONGO_URI`.

### 4. Aplicar migraciones y poblar datos iniciales

```bash
python manage.py migrate
python manage.py seed_nuam
```

### 5. Levantar el servidor local

```bash
python manage.py runserver
```

Abrir en el navegador: `http://127.0.0.1:8000/login/`

## Cuentas de prueba configuradas por `seed_nuam`

| Usuario | Contraseña | Rol | Corredora asociada | Alcance de acceso |
|---|---|---|---|---|
| `corredor1` | `#NuamCorredor1!` | `CORREDOR` | Corredora Andina S.A. | Calificaciones propias de Andina S.A. y oficiales de la Bolsa. |
| `corredor2` | `#NuamCorredor2!` | `CORREDOR` | Corredora Pacífico Ltda. | Calificaciones propias de Pacífico Ltda. y oficiales de la Bolsa. |
| `admin_nuam` | `#NuamAdmin2026!` | `ADMINISTRADOR` | Sin corredora | Gestión de cuentas, desbloqueos y vista de metadatos de auditoría. |

## Ejecución del protocolo de pruebas

Para ejecutar las **29 pruebas automatizadas** (funcionales, seguridad, sincronización Outbox, valores de borde y estrés):

```bash
python manage.py test -v 2
```

Para reintentar manualmente o mediante tarea programada (`cron`) el envío de eventos pendientes desde `outbox_log` hacia MongoDB Atlas:

```bash
python manage.py procesar_outbox --limite 100
```

Archivos CSV incluidos en `datos_prueba/` para validación manual:
- `datos_prueba/carga_valida_3_filas.csv`: 3 registros válidos para verificar carga y recarga sin duplicar.
- `datos_prueba/carga_masiva_prueba_nuam.csv`: 33 registros (21 válidos y 12 con errores de formato o negocio en las filas 23 a 34).

El registro completo de pruebas, discrepancias detectadas y mejoras aplicadas se encuentra en [`docs/MATRIZ_RESULTADOS_PRUEBAS_U3.md`](docs/MATRIZ_RESULTADOS_PRUEBAS_U3.md).

## Despliegue en servidor Linux con Gunicorn (AWS EC2)

```bash
source .venv/bin/activate
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py seed_nuam
gunicorn --bind 0.0.0.0:8000 --workers 3 _site.wsgi:application
```

Los eventos de auditoría de negocio se almacenan en `outbox_log` (y en `log_auditoria` si `MONGO_URI` está activo), mientras que los errores técnicos del servidor se escriben por separado en `logs/nuam_errores.log`.
