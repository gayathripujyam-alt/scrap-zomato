import os
import sys
from pathlib import Path
from django.core.wsgi import get_wsgi_application

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zomato_project.settings")
application = get_wsgi_application()
