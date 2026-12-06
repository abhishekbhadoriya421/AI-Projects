"""One-time MySQL setup: creates database `jobbot` + MySQL user `jobbot`, then the tables,
and imports your old applications.csv / feedback / lessons.

    python setup_db.py                 (asks for your MySQL root password; it is not saved)
    python setup_db.py --port 3307 --user root
"""
import argparse
import getpass

import db

p = argparse.ArgumentParser()
p.add_argument("--host", default="127.0.0.1")
p.add_argument("--port", type=int, default=3306)
p.add_argument("--user", default="root", help="a MySQL admin account (used once)")
p.add_argument("--password", default=None, help="omit to be asked (safer)")
a = p.parse_args()

pw = a.password if a.password is not None else getpass.getpass(f"MySQL password for '{a.user}': ")
imported = db.setup(a.user, pw, a.host, a.port)
print(f"Database ready. Login saved to {db.DB_FILE}. Imported: {imported}")
print(db.status())
