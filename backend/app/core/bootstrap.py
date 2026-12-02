from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models.entities import User, UserRole

DEFAULT_DEMO_ACCOUNTS = (
    ("sarthakzore237@gmail.com", "Sarthak Zore", "Sarthak@123", UserRole.student, False),
    ("admin@example.com", "Administrator", "Admin@123", UserRole.admin, True),
)


def create_admin(db: Session, email: str, full_name: str, password: str) -> User:
    clean_email = email.strip().lower()
    existing = db.scalar(select(User).where(func.lower(User.email) == clean_email))
    if existing:
        existing.role = UserRole.admin
        db.commit()
        db.refresh(existing)
        return existing
    user = User(email=clean_email, full_name=full_name, password_hash=hash_password(password), role=UserRole.admin)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def ensure_default_users(db: Session) -> None:
    """Create or repair default student and admin demo accounts idempotently."""
    changed = False
    for email, full_name, password, role, force_sync in DEFAULT_DEMO_ACCOUNTS:
        user = db.scalar(select(User).where(func.lower(User.email) == email))
        if not user:
            db.add(
                User(
                    email=email,
                    full_name=full_name,
                    password_hash=hash_password(password),
                    role=role,
                )
            )
            changed = True
        elif force_sync or not user.password_hash:
            if force_sync:
                user.role = role
            if not user.password_hash or force_sync:
                user.password_hash = hash_password(password)
            changed = True
    if changed:
        db.commit()
