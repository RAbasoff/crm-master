import pathlib
root = pathlib.Path(r'D:\ИИ\CRM_Мастерская')
V = '2.20.10.01'
OLD = '2.20.9.02'

p = root / 'config.py'
t = p.read_text(encoding='utf-8')
t2 = t.replace(f"APP_VERSION = '{OLD}'", f"APP_VERSION = '{V}'")
assert t2 != t, 'config.py'
p.write_text(t2, encoding='utf-8')
print('config.py ok')

for rel in ('installer.iss', r'СЕРВЕР\server_setup.iss'):
    p = root / rel
    t = p.read_text(encoding='utf-8')
    t2 = t.replace(f'MyAppVersion "{OLD}"', f'MyAppVersion "{V}"')
    assert t2 != t, rel
    p.write_text(t2, encoding='utf-8')
    print(rel, 'ok')

p = root / r'СЕРВЕР\VERSION.txt'
p.write_text(V + '\n', encoding='utf-8')
print('VERSION.txt ok')

# CHANGELOG.txt — prepend entry
p = root / r'СЕРВЕР\CHANGELOG.txt'
t = p.read_text(encoding='utf-8')
entry = (
    "2.20.10.01 | 2026-12-13 18:55\n"
    "3D-kaart Moeskroen: water- en krachtstroomnetwerken met automatische\n"
    "aansluitingen op machines (net als perslucht). Autorangschikken: 35 machines.\n"
    "\n"
)
p.write_text(entry + t, encoding='utf-8')
print('CHANGELOG.txt ok')

# whats_new.json — add entry
import json
p = root / 'static' / 'whats_new.json'
raw = p.read_text(encoding='utf-8')
data = json.loads(raw)
data[V] = {
    "ru": [
        "3D-карта Moeskroen: сети воды и электричества с автоподводкой к станкам",
        "Три слоя: Perslucht / Waterleidingen / Krachtstroomleidingen"
    ],
    "nl": [
        "3D-kaart Moeskroen: water- en krachtstroomnetwerken met automatische aansluitingen op machines",
        "Drie lagen: Perslucht / Waterleidingen / Krachtstroomleidingen"
    ],
    "en": [
        "Moeskroen 3D map: water and power networks auto-routed to machines",
        "Three layers: air / water / power"
    ]
}
p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print('whats_new.json ok', V)
