"""Tabelle mail: Warteschlange und Versandprotokoll

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
Create Date: 2026-12-28 11:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'e1f2a3b4c5d6'
down_revision = 'd0e1f2a3b4c5'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'mail',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('art', sa.Text(), nullable=False),
        sa.Column('erstellt_am', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('empfaenger', sa.Text(), nullable=True),
        sa.Column('empfaenger_name', sa.Text(), nullable=True),
        sa.Column('betreff', sa.Text(), nullable=False),
        sa.Column('daten', sa.Text(), nullable=True),
        sa.Column('fehler', sa.Text(), nullable=True),
        sa.Column('gesendet_am', sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_table('mail')
