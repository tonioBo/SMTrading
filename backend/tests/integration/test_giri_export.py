"""E19: the started / skipped count per agent and day for Sestante, the nightly export's type
«giri» (one row per agent and Rome day). Sent only with `app_settings["neurograph_giri"]` on (Sestante
switches the new type on at its end first) and only from the first day with a controlled run;
the three existing files are unchanged."""

from datetime import UTC, date, datetime, timedelta

from smtrading.giri.models import Giro
from smtrading.neurograph import export, sender
from smtrading.risk.models import AppSetting

DAY = date(2034, 7, 12)  # a Wednesday far from any committed row
FIRE = datetime(2034, 7, 12, 9, 0, tzinfo=UTC)  # 11:00 Rome (summer time)


def _giro(rid, fire, esito, agente, perche=None):
    return Giro(routine_id=rid, routine="r", agente=agente, fire_at=fire, esito=esito, perche=perche,
                motivi=[], controlli={})


async def test_giri_rows_and_plan(db_session):
    db_session.add_all([
        _giro("rm", FIRE - timedelta(hours=2), "partito", "Risk Manager", "primo_del_giorno"),
        _giro("rm", FIRE, "saltato", "Risk Manager", "niente"),
        _giro("pm", FIRE, "partito", "Portfolio Manager", "controllo"),
        _giro("pm", FIRE + timedelta(hours=1), "saltato", "Portfolio Manager", "niente"),
        _giro("pm", FIRE + timedelta(hours=2), "perso", "Portfolio Manager"),
        _giro("rm", FIRE + timedelta(days=1), "saltato", "Risk Manager", "niente"),  # the next day
    ])
    await db_session.flush()
    rows = await export.build_rows(db_session, "giri", DAY, tz=export.ROME)
    assert rows == [
        {"schema": 1, "giorno": "2034-07-12", "agente": "Portfolio Manager", "previsti": 3, "partiti": 1,
         "saltati": 1, "non_decisi": 1, "partiti_per_motivo": {"controllo": 1}},
        {"schema": 1, "giorno": "2034-07-12", "agente": "Risk Manager", "previsti": 2, "partiti": 1,
         "saltati": 1, "non_decisi": 0, "partiti_per_motivo": {"primo_del_giorno": 1}},
    ]
    days = [DAY - timedelta(days=1), DAY, DAY + timedelta(days=1)]
    plan = await sender._plan(db_session, days)
    assert {k for k, _, _ in plan} == set(export.KINDS)  # switch off: no «giri» file

    db_session.add(AppSetting(key=sender.GIRI_SETTING, value={"on": True}))
    await db_session.flush()
    plan = await sender._plan(db_session, days)
    assert [(d, v) for k, d, v in plan if k == "giri"] == [(DAY, 1), (DAY + timedelta(days=1), 1)]
    assert len([p for p in plan if p[0] != "giri"]) == 9  # the three files of each day, as before


async def test_giri_export_is_recorded(db_session):
    """Guasto 18/12 00:30: the «giri» file reached Sestante (201 «salvato», 200 «già presente») but its
    result could not be stored (`ck_neurograph_exports_kind` without 'giri'), so every night sent it again
    and the run counted it as failed. Its result is stored like the other three types."""
    from sqlalchemy import select

    from smtrading.neurograph.models import NeurographExport

    await sender._record(db_session, "giri", DAY, 1, sender.SendResult(sender.CONFIRMED, "salvato", 201, 2))
    row = (await db_session.execute(select(NeurographExport).where(
        NeurographExport.kind == "giri", NeurographExport.day == DAY))).scalar_one()
    assert (row.version, row.status, row.http_status, row.rows) == (1, "confirmed", 201, 2)
    plan = await sender._plan(db_session, [DAY])  # confirmed: not sent again (switch off or on)
    assert ("giri", DAY, 1) not in plan


async def test_export_kinds_match_db_constraint(db_session):
    """Every type of the export (`export.Kind`) is allowed by the database's `ck_neurograph_exports_kind`
    and by the model's constraint (the autogenerate comparison does not look at CHECK constraints)."""
    import re
    from typing import get_args

    from sqlalchemy import CheckConstraint, text

    from smtrading.neurograph.models import EXPORT_KINDS, NeurographExport

    kinds = set(get_args(export.Kind))
    assert kinds == set(EXPORT_KINDS) == {*export.KINDS, export.GIRI}
    definition = await db_session.scalar(text(
        "select pg_get_constraintdef(oid) from pg_constraint where conname = 'ck_neurograph_exports_kind'"))
    assert set(re.findall(r"'([a-z_]+)'", definition)) == kinds
    model = next(c for c in NeurographExport.__table__.constraints
                 if isinstance(c, CheckConstraint) and c.name == "ck_neurograph_exports_kind")
    assert set(re.findall(r"'([a-z_]+)'", str(model.sqltext))) == kinds
