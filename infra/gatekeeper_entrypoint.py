"""Select the explicitly configured policy before listening inside the lab or VPS."""
import os
import sys
from pathlib import Path

DEFAULT_DEV_SALT = 'schrodinger-dev-salt-2026'
deploy_mode = os.environ.get('DEPLOYMENT_MODE', 'LAB').strip().upper()
profile = os.environ.get('GATEKEEPER_PROFILE', 'DEFAULT')
if deploy_mode == 'LIVE':
    if profile != 'DEFAULT':
        sys.exit('DEPLOYMENT_MODE=LIVE requires GATEKEEPER_PROFILE=DEFAULT (LAB_DEMO forbidden)')
    salt = os.environ.get('VISITOR_SALT', '').strip()
    if not salt or salt == DEFAULT_DEV_SALT or len(salt) < 16:
        sys.exit('DEPLOYMENT_MODE=LIVE requires a custom VISITOR_SALT (>= 16 chars)')

args = [sys.executable, '-m', 'gatekeeper.decision_api', '--host', '0.0.0.0',
        '--port', '5000', '--db', '/app/data/gatekeeper.db']
if profile == 'LAB_DEMO':
    args.append('--lab-mode')
elif profile != 'DEFAULT' or not Path('models/model_s3.json').is_file():
    sys.exit('Invalid profile or missing DEFAULT model')
os.execv(sys.executable, args)
