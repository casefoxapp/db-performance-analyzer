# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Reset a forgotten password from the command line:

    docker compose exec dpa python -m app.reset_password <username>

Prints a new random password. If the user doesn't exist it is created."""
import secrets
import sys
from .storage import db, init_db
from .security import hash_password


def main():
    if len(sys.argv) != 2:
        print("Usage: python -m app.reset_password <username>")
        sys.exit(2)
    username = sys.argv[1]
    password = secrets.token_urlsafe(14)
    init_db()
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            c.execute("UPDATE users SET password_hash=? WHERE username=?", (hash_password(password), username))
            print(f"Password for '{username}' reset.")
        else:
            c.execute("INSERT INTO users(username,password_hash) VALUES(?,?)", (username, hash_password(password)))
            print(f"User '{username}' created.")
    print(f"New password: {password}\nSign in and change it under Settings > Account.")


if __name__ == "__main__":
    main()
