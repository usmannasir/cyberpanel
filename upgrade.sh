#!/bin/bash
## Script to clear caches after static file changes. Useful for development and testing.
## All credit belongs to Usman Nasir
## To use make it executable
## chmod +x /usr/local/CyberCP/upgrade.sh
## Then run it like below.
## /usr/local/CyberCP/upgrade.sh

# Check if virtual environment exists
if [[ ! -f /usr/local/CyberCP/bin/python ]]; then
    echo "Error: CyberPanel virtual environment not found at /usr/local/CyberCP/bin/python"
    echo "Please ensure CyberPanel is properly installed."
    exit 1
fi

cd /usr/local/CyberCP && /usr/local/CyberCP/bin/python manage.py collectstatic --no-input
rm -rf /usr/local/CyberCP/public/static/*
cp -R  /usr/local/CyberCP/static/* /usr/local/CyberCP/public/static/
# CSF support removed - discontinued on August 31, 2025
# mkdir /usr/local/CyberCP/public/static/csf/
find /usr/local/CyberCP -type d -exec chmod 0755 {} \;
# The files with the panel's passwords and keys keep their own permissions.
private=(-not -path /usr/local/CyberCP/CyberCP/settings.py -not -path /usr/local/CyberCP/.env -not -path /usr/local/CyberCP/secret_key
  -not -path /usr/local/CyberCP/.env.backup -not -path /usr/local/CyberCP/terminal_jwt_secret)
find /usr/local/CyberCP -type f "${private[@]}" -exec chmod 0644 {} \;
chmod -R 755 /usr/local/CyberCP/bin
find /usr/local/CyberCP "${private[@]}" -exec chown -h root:root {} +
chown -R lscpd:lscpd /usr/local/CyberCP/public/phpmyadmin/tmp
systemctl restart lscpd
