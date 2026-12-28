"""Aussendungen: nächster Versand

Bestehende Aussendungen bekommen ihren nächsten Termin aus letzter Ausführung
plus Abstand, verschoben in die Zukunft. So ist direkt nach dem Update keine
fällig. Nie ausgeführte starten einen vollen Abstand nach dem Update.

Vor einem downgrade alle Aussendungen pausieren: v2.3 richtet sich wieder nach
last_run und sendet sonst womöglich sofort.

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-12-28 10:00:00.000000

"""
from datetime import datetime, timedelta, timezone

from alembic import op
import sqlalchemy as sa

revision = 'd0e1f2a3b4c5'
down_revision = 'c9d0e1f2a3b4'
branch_labels = None
depends_on = None


def _tage(frequenz):
    woerter = {'daily': 1, 'weekly': 7, 'monthly': 30, 'yearly': 365}
    if frequenz in woerter:
        return woerter[frequenz]
    try:
        tage = int(frequenz)
    except ValueError:
        return 7
    return tage if 1 <= tage <= 3650 else 7


def upgrade():
    op.add_column('aussendung', sa.Column('next_run', sa.DateTime(timezone=True), nullable=True))

    aussendung = sa.table(
        'aussendung',
        sa.column('id', sa.Integer),
        sa.column('frequenz', sa.String),
        sa.column('last_run', sa.DateTime(timezone=True)),
        sa.column('next_run', sa.DateTime(timezone=True)),
    )
    verbindung = op.get_bind()
    jetzt = datetime.now(timezone.utc)
    zeilen = verbindung.execute(
        sa.select(aussendung.c.id, aussendung.c.frequenz, aussendung.c.last_run)
    ).all()
    for zeile in zeilen:
        abstand = timedelta(days=_tage(zeile.frequenz))
        termin = (zeile.last_run or jetzt) + abstand
        if termin <= jetzt:
            termin += abstand * ((jetzt - termin) // abstand + 1)
        verbindung.execute(
            aussendung.update().where(aussendung.c.id == zeile.id).values(next_run=termin)
        )


def downgrade():
    op.drop_column('aussendung', 'next_run')
