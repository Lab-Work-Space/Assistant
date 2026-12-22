import json
import sys

a = json.loads(sys.stdin.readline())["args"]
if a.get("t") == "boom":
    print(json.dumps({"ok": False, "error": "boom"}))
else:
    print(json.dumps({"ok": True, "content": a.get("t", "")}))
