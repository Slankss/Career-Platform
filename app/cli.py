"""Komut satırı: `flask --app wsgi users|invites|tick|init-db|legacy-import ...`."""

from __future__ import annotations

from pathlib import Path

import click
from flask import Flask
from flask.cli import AppGroup, with_appcontext

from app.core.errors import DomainError
from app.core.tasks import periodic_jobs, run_periodic_once
from app.extensions import db

users_cli = AppGroup("users", help="Kullanıcı yönetimi.")
invites_cli = AppGroup("invites", help="Davet yönetimi.")
legacy_cli = AppGroup(
    "legacy-import",
    help="Eski tek kullanıcılı posta aracının verisini bir kullanıcının hesabına aktarır.",
)


def _prompt_password() -> str:
    return click.prompt("Parola", hide_input=True, confirmation_prompt="Parola (yeniden)")


def _fail(error: DomainError) -> None:
    raise click.ClickException(error.message)


@users_cli.command("create")
@click.argument("email")
@click.option("--admin", "is_admin", is_flag=True, help="Yönetici olarak oluştur.")
@click.option("--name", "display_name", default="", help="Görünen ad.")
def users_create(email: str, is_admin: bool, display_name: str) -> None:
    """Kullanıcı oluşturur; parola etkileşimli sorulur (komut satırına yazılmaz)."""
    from app.modules.auth import service

    password = _prompt_password()
    try:
        user = service.create_user(email, password, display_name=display_name, is_admin=is_admin)
    except DomainError as exc:
        db.session.rollback()
        _fail(exc)
        return
    role = "yönetici" if user.is_admin else "kullanıcı"
    click.echo(f"Oluşturuldu: {user.email} ({role}, id={user.id})")


@users_cli.command("list")
def users_list() -> None:
    """Kullanıcıları listeler."""
    from sqlalchemy import select

    from app.models.user import User

    rows = db.session.scalars(select(User).order_by(User.id)).all()
    if not rows:
        click.echo("Kullanıcı yok. İlk yöneticiyi `flask users create --admin E-POSTA` ile oluşturun.")
        return
    for user in rows:
        flags = ", ".join(
            flag
            for flag, on in (
                ("yönetici", user.is_admin),
                ("pasif", not user.is_active),
                ("kilitli", user.locked_at is not None),
                ("doğrulama yok", not user.mfa_enabled),
                ("terminal yz", user.ai_terminal_allowed),
            )
            if on
        )
        click.echo(f"{user.id}\t{user.email}\t{user.display_name}\t{flags}")


@users_cli.command("unlock")
@click.argument("email")
def users_unlock(email: str) -> None:
    """Hatalı giriş denemeleri yüzünden kilitlenen hesabın kilidini kaldırır.

    Tek yönetici kilitlendiğinde arayüzden açacak kimse kalmaz; bu komut sunucuda çalıştırılır.
    """
    from app.core import audit
    from app.modules.auth import service

    user = service.get_user_by_email(email)
    if user is None:
        raise click.ClickException("Bu e-posta adresiyle kullanıcı yok.")
    service.unlock(user)
    audit.record("admin.account_unlocked", target_type="user", target_id=user.id, data={"via": "cli"})
    db.session.commit()
    click.echo(f"Kilit kaldırıldı: {user.email}")


@users_cli.command("reset-mfa")
@click.argument("email")
def users_reset_mfa(email: str) -> None:
    """İki adımlı doğrulamayı sıfırlar; kullanıcı sonraki girişinde yeniden kurar."""
    from app.core import audit
    from app.modules.auth import service

    user = service.get_user_by_email(email)
    if user is None:
        raise click.ClickException("Bu e-posta adresiyle kullanıcı yok.")
    service.mfa_clear(user)
    audit.record("admin.mfa_reset", target_type="user", target_id=user.id, data={"via": "cli"})
    db.session.commit()
    click.echo(f"İki adımlı doğrulama sıfırlandı: {user.email}")


