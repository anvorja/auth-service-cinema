# auth-service-cinema

Autenticación, sesiones y credenciales de usuario para toda la plataforma.

## Responsabilidad

Dueño exclusivo de la tabla `users` en `cinema_auth` (email, teléfono, nombre,
`password_hash`, `role`). Emite y valida JWT, gestiona blacklist de tokens en
Redis (logout inmediato) y el flujo de reseteo de contraseña.

No gestiona perfiles de usuario (eso es `user-service`, sobre `cinema_users`)
ni autorización por rol más allá de exponer `role` en el token — cada
servicio decide qué permite según ese campo. Otros servicios no acceden a
`cinema_auth` directamente: usan `GET /api/v1/auth/verify-token` para validar
credenciales, o confían en el JWT firmado.

## Stack

FastAPI + SQLAlchemy 2.0 sobre PostgreSQL (`cinema_auth`), Redis (blacklist de
tokens y contadores de intentos de login), `python-jose` (JWT), `passlib[bcrypt]`
(hash de contraseña), `aiokafka`. Puerto **8005**.

## API

Prefijo `/api/v1/auth`.

| Método | Ruta | Propósito |
|---|---|---|
| POST | `/register` | Crea un usuario nuevo (`role=customer` por defecto) |
| POST | `/login` | Devuelve access + refresh token. Tras varios intentos fallidos dispara reseteo de contraseña por email (ver Eventos Kafka) |
| POST | `/logout` | Invalida el token actual (blacklist en Redis) |
| POST | `/logout-all` | Invalida todas las sesiones activas del usuario |
| POST | `/refresh` | Emite un nuevo access token a partir de un refresh token válido |
| GET | `/me` | Perfil del usuario autenticado |
| PUT | `/password` | Cambia la contraseña (requiere la actual) |
| GET | `/verify-token` | Uso interno: otros servicios validan un token (incluye chequeo de blacklist) |
| POST | `/password-reset/request` | «¿Olvidaste tu contraseña?»: envía el correo, uno cada 15 minutos por cuenta |
| POST | `/password-reset/confirm` | Confirma el reseteo con el token de un solo uso recibido por correo |

## Eventos Kafka

- **Publica** `auth.password_reset_requested` — cuando alguien pulsa «¿Olvidaste tu contraseña?» o falla varias veces
  seguidas sobre una cuenta activa. `notification-service` lo consume para enviar el correo.
- **Consume** `user.deactivated` — publicado por `user-service` cuando se
  desactiva una cuenta; marca `is_active=false` en `cinema_auth` para
  invalidar sesiones futuras de ese usuario.

Payloads completos y semántica de saga en
`../kafka-schemas-cinema/event_contracts_operativos.md`. Kafka apunta a
Confluent Cloud incluso en desarrollo — no hay broker local (ver
`../IMPLEMENTATION-GUIDE.md` Fase 3).

**Cada evento se valida antes de procesarlo** contra el schema de su topic (`app/kafka/contracts.py`). Si no lo
cumple, va a `<topic>.dlq` con el campo que falló, sin el valor recibido. Se ignoran los campos que el schema no
conoce, para que un productor pueda agregar uno opcional sin romper este servicio. Las copias de
`app/kafka/schemas/` vienen de `kafka-schemas-cinema`: se actualizan allá con `python copias.py`, no a mano aquí.

Los eventos `user.*` que publica llevan el id del usuario como clave: si se desactiva y se reactiva seguido, Kafka
los entrega en ese orden.

## Variables de entorno clave

| Variable | Requerida | Uso |
|---|---|---|
| `DATABASE_URL` | Sí | Conexión a `cinema_auth` |
| `JWT_PRIVATE_KEY` | Sí | Clave privada RSA (PEM, 2048 bits o más) con que solo auth firma los tokens (RS256). Los demás servicios validan con la pública, en `GET /api/v1/auth/jwks.json`. Puede ir en una línea con `\n` |
| `JWT_ISSUER` | No (`cinemaplus-auth`) | Emisor que llevan los tokens y que los demás exigen |
| `JWT_EXPIRE_MINUTES` | No (`30`) | Vigencia del access token |
| `REDIS_URL` | No (vacío = blacklist deshabilitada, logout no invalida tokens) | Blacklist de tokens y contadores de intentos |
| `KAFKA_ENABLED` | No (`false`) | Habilita producer y consumer de Kafka |
| `KAFKA_BOOTSTRAP_SERVERS` / `KAFKA_API_KEY` / `KAFKA_API_SECRET` | Si `KAFKA_ENABLED=true` | Credenciales de Confluent Cloud |

Ver `.env.example` para la plantilla completa y `../IMPLEMENTATION-GUIDE.md`
Fase 4 para el procedimiento de setup end-to-end (bases de datos + Kafka).

## Dependencias

Ninguna llamada saliente a otros microservicios. Es un servicio "hoja" desde
el punto de vista HTTP — los demás lo consultan a él (`verify-token`), no al
revés.

## Correr en local

```bash
uvicorn app.main:app --reload --port 8005
```

Requiere `DATABASE_URL` apuntando a un Postgres con la tabla `users` creada
y, opcionalmente, `REDIS_URL`. En la práctica se levanta junto al resto del
stack vía `../infra-cinema/docker-compose.dev.yml` — ver
`../IMPLEMENTATION-GUIDE.md` para el procedimiento completo.

