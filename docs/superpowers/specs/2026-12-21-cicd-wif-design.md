# Diseño: CI/CD del ETL a Cloud Run con Workload Identity Federation

Fecha: 2026-12-21 · Estado: aprobado por Carlos en el chat (2026-12-21)

## Intención

Que cada fusión a `main` construya la imagen, la suba a Artifact Registry y actualice el
Cloud Run Job `weather-etl`, sin llaves JSON y sin interrumpir la recolección horaria
que alimenta el análisis (se necesitan 7–10 días sin huecos).

- **Metas:** desplegar solo lo que pasó el CI; mínimo privilegio; probar antes y después
  de actualizar; volver solo a la versión anterior si algo falla.
- **No metas:** reexportar datos, notebook, reescritura del README, proteger la rama
  `main` (se propone aparte).
- **Anti-metas:** una llave guardada en GitHub; un despliegue cerca del minuto 17; un job
  roto que siga activo hasta la siguiente hora.

## Hechos verificados (2026-12-21)

- El job corre `weather-etl:fc93d5a`. Desde ese commit solo cambiaron, dentro de la
  imagen, comentarios de `src/load.py` y `sql/checks/cobertura_por_hora.sql`.
- Las últimas 30 ejecuciones tardaron menos de 30 s.
- Cada `docker push` con atestación crea 3 versiones en Artifact Registry (índice, imagen
  y atestación), y la política de limpieza conserva 5 versiones, no 5 despliegues.
- `iamcredentials.googleapis.com` está habilitada; `sts.googleapis.com`, no.
- Cloud Run no admite el acceso directo de WIF; pide suplantar una cuenta de servicio:
  https://docs.cloud.google.com/iam/docs/federated-identity-supported-services
- El `sub` de este repositorio usa el formato inmutable de GitHub
  (`repo:charlyrmz@72876472/weather_etl_cdmx@1467002499:...`). Las condiciones usan
  `repository_id`, que no depende de ese formato.

## Enfoques

| Decisión | Elegido | Descartado y por qué |
|---|---|---|
| Esperar al CI | Job `deploy` en `ci.yml` con `needs` | `workflow_run`: corre con la referencia de `main` aunque el CI venga de un PR; un filtro mal puesto abre un hueco |
| Lógica | `deploy_job.sh`, igual en la laptop y en Actions | Repetirla en el YAML: dos copias de la configuración del job |
| Identidad | Suplantar a `etl-deployer` | Acceso directo de WIF: Cloud Run no lo admite |

## Diseño

**Identidad.** Pool `github`, proveedor `weather-etl-cdmx`, condición:
`assertion.repository_id == '1467002499' && assertion.ref == 'refs/heads/main' && assertion.event_name == 'push'`.
El evento se agrega porque `workflow_run` y `pull_request_target` también corren con la
referencia de `main`.

**Permisos de `etl-deployer`,** todos sobre un recurso y ninguno sobre el proyecto:
`run.developer` en el job, `artifactregistry.writer` en el repositorio de imágenes,
`iam.serviceAccountUser` en `etl-runner`. Las identidades del pool con este
`repository_id` tienen `iam.workloadIdentityUser` sobre `etl-deployer`.

**Flujo de `deploy_job.sh`:**
1. Exige el árbol de git limpio.
2. Lee la imagen activa. Si nada de lo que entra en la imagen o en la configuración del
   job cambió, o si lo desplegado es más nuevo, termina sin hacer nada.
3. Construye (`--provenance=false`: una sola versión por despliegue) y prueba la imagen
   con `--dry-run`, que llama a la API real y no toca la base.
4. Sube la imagen y espera la ventana segura (minutos 20 a 04 de la hora siguiente).
5. Guarda la definición completa del job, lo actualiza y lo ejecuta una vez con
   `ETL_TRIGGER=deploy` y un límite de 2 min por intento.
6. Si algo falla desde que empezó a actualizar, restaura la definición
   guardada (imagen y configuración). Si eso falla, restaura solo la imagen y lo avisa.

**Por qué la ventana cierra en el minuto 05:** cada paso que toca el job tiene un límite de tiempo,
y todos juntos suman menos de los 12 minutos que faltan para el 17.

## Límites aceptados

- Restaurar el job no revierte la base. La verificación aplica `sql/schema.sql`, que hoy
  solo usa `IF NOT EXISTS`; un cambio de esquema futuro debe ser compatible con la versión
  anterior.
- La limpieza conserva 5 imágenes, contando las de despliegues fallidos.
- Quien puede cambiar la imagen y ejecutarla como `etl-runner` puede leer sus secretos.
  La barrera real es quién escribe en `main`.
- La autenticación completa solo se prueba al fusionar: el proveedor rechaza otras ramas.
- Un fallo pasajero de la API durante la verificación también restaura la versión
  anterior. Es preferible: se vuelve a correr el job de Actions.
- Cancelar el job desde GitHub a media verificación puede no dar tiempo de restaurar:
  Actions mata el proceso en segundos. La versión que quedaría ya pasó `--dry-run`.
