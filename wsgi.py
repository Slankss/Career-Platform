"""WSGI ve Huey tüketicisi giriş noktası.

Web: `gunicorn wsgi:app` · İşçi: `huey_consumer wsgi.huey` · CLI: `flask --app wsgi ...`
"""

from app import create_app

app = create_app()
huey = app.extensions["huey"]
