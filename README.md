# pharma_back_py — EasyFarma API on FastAPI

A full rewrite of the **EasyFarma** pharmacy backend (`farmacia-ko2-back`, Spring Boot 3 /
Java 21) on **fully async FastAPI**. It started with the same data, the same 25 REST
endpoints and the same JSON contract — so the existing Angular frontend switched to it
without a single change. Since then, one new endpoint has replaced three of the originals.

**It is live.** Since 2026-10-12 the production frontend at `pharma.ko2-oreilly.com` is
served by this API, running on a Hetzner VPS behind Cloudflare. The Java backend was
switched off on 2026-10-17.

**Database: PostgreSQL 18, migrated from MySQL in November 2026.** The original lived on
Aiven's free MySQL plan, which Aiven retired (shutdown and deletion on 2026-12-21). The
data now lives in a PostgreSQL container on the same VPS, reached over an internal Docker
network with no published port — see [Moving from MySQL to PostgreSQL](#moving-from-mysql-to-postgresql).

**Business events, published through a transactional outbox (December 2026).** Every sale,
cancellation, stock change and article change also writes an event to an `outbox` table in the
same database transaction; a background loop inside the API sends them to Kafka in order. If
Kafka is down, sales keep working and the events wait. They are consumed by
[`pharma_events_worker_py`](https://github.com/ko2javier/pharma_events_worker_py).

## Why

The Java backend works. This is not a rescue project — it is a deliberate port, written to
learn Python the way a working codebase forces you to: every file here maps to the `.java`
file it replaces, and every deviation from the original is documented and justified rather
than quietly introduced.

## Stack

| Concern | Library | Spring equivalent |
|---|---|---|
| Web framework | `fastapi` 0.141 | `spring-boot-starter-web` |
| ASGI server | `uvicorn[standard]` | embedded Tomcat |
| Async ORM | `sqlalchemy[asyncio]` 2.0 | Hibernate / Spring Data JPA |
| PostgreSQL driver | `asyncpg` | `postgresql` JDBC (the Java used `mysql-connector-j`) |
| Validation / DTOs | `pydantic` v2 | Jakarta Validation + DTOs |
| JWT | `PyJWT` | `jjwt` |
| Password hashing | `bcrypt` | `BCryptPasswordEncoder` |
| Async HTTP client | `httpx` | `RestTemplate` |
| Event publishing (Kafka producer) | `aiokafka` | — (new: the Java never published events) |

Python 3.14. Every version pinned in `requirements.txt` — there is no
`spring-boot-starter-parent` here to decide them for you.

## Design decisions

- **Async all the way down.** One blocking call inside an `async def` freezes the event
  loop for every request, not just its own. Anything without an async version is wrapped in
  `asyncio.to_thread(...)` — `bcrypt` included: four hashes in a row block the loop for
  **821 ms** called directly, **22 ms** through a thread. Spring never had this problem
  because each request owned a Tomcat thread.
- **The connection pool is capped at 3** (`pool_size=3, max_overflow=0`), mirroring
  `hikari.maximum-pool-size=3` in the Java. It was set for the Aiven quota and kept: the
  database now shares a small VPS with ten other containers.
- **Same database, same passwords.** Spring's `$2a$` BCrypt hashes verify as-is with
  Python's `bcrypt`, so no user had to reset anything.
- **`models/` and `schemas/` are separate packages**, though Java keeps both in `model/`.
- **Every file carries its layer as a suffix** — `user_model.py`, `user_schema.py`,
  `user_repository.py`, `user_service.py`, `user_controller.py`. The idiomatic short form
  (`schemas/user.py`) was rejected on purpose: three tabs named `user.py` are
  indistinguishable in an editor.
- **`app/models/__init__.py` imports all seven entities by hand.** SQLAlchemy has no
  classpath scan: a table that nobody imported does not exist in `Base.metadata`, and
  Alembic would happily generate a migration dropping it.
- **Events can be duplicated, never lost.** An outbox row is marked as sent only after Kafka
  acknowledges it (`acks=all`). A crash in between re-sends the same `event_id`, which the
  consumer ignores. The opposite order would lose events without anyone noticing.
- **Permissions are enforced by the API, not by hidden buttons.** The Java restricted only the
  audit log: any valid token could call everything else, and the frontend just hid what each
  role should not use. Since December 2026 the API enforces those rules, and a test fails if a
  route gains or loses a restriction (`tests/test_permisos_por_rol.py`).

## Running it locally

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

cp .env.example .env               # then fill in the values
python -m app.main
```

Interactive docs at <http://localhost:8001/docs>.

Nine environment variables are required and **none has a default**: a missing one stops the
app at startup naming the variable, instead of failing later with something cryptic.

> **On Windows**, start it with `python -m app.main`, not the bare `uvicorn` command.
> uvicorn 0.36+ picks the event loop through a factory and ignores
> `set_event_loop_policy`; the Windows default (`ProactorEventLoop`) could not do MySQL's
> mid-connection TLS upgrade, and the failure surfaced as an unhelpful
> `OSError [WinError 87]`. `app/main.py` pins `asyncio:SelectorEventLoop`, which is also
> the Linux default, so it is one line for both systems — kept after the move to
> PostgreSQL so the app and the integration tests run on the same loop.
>
> Locally you need a PostgreSQL to point `DB_*` at. The quickest is a throwaway container
> loaded with the same schema the tests use:
> `docker run -d --name pharma-db -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=pharma -p 127.0.0.1:5432:5432 postgres:18.7-alpine`,
> then `psql` the file `tests/schema.sql` into it.

## Tests

```bash
pytest -q                 # 291 tests, ~8 s, no network and no database
pytest -m integration     # 76 tests against real PostgreSQL and Kafka in Docker (Testcontainers), ~45 s
```

Every external boundary is mocked in the default run: it never opens a connection to
the database, to AEMPS or to the AI service.

**Integration tests run against the real schema, not one generated from the models.** The
database schema was created by hand (`ddl-auto=none` in the original Java backend), and the
ORM models deliberately declare no foreign keys, so `create_all()` would build a database
without the `ON DELETE CASCADE` rules that matter most. Instead, `tests/schema.sql` is the
production DDL — the very file the production database was created from — loaded into a
throwaway PostgreSQL container of the **exact same version** (18.7). Until the migration it
was the MySQL DDL dumped with `SHOW CREATE TABLE`, and the suite ran on both MySQL 8.0 and
8.4. They are excluded from the default run with a pytest marker, so the fast suite does
not need Docker.

**The suite was tested against itself.** Five real bugs were injected one at a time — an
auth gate removed from `/articulos`, `require_role` comparing against the wrong role
prefix, a 24-hour token instead of 10, a SELLER allowed to create users, a 204 where the
contract says 200 — and each one turned the suite red. A green suite that has never been
shown to fail proves nothing.

## Deployment

```
browser ──https──▶ Cloudflare ──https──▶ nginx (VPS) ──http──▶ container :8001
```

Every push to `master` goes to production through `.github/workflows/deploy.yml`, and
nothing reaches the server without passing both test suites:

```
push ──┬──▶ tests         291 unit and contract tests, mocked database
       └──▶ integration   real PostgreSQL 18.7 and Kafka 3.7 via Testcontainers
                 │  both must pass
                 ▼
            build-and-push   image to ghcr.io, tagged `latest` and the commit SHA
                 │
                 ▼
            deploy           SSH into the VPS, pull that SHA, restart, wait for a 200
```

The two test jobs run in parallel, so the pipeline waits for the slower one rather than
for both. The deploy uses the commit SHA, not `latest`, so the running container always
says exactly which code it is — and rolling back is the same command with the previous SHA.
If the API does not answer 200 within 30 seconds of the restart, the job fails and prints
the container's last log lines.

The server pulls the image; it never builds. The `docker-compose.yml` here is the one
running in production — it joins two external Docker networks: one to reach the AI
microservice by container name, and `ko2-db` to reach the database, which belongs to
another Compose project (`server-infrastructure`). Changes to that file or to the server's `.env` are still
applied by hand: the pipeline only swaps the image.

## Moving from MySQL to PostgreSQL

The hard part was not the driver swap — that is one line in `requirements.txt` and one in
`config.py`, because the ORM hides the dialect. It was keeping behaviour that MySQL gave
for free and that nothing in the code mentioned:

- **Case- and accent-insensitive text.** MySQL's `utf8mb4_general_ci` collation made
  `ibuprofeno` find `Ibuprofeno` and `cafeina` find `Cafeína` — in `=`, in `LIKE` and in
  `UNIQUE` — so the login, the product search and the duplicate-username check all relied on
  it silently. PostgreSQL compares exactly. The usual advice is the `citext` type, and it
  **does not work here**: SQLAlchemy's asyncpg dialect sends every parameter with an explicit
  cast (`$1::VARCHAR`), and `citext = varchar` resolves to a case-sensitive `text = text`.
  Measured: with `citext`, logging in as `Tester` no longer finds the user `tester`. The
  schema uses a nondeterministic ICU collation instead (`und-u-ks-level1`), declared on each
  column, which wins over the parameter's type — and PostgreSQL 18 is the first version that
  allows `LIKE` on such a collation. `tests/integration/test_collation_postgres.py` pins all
  of it, and was shown to fail both without the collation and with `citext`.
- **`CHAR` padding.** MySQL strips the trailing spaces of a `char(13)` on read; PostgreSQL
  returns them. The 13-digit product codes became `varchar(13)`.
- **Enums and identities.** MySQL's inline `enum(...)` became a named PostgreSQL type with
  the exact name SQLAlchemy casts to; `AUTO_INCREMENT` became `GENERATED BY DEFAULT AS
  IDENTITY`, so the imported ids could be kept, with each sequence moved past the highest id
  after the load.

## Documentation

- **[`ESTRUCTURA.md`](ESTRUCTURA.md)** — the full build log, in Spanish: the directory tree
  annotated with the originating `.java` file, a Spring → FastAPI mapping table, all 25
  endpoints, and the 14 construction steps with what each one taught. Read it before
  touching the code.
- **[`.env.example`](.env.example)** — the nine required variables.

## Original project

`farmacia-ko2-back` — Spring Boot 3, Java 21, MySQL on Aiven. This repository replicated
its 25 REST endpoints and its data model; three have since been replaced (see below). Where behaviour differs, it is deliberate and
documented in `ESTRUCTURA.md` — for instance, AEMPS query parameters are URL-encoded here,
where the Java concatenated them into the URL. The two that change what the data looks like:

- **Deleting a product is a soft delete.** The Java issued a real `DELETE`, and an
  `ON DELETE CASCADE` foreign key silently took the product's whole sales history with it.
  Here the product is flagged `enabled = false`: it disappears from every listing, its sales
  stay. Users already worked this way.
- **Cancelling a sale returns the units to stock**, in the same transaction that records the
  cancellation — also for a product that has since been retired. The Java recorded the
  cancellation and left the stock untouched.

One endpoint is new, and it replaced three. **`POST /ventas/ticket` sells and updates the stock in one transaction**,
with the product rows locked and the price taken from the database. The original needed two
requests, so a closed tab between them left a sale that never reached the stock. Once the
frontend had moved to it, `/ventas/registrar`, `/ventas/registrar/list` and
`/articulos/updateStock` were removed.

Restocking is new as well. A sale refused for lack of stock is recorded, so demand for a
product that ran out is not invisible. `POST /pedidos/proponer` turns four weeks of demand
into order proposals with a plain formula plus a minimum shelf stock, and an admin approves or rejects each one. The
database itself guarantees a single open order per product.

Approved orders go to a simulated supplier (`app/proveedor`, its own container) from a
background loop. An order is marked as sent only after the supplier confirms it, so a crash
in between repeats the call instead of losing the order, and the unique order number keeps
the supplier from creating it twice. `POST /pedidos/{id}/recibir` adds the delivery to stock
and publishes the stock event in the same commit.
