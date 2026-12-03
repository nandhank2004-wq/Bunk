"""Entry point for production servers: gunicorn wsgi:app (or the WSGI file on PythonAnywhere)."""
from server import create_app

app = create_app()