## Pruebas

`tests/` prueba la API de punta a punta contra un Postgres y un Redis desechables: vacía las tablas y Redis antes de cada
prueba. Cubre registro, inicio de sesión y su límite de intentos, tokens (un refresh no abre la API y «cerrar todas las
sesiones» también lo invalida), cambio y restablecimiento de la contraseña, Redis caído y los eventos de Kafka.

```bash
docker run -d --rm --name pruebas-pg -p 127.0.0.1:55432:5432 -e POSTGRES_USER=ci -e POSTGRES_PASSWORD=ci -e POSTGRES_DB=ci postgres:16-alpine
docker run -d --rm --name pruebas-redis -p 127.0.0.1:56379:6379 redis:7-alpine
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://ci:ci@localhost:55432/ci TEST_REDIS_URL=redis://localhost:56379/15 pytest -q
```

Con `--cov` al final se mide la cobertura, ramas incluidas (`.coveragerc`). El CI la exige: mínimo 80 %, y publica
`coverage.xml` como artefacto «cobertura».

Las pruebas ignoran `DATABASE_URL`, `REDIS_URL` y el `.env`, y solo aceptan una base llamada `ci` o con `test` en el
nombre: nunca tocan la de desarrollo. En CI corren en el job
«Calidad y build», con Postgres y Redis como contenedores del job.

## Trazas

Cada petición recibe un `trace_id` (OpenTelemetry) que sigue por HTTP y por Kafka en el encabezado W3C `traceparent`.
Sale en cada línea de log (`trace_id=…`) y vuelve al cliente en `X-Request-Id`: con él se encuentra la misma compra en
los logs de todos los servicios. Los eventos de la outbox guardan la traza de quien los generó (`trace_context`) y
salen con ella. Cada mensaje que consume se procesa dentro de la traza de quien lo publicó. Con
`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` (lo pone `infra-cinema/docker-compose.monitoring.yml`) las trazas se envían a
Jaeger; sin ella, el id igual viaja. Código en `app/core/telemetry.py`.

## Flujo de trabajo: Gitflow

| Rama        | Sale de   | Entra a (vía PR)         | Método en GitHub | Para |
| ----------- | --------- | ------------------------ | ---------------- | ---- |
| `main`      | —         | —                        | —                | Lo que está en producción. Cada merge es una versión. |
| `develop`   | `main`    | —                        | —                | Integración de lo próximo a publicar. Rama por defecto. |
| `feature/*` | `develop` | `develop`                | **Squash**       | Una funcionalidad o cambio: `feature/mi-cambio`. |
| `release/*` | `develop` | `main` y luego `develop` | **Merge** a `main`; **Squash** a `develop` | Preparar una versión: `release/1.0.0`. Solo ajustes finales. |
| `hotfix/*`  | `main`    | `main` y luego `develop` | **Merge** a `main`; **Squash** a `develop` | Corrección urgente en producción. |

- **Nadie hace push directo** a `main` ni a `develop`: todo entra por pull request, con los checks de CI en verde.
- **En `develop` se usa squash:** cada feature queda como un solo commit con el título del PR.
- **En `main` se usa merge commit:** cada release o hotfix queda visible como una unidad.
- **Todavía no hay releases:** la app no está completa, así que `main` se queda como está hasta el
  primer `release/*`. Desde entonces, cada versión se etiqueta en `main` (`git tag -a v1.0.0`) con
  [versionado semántico](https://semver.org/lang/es/).

```bash
git switch develop && git pull
git switch -c feature/mi-cambio
# ...commits...
git push -u origin feature/mi-cambio   # abrir PR hacia develop → Squash and merge
```

## CI/CD

GitHub Actions (`.github/workflows/`) corre en cada PR hacia `main` o `develop`. Los rulesets exigen
estos checks; si se renombra un job, hay que actualizar `.github/rulesets/*.json`.

| Check | Qué revisa |
| ----- | ---------- |
| `Lint` | Ruff con las reglas de `ruff.toml`. |
| `Calidad y build` | Instala las dependencias, compila todo el código y carga la app con configuración falsa (sin base de datos ni Kafka). |
| `Imagen Docker` | Construye la imagen y comprueba que la app carga dentro de ella, sin red. |

Con cada push a `develop` o `main` (es decir, al fusionar un PR), y solo si pasaron los checks, se
publica en Docker Hub **la misma imagen que se probó** (no se reconstruye):

- `develop` → `<usuario>/auth-service-cinema:develop` y `:<sha>`
- `main` → `<usuario>/auth-service-cinema:latest` y `:<sha>`

El flujo no despliega en ningún servicio (tampoco en Render): solo publica la imagen.

### Configuración en GitHub (una vez)

- **Rulesets:** `main` y `develop` se protegen importando `.github/rulesets/main.json` y
  `.github/rulesets/develop.json` en *Settings → Rules → Rulesets → Import a ruleset*. Exigen PR, los
  checks de la tabla de arriba, y no permiten borrar la rama ni forzar pushes. `main` solo acepta
  merge commit y `develop` solo squash.
- **Settings → General:** rama por defecto `develop`; permitir merge commits y squash (no rebase);
  activar *Automatically delete head branches*.
- **Secrets** (*Settings → Secrets and variables → Actions*): `DOCKER_USERNAME` y `DOCKER_TOKEN`
  (token de acceso de Docker Hub con permiso de escritura).
