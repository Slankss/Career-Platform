"""Alembic ortamı (Flask-Migrate): `flask --app wsgi db upgrade | check | migrate`.

Bağlantı ve model üst verisi çalışan Flask uygulamasından alınır; `alembic.ini` yalnız betik konumu içindir.

- Günlük ayarına dokunulmaz (`fileConfig` çağrılmaz): uygulamanın maskeleyen biçimleyicisi geçerli kalır.
- `job_postings_fts` (FTS5 sanal tablosu) ve gölge tabloları modellerde yoktur; göç dosyası elle kurar,
  otomatik karşılaştırma bunları yok sayar (`flask db check` temiz kalsın diye).
- `UTCDateTime` göç dosyasına `sa.DateTime()` olarak yazılır: göçler uygulama kodunu içe aktarmaz.
"""

import logging

from alembic import context
from flask import current_app

config = context.config
logger = logging.getLogger("alembic.env")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)-5.5s [%(name)s] %(message)s")
logging.getLogger("alembic").setLevel(logging.INFO)

#: Modellerde karşılığı olmayan, göç dosyasının elle yönettiği tablolar (önek eşleşmesi: FTS5 gölge tabloları).
UNMANAGED_TABLE_PREFIXES = ("job_postings_fts",)


def get_engine():
    return current_app.extensions["migrate"].db.engine


def get_metadata():
    return current_app.extensions["migrate"].db.metadata


config.set_main_option(
    "sqlalchemy.url", get_engine().url.render_as_string(hide_password=False).replace("%", "%%")
)


def include_name(name, type_, parent_names):
    if type_ == "table" and name is not None:
        return not name.startswith(UNMANAGED_TABLE_PREFIXES)
    return True


def render_item(type_, obj, autogen_context):
    """Uygulamaya özgü sütun türlerini göç dosyasına düz SQLAlchemy türü olarak yazar."""
    if type_ == "type" and type(obj).__module__.startswith("app."):
        impl = getattr(obj, "impl", None)
        if impl is not None:
            return f"sa.{type(impl).__name__}()"
    return False


def run_migrations_offline():
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=get_metadata(),
        literal_binds=True,
        include_name=include_name,
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    def process_revision_directives(context_, revision, directives):
        # Şemada değişiklik yokken boş göç dosyası üretilmez.
        if getattr(config.cmd_opts, "autogenerate", False):
            script = directives[0]
            if script.upgrade_ops.is_empty():
                directives[:] = []
                logger.info("Şemada değişiklik yok.")

    conf_args = dict(current_app.extensions["migrate"].configure_args)
    conf_args.setdefault("process_revision_directives", process_revision_directives)
    conf_args.setdefault("include_name", include_name)
    conf_args.setdefault("render_item", render_item)
    conf_args.setdefault("compare_type", True)
    conf_args.setdefault("compare_server_default", True)

    with get_engine().connect() as connection:
        context.configure(connection=connection, target_metadata=get_metadata(), **conf_args)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
