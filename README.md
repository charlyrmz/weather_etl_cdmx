# Canalizacion de datos meteorologicos: CDMX y zona metropolitana

Pipeline ETL en Python que extrae el clima actual de cinco zonas de la Ciudad
de Mexico y su zona metropolitana desde la API de OpenWeatherMap, limpia y
normaliza los datos, y los carga en PostgreSQL para su analisis posterior.

Proyecto de portafolio enfocado en los fundamentos de ingenieria de datos:
extraccion desde una API publica, transformacion de datos crudos y carga en
una base de datos relacional.

## Estado del proyecto

- [x] Estructura del repositorio
- [x] Esquema de base de datos (`sql/schema.sql`)
- [x] Configuracion via variables de entorno
- [x] Extraccion (`src/extract.py`)
- [x] Transformacion (`src/transform.py`)
- [x] Carga (`src/load.py`)
- [x] Orquestador (`run_etl.py`)
- [x] Pruebas unitarias de extraccion y transformacion
- [x] Pruebas de integracion de carga (contra PostgreSQL real)
- [x] Pruebas del orquestador
- [x] CI con GitHub Actions (pruebas con PostgreSQL real en cada push)
- [x] Despliegue continuo a Cloud Run con Workload Identity Federation

## Zonas monitoreadas

| Zona | Municipio/Alcaldia | Por que se incluyo |
|---|---|---|
| Centro Historico | Cuauhtemoc, CDMX | Referencia central, menor altitud relativa |
| Tlalpan Centro | Tlalpan, CDMX | Zona sur, mayor altitud, suele ser mas fria |
| Iztapalapa Centro | Iztapalapa, CDMX | Zona oriente, alta densidad poblacional |
| Ecatepec Centro | Ecatepec de Morelos, Edo. Mex. | Zona norte metropolitana, fuera de CDMX |
| Naucalpan Centro | Naucalpan de Juarez, Edo. Mex. | Zona poniente metropolitana, fuera de CDMX |

## Arquitectura

```
OpenWeatherMap API
        |
        v
  src/extract.py   ->  datos crudos en memoria (lista de dicts / JSON)
        |
        v
  src/transform.py ->  limpieza, conversion de unidades, validacion
        |
        v
  src/load.py      ->  INSERT en PostgreSQL (locations + weather_readings)
        |
        v
   PostgreSQL (Docker)
```

## Decisiones de diseno

Documentar el porque de cada decision es tan importante como el codigo
mismo para un proyecto de portafolio. Aqui va el registro:

- **psycopg2 con SQL parametrizado en lugar de un ORM o `pandas.to_sql`**:
  los dos repos de referencia usan SQLAlchemy o Spark. Aqui se eligio SQL
  directo a proposito, para practicar control fino sobre las consultas
  (UPSERTs, manejo de duplicados) y porque ya tengo experiencia con un ORM
  via Django REST Framework. Ver el SQL real ayuda a entender que hace el
  ORM "por debajo".
- **Restriccion UNIQUE en `(location_id, recorded_at)`**: el pipeline se
  puede ejecutar mas de una vez sin generar filas duplicadas. Esto es
  idempotencia, una propiedad que cualquier pipeline de produccion
  necesita porque los reintentos y las ejecuciones manuales son inevitables.
- **Variables de entorno con fallo inmediato (`fail fast`)**: si falta una
  variable obligatoria, el programa truena al arrancar con un mensaje claro,
  en vez de fallar a medias en el paso de carga, despues de haber gastado
  llamadas a la API.
- **Docker Compose solo para PostgreSQL**: la base de datos se levanta de
  forma reproducible con un comando, pero el codigo Python corre en el
  entorno local. Esto evita la complejidad de dockerizar todo desde el
  inicio, manteniendo el enfoque en el codigo del ETL.
- **Tabla `locations` separada de `weather_readings`**: evita repetir
  nombre, municipio y coordenadas en cada lectura. Es la misma idea de
  normalizacion que un esquema en estrella simplificado (dimension +
  hechos), sin el peso de herramientas como Spark que no se justifican
  para este volumen de datos.
- **Conversion de Kelvin a Celsius hecha a mano en `transform.py`**: la
  API de OpenWeatherMap puede regresar Celsius directo con el parametro
  `units=metric`. A proposito no se usa ese parametro: el enunciado del
  proyecto pide practicar la conversion de unidades, asi que extraer
  datos en Kelvin y convertirlos explicitamente es mas codigo, pero es
  el punto del ejercicio.
- **`transform_one` regresa `None` en vez de lanzar una excepcion** cuando
  falta temperatura o marca de tiempo, pero conserva el registro con
  campos opcionales en `NULL` (humedad, viento, etc.) cuando solo falta
  un dato secundario. La diferencia es a proposito: un dato indispensable
  ausente invalida el registro completo, uno opcional no.
- **`TIMESTAMPTZ` en lugar de `TIMESTAMP`**: con `TIMESTAMP` (sin zona
  horaria), Postgres guarda la hora "de reloj" y el resultado depende de la
  zona horaria de la sesion que inserta. `TIMESTAMPTZ` guarda el instante
  exacto en UTC, asi que una consulta hecha con hora de la Ciudad de Mexico
  y otra hecha en UTC ven el mismo momento.
- **La carga es una sola transaccion**: si falla a la mitad, se revierte
  todo, y nunca quedan ubicaciones o lecturas cargadas a medias.