@users_cli.command("set-password")
@click.argument("email")
def users_set_password(email: str) -> None:
    """Kullanıcının parolasını değiştirir; açık oturumları kapanır."""
    from app.modules.auth import service

    user = service.get_user_by_email(email)
    if user is None:
        raise click.ClickException("Bu e-posta adresiyle kullanıcı yok.")
    password = _prompt_password()
    try:
        service.set_password(user, password)
    except DomainError as exc:
        db.session.rollback()
        _fail(exc)
        return
    click.echo(f"Parola değiştirildi: {user.email}")


@invites_cli.command("create")
@click.option("--email", default=None, help="Davet yalnız bu adresle kullanılabilsin.")
@click.option("--days", default=7, show_default=True, type=int, help="Geçerlilik süresi (gün).")
def invites_create(email: str | None, days: int) -> None:
    """Tek kullanımlık kayıt daveti üretir ve kayıt yolunu yazdırır."""
    from app.modules.auth import service

    try:
        invite = service.create_invite(None, email=email, days=days)
    except DomainError as exc:
        db.session.rollback()
        _fail(exc)
        return
    click.echo(f"Davet yolu: /auth/register/{invite.token}")
    click.echo(f"Son kullanma: {invite.expires_at.isoformat(timespec='minutes')}")


@legacy_cli.command("run")
@click.option(
    "--db",
    "db_path",
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Eski aracın SQLite dosyası (mailer.db). Salt-okunur açılır, değiştirilmez.",
)
@click.option("--user", "user_email", required=True, help="Verinin aktarılacağı var olan hesabın e-postası.")
@click.option("--dry-run", is_flag=True, help="Aynı özeti yazdırır, hiçbir şey yazmaz.")
@click.option(
    "--uploads",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Eski ek dosyalarının klasörü (eski data/uploads). Verilmezse şablon ekleri atlanır.",
)
@click.option(
    "--timezone",
    default=None,
    help="Eski kayıtlardaki dilimsiz saatlerin dilimi (varsayılan: kullanıcının saat dilimi). "
    "Eski araç Docker içinde TZ tanımsız çalıştıysa UTC verin.",
)
@click.option("--verbose", is_flag=True, help="Atlanan kayıtları adres ve adlarıyla listeler.")
def legacy_import_run(
    db_path: Path,
    user_email: str,
    dry_run: bool,
    uploads: Path | None,
    timezone: str | None,
    verbose: bool,
) -> None:
    """Eski veriyi aktarır: şirketler, adresler, etiketler, şablonlar, ekler, gönderim geçmişi.

    Yinelenebilir (ikinci çalıştırma yeni kayıt açmaz), tek işlemdir (hata olursa hiçbir şey yazılmaz),
    e-posta göndermez ve parola ya da API anahtarı aktarmaz. Çıktı, --verbose verilmedikçe adres ve ad
    içermez.
    """
    from app.legacy_import import ImportOptions, LegacyImportError, run_import
    from app.legacy_import.report import render
    from app.modules.auth import service

    user = service.get_user_by_email(user_email)
    if user is None:
        raise click.ClickException("Bu e-posta adresiyle kullanıcı yok. Önce hesabı oluşturun.")
    options = ImportOptions(
        db_path=db_path, user_id=user.id, dry_run=dry_run, uploads=uploads, timezone=timezone
    )
    try:
        summary = run_import(options)
    except LegacyImportError as exc:
        # Bu iletiler içe aktarma kodunda yazılır; adres ya da ad içermez.
        raise click.ClickException(f"{exc.message} Hiçbir şey yazılmadı.") from exc
    except Exception as exc:
        # Servis hatalarının iletisi şirket adı ya da adres içerebilir: yalnız --verbose ile gösterilir.
        detail = f" {exc}" if verbose else " Ayrıntı için --verbose ile yeniden çalıştırın."
        raise click.ClickException(
            f"Aktarım yarıda kesildi ({type(exc).__name__}); hiçbir şey yazılmadı.{detail}"
        ) from exc
    click.echo(render(summary, verbose=verbose))


