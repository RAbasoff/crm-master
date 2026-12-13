import subprocess
script = r'''cd ~/crm-master/instance
ls -la map_3d_design_moeskroen.json
python3 - <<'PY'
import json
d = json.load(open('map_3d_design_moeskroen.json'))
print('PA machines:', len(d.get('machines') or []))
print('PA walls:', len(d.get('walls') or []))
PY
echo '--- static ---'
ls -la ~/crm-master/static/js/utility_networks.js
echo '--- version ---'
grep -m1 APP_VERSION ~/crm-master/config.py
'''
tmp = r'C:\Users\abaso\AppData\Local\Temp\pa_verify.sh'
with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
    f.write(script)
r = subprocess.run(['ssh', '-o', 'BatchMode=yes', 'rabasoff@ssh.pythonanywhere.com', 'bash', '-s'],
                   input=open(tmp, 'rb').read(), capture_output=True)
print(r.stdout.decode('utf-8', 'replace'))
print(r.stderr.decode('utf-8', 'replace')[:400])
