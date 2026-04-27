from django.apps import AppConfig


class LeadsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "leads"
    verbose_name = "Backlink Leads"

    def ready(self):
        from django.db.backends.signals import connection_created

        def _enable_wal(sender, connection, **kwargs):
            """Enable WAL mode + busy timeout on every new SQLite connection.

            WAL (Write-Ahead Logging) allows concurrent readers and one writer
            without blocking, which is essential when multiple scan threads write
            simultaneously. busy_timeout makes writers wait up to 30s instead of
            immediately raising "database is locked".
            """
            if connection.vendor == "sqlite":
                with connection.cursor() as cur:
                    cur.execute("PRAGMA journal_mode=WAL;")
                    cur.execute("PRAGMA synchronous=NORMAL;")
                    cur.execute("PRAGMA busy_timeout=30000;")  # 30s wait on lock

        connection_created.connect(_enable_wal)