@click.command("tick")
@click.option("--job", "names", multiple=True, help="Yalnız adı verilen periyodik iş(ler).")
@click.option("--list", "list_only", is_flag=True, help="Kayıtlı periyodik işleri listele, çalıştırma.")
@with_appcontext
def tick(names: tuple[str, ...], list_only: bool) -> None:
    """Periyodik işleri bir kez çalıştırır (immediate kipte zamanlayıcı yerine)."""
    if list_only:
        for job in periodic_jobs():
            click.echo(f"{job.name}\t{job.minutes} dk")
        return
    results = run_periodic_once(list(names) or None)
    if not results:
        click.echo("Çalıştırılacak periyodik iş yok.")
        return
    for name, outcome in results.items():
        click.echo(f"{name}\t{outcome}")
    if any(outcome.startswith("error") for outcome in results.values()):
        raise click.exceptions.Exit(1)


#: Modellerde karşılığı olmayan, göç dosyasının elle kurduğu tablolar (`migrations/env.py` ile aynı liste).
UNMANAGED_TABLE_PREFIXES = ("job_postings_fts",)


def schema_state() -> str:
    """Veritabanının göç durumu: `empty` (tablo yok), `versioned` (Alembic sürümü kayıtlı) ya da
    `unversioned` (tablolar var ama sürüm kaydı yok: göç sisteminden önce `create_all` ile kurulmuş)."""
    from sqlalchemy import inspect, text

    tables = set(inspect(db.engine).get_table_names())
    if "alembic_version" in tables:
        with db.engine.connect() as connection:
            if connection.execute(text("SELECT count(*) FROM alembic_version")).scalar():
                return "versioned"
    return "unversioned" if tables & set(db.metadata.tables) else "empty"


def schema_differences() -> list[object]:
    """Modeller ile veritabanı şeması arasındaki farklar (Alembic karşılaştırması); boşsa şema günceldir."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    def include_name(name: str | None, type_: str, _parents: object) -> bool:
        if type_ == "table" and name is not None:
            return name != "alembic_version" and not name.startswith(UNMANAGED_TABLE_PREFIXES)
        return True

    with db.engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "include_name": include_name}
        )
        return list(compare_metadata(context, db.metadata))


@click.command("init-db")
@with_appcontext
def init_db() -> None:
    """Veritabanı şemasını son göç sürümüne getirir (`flask db upgrade`); boş veritabanını kurar.

    Var olan veriye dokunmaz. Göç sisteminden önce kurulmuş bir veritabanı, şeması güncel modellerle
    birebir aynıysa son sürüm olarak işaretlenir; değilse hiçbir şey değiştirilmeden hata verilir.
    """
    import flask_migrate

    state = schema_state()
    if state == "unversioned":
        differences = schema_differences()
        if differences:
            raise click.ClickException(
                "Bu veritabanı göç sisteminden önce kurulmuş ve şeması güncel modellerle uyuşmuyor "
                f"({len(differences)} fark). Hiçbir şey değiştirilmedi. Veriyi yedekleyin; şemayı elle "
                "eşitledikten sonra `flask --app wsgi db stamp head` çalıştırın ya da boş bir DATA_DIR ile "
                "yeniden kurun."
            )
        flask_migrate.stamp()
        click.echo("Var olan şema güncel; son göç sürümü olarak işaretlendi.")
    else:
        flask_migrate.upgrade()
    click.echo("Tablolar hazır.")


def init_app(app: Flask) -> None:
    app.cli.add_command(users_cli)
    app.cli.add_command(invites_cli)
    app.cli.add_command(legacy_cli)
    app.cli.add_command(tick)
    app.cli.add_command(init_db)
