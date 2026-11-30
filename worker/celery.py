import os
import sys
from pathlib import Path

# Add project root (parent of backend/ and worker/) so packages are importable
PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Add backend/ so `dashboard.models` is importable from worker tasks
BACKEND_DIR = str(Path(__file__).resolve().parent.parent / "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

# Initialize Django before importing models
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zomato_project.settings")
import django

django.setup()

from celery import Celery

app = Celery("zomato_project")
app.config_from_object("django.conf:settings", namespace="CELERY")

# Explicitly import task modules so Celery registers all @shared_task decorated functions
from worker.scraper import url_discovery  # noqa: F401
from worker.scraper import restaurant_scraper  # noqa: F401

# Auto-discover any additional tasks.py files
app.autodiscover_tasks()
