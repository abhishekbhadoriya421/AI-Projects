"""One-time MySQL setup from the laptop (the phone app's Setup screen does the same).

Creates database `tuition`, its tables/views, loads the 106-topic roadmap and a MySQL user `tutor`
that can only touch that database. Your root password is used once and never saved.

    python setup_db.py
    python setup_db.py --user root --port 3306
"""
import argparse
import getpass

import db

p = argparse.ArgumentParser()
p.add_argument("--host", default="127.0.0.1")
p.add_argument("--port", type=int, default=3306)
p.add_argument("--user", default="root", help="a MySQL admin account (used once)")
a = p.parse_args()

pw = getpass.getpass(f"MySQL password for '{a.user}': ")
st = db.setup(a.user, pw, a.host, a.port)
print(f"Database ready: {st}")
print("Open the app on your phone (or refresh it) to start learning.")
