import json
import sys

a = json.loads(sys.stdin.readline())["args"]
t = a.get("text")
if not isinstance(t, str):
    print(json.dumps({"ok": False, "error": "bad_text"}))
else:
    print(json.dumps({"ok": True, "content": str(len(t.split()))}))
