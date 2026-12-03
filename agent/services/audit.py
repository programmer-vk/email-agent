from sqlalchemy.orm import Session

from agent.models import AuditLog


def log(s: Session, action: str, actor_id: int | None = None, target: str | None = None,
        details: str | None = None) -> None:
    s.add(AuditLog(actor_id=actor_id, action=action, target=target, details=details))
