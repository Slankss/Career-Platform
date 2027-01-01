"""İki adımlı doğrulama, hesap kilidi ve terminal yapay zekâ izni sütunları.

Revision ID: 0003_mfa_kilit_ai_izni
Revises: 0002_sayfa_takibi
Create Date: 2027-01-01 00:00:00.000000

Yalnız sütun eklenir: `users` tablosu yeniden oluşturulmaz (SQLite'ta yeniden oluşturma, yabancı anahtar
basamaklamasıyla bağlı satırları silebilir). Bu yüzden NOT NULL sütunların varsayılanı düz metin sabitidir.
"""
from alembic import op
import sqlalchemy as sa


revision = '0003_mfa_kilit_ai_izni'
down_revision = '0002_sayfa_takibi'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('mfa_secret_enc', sa.Text(), nullable=True))
    op.add_column('users', sa.Column('mfa_recovery_enc', sa.Text(), nullable=True))
    op.add_column('users', sa.Column('mfa_enabled_at', sa.DateTime(), nullable=True))
    op.add_column('users', sa.Column('mfa_last_step', sa.Integer(), nullable=True))
    op.add_column('users', sa.Column('failed_logins', sa.Integer(), server_default='0', nullable=False))
    op.add_column('users', sa.Column('locked_at', sa.DateTime(), nullable=True))
    op.add_column('users', sa.Column('ai_terminal_allowed', sa.Boolean(), server_default='0', nullable=False))


def downgrade():
    for name in (
        'ai_terminal_allowed',
        'locked_at',
        'failed_logins',
        'mfa_last_step',
        'mfa_enabled_at',
        'mfa_recovery_enc',
        'mfa_secret_enc',
    ):
        op.drop_column('users', name)
