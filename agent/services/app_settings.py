"""Global admin settings stored in the DB (JSON values)."""

import json

from sqlalchemy.orm import Session

from agent.db import utcnow
from agent.models import AppSetting

POLICY_THRESHOLDS = "policy_thresholds"


def get(s: Session, key: str, default=None):
    row = s.get(AppSetting, key)
    return json.loads(row.value_json) if row else default


def put(s: Session, key: str, value, actor_id: int | None = None) -> None:
    row = s.get(AppSetting, key) or AppSetting(key=key)
    row.value_json = json.dumps(value)
    row.updated_at = utcnow()
    row.updated_by = actor_id
    s.add(row)


def load_thresholds(s: Session):
    from agent.classify.policy import Thresholds

    return Thresholds.from_dict(get(s, POLICY_THRESHOLDS))
