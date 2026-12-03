#!/bin/sh
# Try it on your own computer: http://localhost:5000  (admin / the password below)
export ADMIN_USERNAME=admin ADMIN_PASSWORD='Change-This-Now-123' COOKIE_SECURE=0 DATA_DIR=./data
python3 -c "from server import create_app; create_app().run(port=5000, threaded=True)"
