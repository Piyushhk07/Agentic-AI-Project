"""Bootstrap an initial ADMIN user from environment configuration."""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from sqlalchemy import func, select

from app.core.config import settings
from app.core.security import get_password_hash
from app.db.models.user import User
from app.db.session import AsyncSessionLocal


async def main() -> None:
    """Create the initial ADMIN account if it does not already exist."""
    if AsyncSessionLocal is None:
        raise RuntimeError("AsyncSessionLocal is not initialized")

    email = settings.bootstrap_admin_email.strip().lower()
    password = settings.bootstrap_admin_password.get_secret_value()
    async with AsyncSessionLocal() as db:
        existing = (
            await db.execute(select(User).where(func.lower(User.email) == email))
        ).scalar_one_or_none()
        if existing is not None:
            print(f"Admin user already exists: {email} (role={existing.role})")
            return

        admin = User(
            user_id=uuid.uuid4(),
            email=email,
            password_hash=get_password_hash(password),
            display_name="Platform Administrator",
            role="ADMIN",
            account_status="active",
        )
        db.add(admin)
        await db.commit()
        print(f"Created bootstrap ADMIN user: {email}")


if __name__ == "__main__":
    asyncio.run(main())
