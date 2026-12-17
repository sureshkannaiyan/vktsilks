# Database migrations

Run from the `backend` directory after configuring `.env`:

```bash
alembic upgrade head
```

Create future revisions after model changes:

```bash
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```

The initial revision creates the current SQLAlchemy metadata. Review generated migrations before applying them to production. Do not use the Super Admin bootstrap utility as a substitute for migrations in production.
