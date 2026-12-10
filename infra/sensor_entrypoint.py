"""Start Cowrie only after the internal decision service responds."""
import os
import sys
import time
from urllib.request import urlopen

deploy_mode = os.environ.get('DEPLOYMENT_MODE', 'LAB').strip().upper()
provenance = os.environ.get('SENSOR_PROVENANCE', 'LAB').strip().upper()
if provenance not in ('LAB', 'LIVE'):
    sys.exit(f'Invalid SENSOR_PROVENANCE {provenance!r}; expected LAB or LIVE')
if deploy_mode == 'LIVE' and provenance != 'LIVE':
    sys.exit('DEPLOYMENT_MODE=LIVE requires SENSOR_PROVENANCE=LIVE to prevent LAB contamination')
if deploy_mode != 'LIVE' and provenance == 'LIVE':
    sys.exit('SENSOR_PROVENANCE=LIVE is forbidden unless DEPLOYMENT_MODE=LIVE')

url = 'http://gatekeeper:5000'
deadline = time.monotonic() + 30
while (remaining := deadline - time.monotonic()) > 0:
    try:
        with urlopen(url+'/health', timeout=min(2, remaining)) as response:
            if response.status == 200:
                break
    except OSError:
        pass
    time.sleep(min(.5, max(0, deadline-time.monotonic())))
else:
    sys.exit('Gatekeeper did not become healthy within 30 seconds')
os.execv(sys.executable, [sys.executable, '-m', 'sensor.run_sensor', '--state-dir', '/state',
         '--gatekeeper-url', url, '--listen-interface', '0.0.0.0', '--provenance', provenance])
