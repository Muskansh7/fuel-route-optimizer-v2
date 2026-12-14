#!/usr/bin/env bash
# Render build step: install, collect static files, create the DB and load stations.
set -o errexit
pip install --upgrade pip
pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate --noinput
python manage.py load_fuel_stations