- **`ON CONFLICT DO UPDATE` para ubicaciones y `DO NOTHING` para lecturas**:
  con `DO NOTHING`, `RETURNING` no regresa las filas que ya existian, y
  `load.py` necesita el `location_id` de todas las ubicaciones. En las
  lecturas si conviene `DO NOTHING`: lo que regresa `RETURNING` permite
  contar cuantas lecturas eran nuevas y cuantas eran duplicadas.
- **El orquestador comunica el resultado con codigos de salida**: `0` si
  todo salio bien, `1` si fallo todo (no se extrajo nada o la carga lanzo
  un error) y `2` si la corrida fue parcial (falto alguna ubicacion, pero
  se cargo el resto). Un cron o GitHub Actions lee ese codigo para saber
  si algo salio mal sin tener que leer los logs. Si una API key invalida
  terminara con `0`, una corrida programada fallaria en silencio todos
  los dias.
- **Las pruebas de carga usan un PostgreSQL real, no mocks**: lo que se
  prueba es el SQL (conflictos, transacciones, tipos). Cada prueba crea un
  esquema temporal y lo borra al terminar, asi que nunca toca los datos
  reales. Si no hay base disponible, esas pruebas se omiten.
- **Despliegue desde GitHub Actions sin llaves (Workload Identity Federation)**:
  una llave JSON guardada como secreto no caduca, y quien la copie puede
  desplegar hasta que alguien la revoque. En su lugar, GitHub firma un token
  que dice qué repositorio, rama y evento lo pidió, y GCP lo cambia por
  credenciales temporales. El proveedor solo acepta tokens de este repositorio
  (`assertion.repository_id`, que a diferencia del nombre no se reutiliza si el
  repositorio se borra), de la rama `main` (`assertion.ref`) y del evento
  `push` (`assertion.event_name`). El evento importa porque `workflow_run` y
  `pull_request_target` también corren con la referencia de `main`, aunque los
  provoque un pull request ajeno.
- **Una cuenta desplegadora con permisos por recurso, no por proyecto**:
  `etl-deployer` tiene `run.developer` solo sobre el Job `weather-etl`,
  `artifactregistry.writer` solo sobre el repositorio de imágenes e
  `iam.serviceAccountUser` solo sobre `etl-runner`. Se suplanta una cuenta de
  servicio, en vez de dar los roles directo a la identidad de GitHub, porque
  [Cloud Run no admite ese acceso directo](https://docs.cloud.google.com/iam/docs/federated-identity-supported-services).
  Límite conocido: quien puede cambiar la imagen que corre como `etl-runner`
  puede leer sus secretos, así que la barrera real es quién escribe en `main`.
- **Un despliegue no debe costar una hora de datos**: la imagen se prueba con
  `--dry-run` (API real, sin tocar la base) antes de actualizar el Job, que solo
  se actualiza entre los minutos 20 y 04 para no coincidir con la corrida del
  minuto 17. Después se ejecuta una vez y, si falla, se restaura la definición
  anterior completa. Si un cambio no afecta la imagen ni la configuración del
  Job (por ejemplo, este README), no se despliega nada.

## Como correrlo

### Requisitos

- Python 3.12 o superior
- Docker y Docker Compose
- Una API key gratuita de OpenWeatherMap (https://openweathermap.org/api)

### Pasos

1. Clonar el repositorio y entrar a la carpeta.
2. Crear y activar un entorno virtual:

   ```
   python3 -m venv venv
   source venv/bin/activate
   ```

3. Instalar dependencias:

   ```
   pip install -r requirements.txt
   ```

4. Copiar `.env.example` a `.env` y llenar tu API key y credenciales de
   PostgreSQL:

   ```
   cp .env.example .env
   ```

5. Levantar PostgreSQL (el esquema se crea automaticamente en el primer
   arranque gracias al volumen de inicializacion):

   ```
   docker compose up -d
   ```

   Si ya tienes PostgreSQL instalado en tu maquina usando el puerto 5432,
   pon `POSTGRES_PORT=5433` en tu `.env`.

6. Correr las pruebas (las de carga necesitan el contenedor del paso 5):

   ```
   pytest
   ```

7. Ejecutar el pipeline completo:

   ```
   python run_etl.py
   ```

   Con `--dry-run` extrae y transforma, pero no escribe nada en la base.
   Sirve para revisar los datos antes de cargarlos.

### Despliegue en Cloud Run

Cada push a `main` que pasa el CI se despliega solo (job `deploy` de
`.github/workflows/ci.yml`). La identidad y los permisos se crean una vez, con
una cuenta Owner del proyecto; el script se puede repetir sin problema:

```
bash deploy/setup_wif.sh
```

Para volver a una versión anterior, se apunta el Job a su imagen (el tag es el
hash corto del commit):

```
gcloud run jobs update weather-etl --region=us-east4 --project=weather-etl-cdmx \
  --image=us-east4-docker.pkg.dev/weather-etl-cdmx/weather-etl/weather-etl:HASH
```

Después hay que revertir el commit en `main`; si no, el siguiente despliegue
volvería a subir el error.

## Como se construyo

Construi este proyecto haciendo *pair programming* con Claude, el asistente
de IA de Anthropic. Funciono como trabajar con un companero que tiene mas
experiencia: decidimos juntos cada parte del diseno (la API, el esquema, la
estrategia de reintentos, las pruebas), Claude propuso implementaciones y
explico por que las hacia asi, y yo revise, cuestione y ajuste el codigo
antes de integrarlo. El registro de decisiones de arriba salio de esas
discusiones.

## Próximos pasos

- Agregar pronostico a 5 dias, no solo clima actual.
- Orquestar con Airflow para ejecuciones programadas.
- Exponer los datos cargados a traves de una API hecha con Django REST
  Framework.
