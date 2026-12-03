from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.db import utcnow
from agent.models import BUCKETS, Label


def set_label(s: Session, user_id: int, thread_id: str, message_id: str, bucket: str) -> None:
    if bucket not in BUCKETS:
        raise ValueError(f"bad bucket {bucket}")
    row = s.scalar(select(Label).where(Label.user_id == user_id, Label.message_id == message_id))
    if row is None:
        row = Label(user_id=user_id, thread_id=thread_id, message_id=message_id)
        s.add(row)
    row.bucket = bucket
    row.updated_at = utcnow()


def labels_for(s: Session, user_id: int) -> dict[str, str]:
    """message_id -> bucket"""
    return {l.message_id: l.bucket for l in s.scalars(select(Label).where(Label.user_id == user_id))}
