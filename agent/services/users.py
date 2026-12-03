"""Admin user management."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.models import ROLE_DEMO, User
from agent.services import audit, auth, gmail_oauth


class UserAdminError(Exception):
    pass


def list_users(s: Session) -> list[User]:
    return list(s.scalars(select(User).where(User.role != ROLE_DEMO).order_by(User.created_at)))


def set_active(s: Session, target: User, active: bool, actor: User) -> None:
    if target.id == actor.id:
        raise UserAdminError("You can't deactivate your own account.")
    if target.is_admin and not active:
        raise UserAdminError("Admins can't be deactivated from the UI.")
    target.is_active = active
    if not active:
        auth.delete_user_sessions(s, target.id)  # signs them out everywhere
        gmail_oauth.disconnect(s, target.id, actor_id=actor.id)  # stops the agent for them
    audit.log(s, "user_activated" if active else "user_deactivated", actor_id=actor.id, target=target.email)
