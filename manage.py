"""Small admin helper. Run from the project folder:

    python manage.py set-password admin      # change a login's password
    python manage.py list-users
"""
import getpass, sqlite3, sys
from werkzeug.security import generate_password_hash
from app import DB


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("set-password", "list-users"):
        print(__doc__); return
    c = sqlite3.connect(DB)
    if sys.argv[1] == "list-users":
        for u, r in c.execute("select username, coalesce(role,'admin') from users"):
            print(f"{u}  ({r})")
        return
    user = sys.argv[2] if len(sys.argv) > 2 else "admin"
    if not c.execute("select 1 from users where username=?", (user,)).fetchone():
        sys.exit(f"No user called {user!r}. Try: python manage.py list-users")
    pw = getpass.getpass("New password (min 10 characters): ")
    if len(pw) < 10:
        sys.exit("Too short. Nothing changed.")
    if pw != getpass.getpass("Repeat it: "):
        sys.exit("Passwords differ. Nothing changed.")
    c.execute("update users set password_hash=? where username=?", (generate_password_hash(pw), user))
    c.commit()
    print(f"Password updated for {user}.")


if __name__ == "__main__":
    main()