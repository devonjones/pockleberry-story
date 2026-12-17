"""Push ha/*.yaml into Home Assistant (no restart; HA reloads automations and scripts itself).
A file with `triggers` is an automation, anything else a script; `id` names it.
   set -a; source .env; set +a; python3 scripts/deploy_ha.py
__VOICE_PE__ and __STORYBOT_HOST__ in the YAML are filled in from .env (STORYBOT_VOICE_PE, STORYBOT_HOST)."""
import json, os, pathlib, urllib.request, yaml

HA = f"http://{os.environ['STORYBOT_HA_HOST']}:8123"
for f in sorted((pathlib.Path(__file__).parent.parent / "ha").glob("*.yaml")):
    item = yaml.safe_load(f.read_text().replace("__VOICE_PE__", os.environ["STORYBOT_VOICE_PE"])
                          .replace("__STORYBOT_HOST__", os.environ["STORYBOT_HOST"]))
    kind = "automation" if "triggers" in item else "script"
    body = item if kind == "automation" else {k: v for k, v in item.items() if k != "id"}
    req = urllib.request.Request(f"{HA}/api/config/{kind}/config/{item['id']}", json.dumps(body).encode(),
                                 {"Authorization": f"Bearer {os.environ['HA_TOKEN']}", "Content-Type": "application/json"})
    print(f.name, kind, urllib.request.urlopen(req, timeout=30).read().decode())
