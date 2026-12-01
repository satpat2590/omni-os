"""Dokim's completion ledger: read the assessment that currently decides a completion's credit.

Assessments are append-only (migration 011). The latest one for a completion, by created_at and
then id, supersedes every earlier one; nothing is edited. Writes arrive with the verification
cards; this module only reads.
"""
from contextlib import nullcontext
from typing import Dict, Optional

from .db import db


def latest_assessment(completion_id: int, *, cursor=None) -> Optional[Dict]:
    """The assessment that decides this completion's credit now, or None if it was never assessed."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT * FROM public.dokim_assessments WHERE completion_id = %s
                       ORDER BY created_at DESC, id DESC LIMIT 1""", (completion_id,))
        return cur.fetchone()
