"""Runs on Vercel at every deployment: brings the database up to date and makes the first logins."""
import os
import subprocess
import sys


def manage(*args):
    subprocess.run([sys.executable, "manage.py", *args], check=True)


if os.getenv("VERCEL_ENV") == "production":  # previews of other branches must not change the real database
    manage("migrate", "--no-input")
    if os.getenv("DEMO_PASSWORD"):
        manage("seed_demo")  # does nothing once there are students
    else:
        manage("setup_school")
        if os.getenv("DJANGO_SUPERUSER_USERNAME"):
            subprocess.run([sys.executable, "manage.py", "createsuperuser", "--no-input", "--email", ""])
