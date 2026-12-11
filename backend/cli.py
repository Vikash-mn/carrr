import argparse
import getpass
import json
import time
from pathlib import Path

from sqlalchemy import func, select

from backend.config import get_settings
from backend.database import Base, SessionLocal, engine
from backend.models import Admin, SiteSettings
from backend.security import hash_password, revoke_admin_sessions


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        if not db.get(SiteSettings, 1):
            db.add(SiteSettings(id=1))
            db.commit()
    print("Database initialized.")


def create_admin(username: str, role: str = "admin") -> None:
    if role not in {"admin", "master"}:
        raise SystemExit("Role must be 'admin' or 'master'.")
    with SessionLocal() as db:
        if db.scalar(select(Admin).where(func.lower(Admin.username) == username.lower().strip())):
            raise SystemExit("That admin username already exists.")
        password = getpass.getpass("Admin password (12+ characters recommended): ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise SystemExit("Passwords did not match.")
        if len(password) < 12:
            raise SystemExit("Use at least 12 characters for the admin password.")
        db.add(Admin(username=username.strip(), password_hash=hash_password(password), role=role))
        db.commit()
    print(f"Admin account '{username.strip()}' ({role}) created.")


def set_admin_role(username: str, role: str) -> None:
    if role not in {"admin", "master"}:
        raise SystemExit("Role must be 'admin' or 'master'.")
    with SessionLocal() as db:
        admin = db.scalar(select(Admin).where(func.lower(Admin.username) == username.lower().strip()))
        if not admin:
            raise SystemExit(f"Admin account '{username}' not found.")
        if admin.role == role:
            print(f"Admin account '{admin.username}' already has role '{role}'.")
            return
        if admin.role == "master" and role != "master" and admin.is_active:
            other_masters = db.scalar(
                select(func.count(Admin.id)).where(
                    Admin.id != admin.id,
                    Admin.role == "master",
                    Admin.is_active.is_(True),
                )
            ) or 0
            if other_masters == 0:
                raise SystemExit("Cannot demote the last active master administrator.")
        admin.role = role
        revoke_admin_sessions(db, admin.id)
        db.commit()
    print(f"Admin account '{admin.username}' role updated to '{role}' (existing sessions revoked).")


def run_notification_worker(loop: bool, interval: int) -> None:
    from backend.services.notifications import dispatch_pending
    while True:
        print(json.dumps(dispatch_pending()))
        if not loop:
            return
        time.sleep(interval)


def generate_admin_qr(output: str) -> None:
    import qrcode

    settings = get_settings()
    url = settings.public_base_url.rstrip("/") + settings.admin_path
    image = qrcode.make(url)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    print(f"Private admin sign-in QR saved to {target}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Local rental-platform setup")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db")
    admin = sub.add_parser("create-admin")
    admin.add_argument("username")
    admin.add_argument("--role", choices=("admin", "master"), default="admin")
    role_cmd = sub.add_parser("set-admin-role", help="Promote or demote an existing admin account.")
    role_cmd.add_argument("username")
    role_cmd.add_argument("role", choices=("admin", "master"))
    worker = sub.add_parser("run-notification-worker")
    worker.add_argument("--loop", action="store_true", help="Keep checking for outbox notifications and reminders.")
    worker.add_argument("--interval", type=int, default=60, choices=range(10, 3601), metavar="SECONDS")
    qr = sub.add_parser("admin-qr", help="Generate a private QR code for the configured admin sign-in URL.")
    qr.add_argument("--output", default="admin-login-qr.png")
    args = parser.parse_args()
    if args.command == "init-db":
        init_db()
    elif args.command == "create-admin":
        create_admin(args.username, args.role)
    elif args.command == "set-admin-role":
        set_admin_role(args.username, args.role)
    elif args.command == "run-notification-worker":
        run_notification_worker(args.loop, args.interval)
    elif args.command == "admin-qr":
        generate_admin_qr(args.output)


if __name__ == "__main__":
    main()
