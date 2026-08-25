#!/bin/bash
set -e
APP_DIR=/opt/precip_app
cd $APP_DIR
git pull origin main
source venv/bin/activate
pip install -r requirements.txt --quiet
systemctl restart precip_app
echo "Deployed successfully."
