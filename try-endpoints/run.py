"""Send the recorded request of Sakana Code with and without `strict: false` to one server, then run the changed build against it."""
import copy, json, os, pathlib, subprocess, sys, urllib.error, urllib.request

HERE = pathlib.Path(__file__).resolve().parent
url, model, key = (pathlib.Path("endpoint").read_text().split() + ["none"])[:3]
ASK = "Use the bash tool to run exactly this command: echo strict-check"


def send(body):
    request = urllib.request.Request(url + "/responses", json.dumps(body).encode(), {"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(request, timeout=400) as r:
            status, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, [], e.read().decode("utf-8", "replace")[:300]
    except OSError as e:
        return 0, [], repr(e)[:300]
    calls, end = {}, ""
    for line in text.splitlines():
        if line.startswith("data:"):
            try: event = json.loads(line[5:])
            except ValueError: continue
            item = event.get("item") or {}
            if event.get("type") == "response.output_item.done" and item.get("type") == "function_call":
                calls[item.get("call_id") or item.get("id")] = item.get("name", "") + " " + item.get("arguments", "")
            if event.get("type") in ("response.completed", "response.failed", "response.incomplete", "error"): end = event["type"]
    return status, list(calls.values()), end


print("server", sys.argv[1], url, model)
for name, small in (("full request", False), ("only bash", True)):
    for form in ("without", "with"):
        body = json.loads((HERE / f"{form}.json").read_text("utf-8"))
        body["model"], body["input"][-1]["content"] = model, ASK
        if small:
            body = dict(model=model, stream=True, input=body["input"][-1:], tools=[t for t in body["tools"] if t.get("name") == "bash"])
        for run in range(3):
            status, calls, end = send(copy.deepcopy(body))
            print(f"{name} | {form} strict: false | HTTP {status} | {end} | {calls}", flush=True)

work = pathlib.Path("/tmp/work"); work.mkdir(exist_ok=True)
env = dict(PATH=os.environ["PATH"], HOME="/tmp/home", SAKANA_HOME="/tmp/home/.sakana", SAKANA_BASE_URL=url, SAKANA_API_KEY=key, SAKANA_MODEL=model, SAKANA_DISABLE_AUTOUPDATE="1")
r = subprocess.run([str(pathlib.Path("sakana").resolve()), "exec", "--json", "--permission-mode", "full-access", ASK], cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
print("changed build of Sakana Code: exit", r.returncode)
print(r.stdout[-1800:], r.stderr[-600:])
